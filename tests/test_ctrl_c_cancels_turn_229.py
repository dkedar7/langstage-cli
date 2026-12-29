"""Ctrl-C in the REPL stops the running turn and keeps the session (gh #229).

It used to quit the CLI, so stopping a turn cost the conversation. Now the first press
cancels the turn; the prompt needs two presses to exit; and a second press while the
turn is still unwinding exits at once.

The REPL runs in a child process whose ``input()`` is scripted. A press is a real SIGINT
on POSIX; Windows has none in-process, so it uses ``interrupt_main`` (see
``test_ctrl_c_sync_tool.py``).
"""

import asyncio
import os
import re
import subprocess
import sys
import textwrap

import pytest

pytest.importorskip("ag_ui_langgraph")

_CHILD = textwrap.dedent(
    '''
    import _thread, asyncio, builtins, os, signal, sys, threading, time, warnings
    from pathlib import Path
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool
    from langgraph.graph import StateGraph, START, END
    from langgraph.graph.message import MessagesState
    from langgraph.prebuilt import ToolNode
    from langstage_cli import cli

    def press():
        if os.name == "posix":
            os.kill(os.getpid(), signal.SIGINT)
        else:
            _thread.interrupt_main(signal.SIGINT)

    def press_in(*delays):
        for d in delays:
            threading.Timer(d, press).start()

    @tool
    def slow_sync() -> str:
        """Blocks a thread."""
        press_in(0.4)
        time.sleep(60)
        return "finished"

    @tool
    async def slow_async() -> str:
        """Waits, and can be cancelled."""
        press_in(0.4)
        await asyncio.sleep(60)
        return "finished"

    @tool
    async def at_once() -> str:
        """Stopped as it starts, while the step before it is still being saved."""
        press_in(0)
        await asyncio.sleep(60)
        return "finished"

    @tool
    async def stubborn() -> str:
        """Takes a long time to stop."""
        press_in(0.4, 1.2)
        try:
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(30)

    TOOLS = [slow_sync, slow_async, at_once, stubborn]

    def agent(state):
        msgs = state["messages"]
        text = msgs[-1].content
        if text in {t.name for t in TOOLS}:
            call = {"name": text, "args": {}, "id": f"c{len(msgs)}"}
            return {"messages": [AIMessage(content="", tool_calls=[call])]}
        asked = [m.content for m in msgs if m.type == "human"]
        open_calls = {c["id"] for m in msgs for c in getattr(m, "tool_calls", None) or []}
        open_calls -= {m.tool_call_id for m in msgs if m.type == "tool"}
        return {"messages": [AIMessage(content=f"asked={asked} open={len(open_calls)}")]}

    def route(state):
        return "tools" if state["messages"][-1].tool_calls else END

    g = StateGraph(MessagesState)
    g.add_node("agent", agent)
    g.add_node("tools", ToolNode(TOOLS))
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", route, ["tools", END])
    g.add_edge("tools", END)

    script = iter(sys.argv[2].split(","))

    def read(prompt=""):
        step = next(script, None)
        if step is None:
            raise EOFError
        if step == "^C":
            raise KeyboardInterrupt
        if step == "wait":
            time.sleep(cli._EXIT_PRESS_WINDOW_S + 0.2)
            step = ""
        print(f"[read {step}]", flush=True)
        return step

    builtins.input = read
    cli._stdin_has_pending = lambda: False
    cli._QUIET = False
    persisted = sys.argv[1] == "persist"
    kwargs = {"persist_sqlite_path": Path("threads.sqlite")} if persisted else {}
    if persisted:
        graph = g.compile()
    else:
        from langgraph.checkpoint.memory import MemorySaver
        graph = g.compile(checkpointer=MemorySaver())
    cli.run_conversation_loop(graph, {"configurable": {"thread_id": "t1"}}, **kwargs)
    '''
)


def _repl(tmp_path, steps, persist=True):
    (tmp_path / "child.py").write_text(_CHILD, encoding="utf-8")
    env = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "LANGSTAGE_CONFIG_HOME": str(tmp_path / "home"),
    }
    p = subprocess.run(
        [sys.executable, "child.py", "persist" if persist else "memory", ",".join(steps)],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=50,  # every tool sleeps 60s, so waiting for one fails the test
    )
    assert p.returncode == 0, (p.stdout, p.stderr)
    assert "Traceback" not in p.stderr, p.stderr
    # Plain text, without the header box and separators, so a failure is readable.
    return re.sub(r"\x1b\[[0-9;]*[A-Za-z]|[·─]{4,}", "", p.stdout).partition("Tip:")[2]


@pytest.mark.parametrize("persist", [True, False], ids=["persist", "no-persist"])
@pytest.mark.parametrize("tool", ["slow_sync", "slow_async", "at_once"])
def test_the_session_goes_on_after_a_cancelled_turn(tmp_path, tool, persist):
    out = _repl(tmp_path, ["hello", tool, "after"], persist)
    assert out.count("Turn cancelled") == 1
    # The next turn is on the same conversation, and the stopped call has an answer.
    assert f"asked=['hello', '{tool}', 'after'] open=0" in out, out
    # Only a sync tool runs on in its thread; the note must not claim it otherwise.
    assert ("still running in the background" in out) == (tool == "slow_sync")


def test_a_press_right_after_a_cancel_does_not_exit(tmp_path):
    out = _repl(tmp_path, ["slow_async", "^C", "after"])
    assert "Press Ctrl+C again to exit" in out
    assert "'after'] open=0" in out


def test_two_presses_at_the_prompt_exit(tmp_path):
    out = _repl(tmp_path, ["^C", "^C", "never"])
    assert "[read never]" not in out
    assert "Goodbye!" in out


def test_two_presses_far_apart_do_not_exit(tmp_path):
    out = _repl(tmp_path, ["^C", "wait", "^C", "after"])
    assert out.count("Press Ctrl+C again to exit") == 2
    assert "asked=['after']" in out


def test_a_second_press_while_the_turn_is_stopping_exits(tmp_path):
    out = _repl(tmp_path, ["stubborn", "never"])
    assert "Turn cancelled" not in out
    assert "[read never]" not in out
    assert "Goodbye!" in out


def test_a_cancelled_turn_finishes_its_saves_before_the_store_closes(monkeypatch):
    # On a slow machine the store closed first, the last step wasn't saved, and the next
    # turn's agent never saw the message that was stopped.
    from langstage_cli import cli

    async def run(save_s):
        saved = []

        async def save():
            await asyncio.sleep(save_s)
            saved.append(True)

        task = asyncio.create_task(save())
        await cli._finish_saves()
        task.cancel()
        return saved

    assert asyncio.run(run(0.2)) == [True]
    monkeypatch.setattr(cli, "_SAVE_GRACE_S", 0.1)
    assert asyncio.run(run(30)) == []  # but it doesn't wait for ever
