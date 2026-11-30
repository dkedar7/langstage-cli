"""gh #223: every REPL turn runs on one event loop.

A runner per turn, closed afterwards, broke every other turn for agents on
``ChatOpenAI``: the SDK's cached async client keeps its pooled connections bound to
the loop that opened them. ``_LoopBoundModel`` stands in for that client keylessly:
it remembers the loop of its first call and fails exactly as the SDK does when a
later call finds that loop closed.
"""

import asyncio

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph

from langstage_cli import cli
from langstage_cli.agui_stream import build_session_agent


class _LoopBoundModel(BaseChatModel):
    """Like the OpenAI SDK's pooled async client: bound to the loop it first ran on."""

    first_loop: object = None
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "loop-bound"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # pragma: no cover
        raise NotImplementedError

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        loop = asyncio.get_running_loop()
        if self.first_loop is None:
            self.first_loop = loop
        elif self.first_loop is not loop and self.first_loop.is_closed():
            raise RuntimeError("Event loop is closed")
        self.calls += 1
        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(content=f"reply {self.calls}"))]
        )


def _chat_graph(model, checkpointer=None):
    async def chat(state):
        return {"messages": [await model.ainvoke(state["messages"])]}

    b = StateGraph(MessagesState)
    b.add_node("chat", chat)
    b.add_edge(START, "chat")
    b.add_edge("chat", END)
    return b.compile(checkpointer=checkpointer)


def test_three_repl_turns_in_a_row_all_reply(capsys):
    model = _LoopBoundModel()
    agent = build_session_agent(_chat_graph(model, InMemorySaver()), name="a")
    for i in (1, 2, 3):
        cli._run_turn(cli.run_single_turn_agui(agent, f"hi {i}", "t-223", False, False))
    out = capsys.readouterr()
    assert "Event loop is closed" not in out.out + out.err
    assert model.calls == 3
    assert all(f"reply {i}" in out.out for i in (1, 2, 3))


def test_three_persistent_turns_in_a_row_all_reply(tmp_path, capsys):
    # The durable path opens and closes its AsyncSqliteSaver inside each turn (gh #102);
    # that must keep working on the reused loop, and memory must carry across turns.
    model = _LoopBoundModel()
    graph = _chat_graph(model)
    db = tmp_path / "s.sqlite"
    for i in (1, 2, 3):
        cli._run_turn(
            cli._run_turn_persistent(
                graph, db, f"hi {i}", "t-223p", False, False, name="a", session_config=None
            )
        )
    out = capsys.readouterr()
    assert "Event loop is closed" not in out.out + out.err
    assert model.calls == 3
    assert "reply 3" in out.out


def test_a_turn_leaves_no_task_running_on_the_loop():
    async def leaves_a_task():
        asyncio.get_running_loop().create_task(asyncio.sleep(3600))
        return "done"

    assert cli._run_turn(leaves_a_task()) == "done"
    loop = cli._turn_runner().get_loop()
    assert not loop.is_closed()
    assert [t for t in asyncio.all_tasks(loop) if not t.done()] == []
