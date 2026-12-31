"""Small findings collected in gh #240."""

import re
import textwrap
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from langstage_cli import cli
from langstage_cli.agui_stream import build_session_agent
from langstage_cli.cli import main

README = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")

# Says something, pauses, then says something else.
_ASKS = textwrap.dedent(
    """
    from langgraph.graph import StateGraph, START, END
    from langgraph.graph.message import MessagesState
    from langchain_core.messages import AIMessage
    from langgraph.types import interrupt

    def draft(state):
        return {"messages": [AIMessage(content="Draft ready.")]}

    def ask(state):
        interrupt(PAYLOAD)
        return {"messages": [AIMessage(content="Sent.")]}

    g = StateGraph(MessagesState)
    g.add_node("draft", draft)
    g.add_node("ask", ask)
    g.add_edge(START, "draft")
    g.add_edge("draft", "ask")
    g.add_edge("ask", END)
    graph = g.compile()
    """
)
_REVIEW = {
    "action_requests": [{"name": "send", "args": {}}],
    "review_configs": [{"action_name": "send", "allowed_decisions": ["approve", "reject"]}],
}


@pytest.fixture
def asks(tmp_path, monkeypatch):
    """Run an agent that pauses on ``payload``, with nobody to answer."""
    monkeypatch.chdir(tmp_path)

    def run(payload, *args):
        Path("agent.py").write_text(_ASKS.replace("PAYLOAD", repr(payload)), encoding="utf-8")
        return CliRunner().invoke(main, ["-a", "agent.py:graph", *args, "go"])

    return run


def test_a_paused_reply_ends_with_a_newline(asks):
    r = asks(_REVIEW)
    assert r.exit_code == 2 and r.stdout == "Draft ready.\n", (r.stdout, r.stderr)
    assert "to auto-approve pending actions" in r.stderr


def test_text_after_an_auto_approval_starts_a_new_line(asks):
    r = asks(_REVIEW, "--no-interactive")
    assert r.exit_code == 0 and r.stdout == "Draft ready.\nSent.\n", (r.stdout, r.stderr)


def test_the_hint_for_a_question_does_not_offer_to_approve_it(asks):
    r = asks("File name for the report?")
    assert r.exit_code == 2
    assert "to continue with an empty answer" in r.stderr
    assert "auto-approve" not in r.stderr


async def test_the_turn_time_leaves_out_the_wait_for_an_answer(monkeypatch):
    ns = {}
    exec(_ASKS.replace("PAYLOAD", "'Which file?'"), ns)
    monkeypatch.setattr(cli, "handle_interrupt_input", lambda *a, **k: time.sleep(3) or "a.txt")
    began = time.time()
    took, had_error = await cli.run_single_turn_agui(
        build_session_agent(ns["graph"]), "go", "t-240", interactive=True
    )
    assert not had_error
    assert 0 <= took <= time.time() - began - 2.9


def test_help_describes_what_the_cli_does(capsys):
    text = " ".join(CliRunner().invoke(main, ["--help"]).output.split())
    assert "~/.deepagents/config.toml" not in text
    assert "tool arguments in full" in text
    cli.print_help()
    assert "!command" in capsys.readouterr().out
    assert "`!command`" in README


def test_the_readme_agents_keep_the_clis_own_session_store():
    blocks = re.findall(r"```python\n(.*?)```", README, re.DOTALL)
    for block in blocks:
        compile(block, "README.md", "exec")
    assert any("create_deep_agent" in b for b in blocks)
    assert not any("checkpointer=" in b for b in blocks)
    # `init` sends the reader here for a node that calls a model.
    assert any("llm.invoke(state" in b for b in blocks)
