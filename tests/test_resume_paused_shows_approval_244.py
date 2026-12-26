"""Opening a paused session with no message asks its approval at once (gh #244).

The paused hint prints ``langstage-cli … -c``. Run in a terminal, that opened a blank
prompt: the approval came back only with the next message, which then ran as an extra
turn. Now the pending approval is asked before the first prompt, the paused turn
finishes, and nothing new is sent.
"""

import pytest
from click.testing import CliRunner

pytest.importorskip("ag_ui_langgraph")
pytest.importorskip("langgraph.checkpoint.sqlite.aio")

from langstage_cli import cli  # noqa: E402
from langstage_cli.cli import main  # noqa: E402

from .test_paused_session_message import _AGENT  # noqa: E402


@pytest.fixture
def ws(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "hitl_244.py").write_text(_AGENT, encoding="utf-8")
    (ws / "langstage.toml").write_text('[agent]\nspec = "hitl_244.py:graph"\n')
    monkeypatch.setenv("LANGSTAGE_CONFIG_HOME", str(tmp_path / "empty_home"))
    monkeypatch.chdir(ws)
    return ws


_ORIGINAL = {
    n: getattr(cli, n)
    for n in ("_is_a_tty", "_stdin_is_interactive", "handle_interrupt_input", "read_user_message")
}


def _terminal(monkeypatch, asked):
    """A person at a terminal: answers the approval, then quits at the first prompt."""
    monkeypatch.setattr(cli, "_is_a_tty", lambda *_a: True)
    monkeypatch.setattr(cli, "_stdin_is_interactive", lambda: True)

    def answer(*_a, **_k):
        asked.append(True)
        return "yes"

    monkeypatch.setattr(cli, "handle_interrupt_input", answer)
    monkeypatch.setattr(cli, "read_user_message", lambda *_a, **_k: ("/quit", False))


def _history(runner):
    r = runner.invoke(main, ["-c", "--no-interactive", "check"])
    assert r.exit_code == 0, r.output
    return r.output


def test_dash_c_alone_asks_the_approval_and_sends_nothing(ws, monkeypatch):
    runner = CliRunner()
    assert runner.invoke(main, ["please deploy"]).exit_code == 2

    asked = []
    _terminal(monkeypatch, asked)
    r = runner.invoke(main, ["-c"])
    assert r.exit_code == 0, r.output
    assert asked == [True]
    assert "answer it to finish that turn" in r.output
    assert "deploy answered: 'yes'" in r.output
    for name, fn in _ORIGINAL.items():
        monkeypatch.setattr(cli, name, fn)
    # No extra turn, and no empty message in the thread.
    assert "humans: ['please deploy', 'check']" in _history(runner)


def test_a_session_that_is_not_paused_opens_at_the_prompt(ws, monkeypatch):
    runner = CliRunner()
    assert runner.invoke(main, ["--no-interactive", "hello"]).exit_code == 0

    asked = []
    _terminal(monkeypatch, asked)
    r = runner.invoke(main, ["-c"])
    assert r.exit_code == 0, r.output
    assert asked == []
    assert "paused at an approval" not in r.output
