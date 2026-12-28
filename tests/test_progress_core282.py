"""What the agent says it is doing shows on the spinner's line (langstage-core#282)."""

import asyncio
import time

import pytest

pytest.importorskip("ag_ui_langgraph")

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.config import get_stream_writer
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from langchain_core.tools import tool

from langstage_cli import cli
from langstage_cli.agui_stream import build_session_agent
from tests.test_spinner_reply_survives import render


@pytest.fixture(autouse=True)
def terminal(monkeypatch):
    """Interactive output on a color terminal, whatever runs the tests."""
    monkeypatch.setattr(cli, "_QUIET", False)
    monkeypatch.setattr(cli, "_DUMB_TERM", False)
    monkeypatch.setattr(cli, "RESET", "\033[0m")
    monkeypatch.setattr(cli, "DIM", "\033[2m")


@tool
async def scan() -> str:
    """Check every package."""
    write = get_stream_writer()
    for i in range(1, 4):
        write({"progress": f"checked {i}/3 packages"})
        await asyncio.sleep(0.25)
    return "all fine"


def _agent():
    def ask(state):
        if isinstance(state["messages"][-1], ToolMessage):
            return {"messages": [AIMessage("Scanned.")]}
        return {"messages": [AIMessage("", tool_calls=[{"name": "scan", "args": {}, "id": "c"}])]}

    async def plan(state):
        get_stream_writer()("reading the lockfile")
        await asyncio.sleep(0.25)
        return {}

    g = StateGraph(MessagesState)
    g.add_node("plan", plan)
    g.add_node("ask", ask)
    g.add_node("tools", ToolNode([scan]))
    g.add_node("answer", ask)
    g.add_edge(START, "plan")
    g.add_edge("plan", "ask")
    g.add_edge("ask", "tools")
    g.add_edge("tools", "answer")
    return build_session_agent(g.compile())


def _turn(capsys, verbose=False):
    result = asyncio.run(cli._stream_turn(_agent(), "go", "t", False, verbose))
    return result, capsys.readouterr().out


def test_updates_take_the_spinners_line_and_leave_nothing_behind(capsys):
    (had_error, produced, *_), out = _turn(capsys)
    assert not had_error and produced
    assert "reading the lockfile... " in out  # before any other output
    assert "checked 2/3 packages... " in out  # while the tool runs
    screen = "\n".join(render(out))
    assert "packages" not in screen and "lockfile" not in screen and "Thinking" not in screen
    assert "● scan" in screen and "Scanned." in screen


def test_verbose_keeps_each_update_on_its_own_line(capsys):
    _, out = _turn(capsys, verbose=True)
    lines = [line.rstrip() for line in render(out)]
    for text in (
        "[plan:progress] reading the lockfile",
        "[tools:progress] checked 1/3 packages",
        "[tools:progress] checked 3/3 packages",
    ):
        assert text in lines, lines
    assert any("Scanned." in line for line in lines)


def test_quiet_output_is_the_reply_alone(capsys, monkeypatch):
    monkeypatch.setattr(cli, "_QUIET", True)
    _, out = _turn(capsys)
    assert out.strip() == "Scanned."


def test_a_terminal_that_cannot_redraw_shows_no_stream_of_lines(capsys, monkeypatch):
    monkeypatch.setattr(cli, "_DUMB_TERM", True)
    _, out = _turn(capsys)
    assert "packages" not in out and "Scanned." in out


def test_a_long_update_fits_one_line_and_a_shorter_one_covers_it(capsys, monkeypatch):
    size = type("Size", (), {"columns": 40})()
    monkeypatch.setattr(cli.os, "get_terminal_size", lambda *a: size)
    spinner = cli.Spinner("x" * 300)
    spinner.start()
    time.sleep(0.2)
    spinner.message = "short"
    time.sleep(0.2)
    spinner.running = False
    spinner.thread.join()
    out = capsys.readouterr().out
    for frame in out.split("\r")[1:]:
        assert cli._cells(render(frame)[0]) < 40
    assert render(out)[0].rstrip().endswith("short... 0s")


def test_wide_characters_count_as_two_columns(monkeypatch):
    size = type("Size", (), {"columns": 40})()
    monkeypatch.setattr(cli.os, "get_terminal_size", lambda *a: size)
    fitted = cli._fit_line("日本語" * 30, 10)
    assert fitted.endswith("…") and 20 < cli._cells(fitted) < 30


def test_an_update_does_not_break_a_line_of_streaming_text(capsys, monkeypatch):
    spinner = cli.Spinner()
    spinner._stopped = True
    monkeypatch.setattr(cli.print_chunk, "_streaming_text", True)
    chunk = {"status": "streaming", "progress": "x", "text": "busy"}
    now = time.time()
    assert cli._show_progress(chunk, spinner, False, now, now) is spinner
    assert capsys.readouterr().out == ""
    # Once the text has been still for a while, the update gets the next line.
    live = cli._show_progress(chunk, spinner, False, now, now - 5)
    time.sleep(0.2)
    live.stop()
    out = capsys.readouterr().out
    assert out.startswith("\n") and "busy... " in out
