"""``--resume <id>`` and ``-c`` work with no agent configured (gh #225).

``--list-sessions`` ends with "Resume with:  langstage-cli --resume <id>", but a
session made with ``-a`` or ``--demo`` left no spec anywhere the CLI reads back, so
that command failed with "No agent specified" (exit 1), and so did bare ``-c``. The
index has recorded each session's agent since 0.6.59 (gh #215); a resume with no agent
configured now uses it, and says so. An explicit agent still wins.
"""

import textwrap

import pytest
from click.testing import CliRunner

pytest.importorskip("ag_ui_langgraph")
pytest.importorskip("langgraph.checkpoint.sqlite.aio")

from langstage_cli import cli, sessions  # noqa: E402
from langstage_cli.cli import main  # noqa: E402

# Reports the message types it was handed, so a resumed session shows its history.
_AGENT = textwrap.dedent(
    """
    from langgraph.graph import StateGraph, START, END
    from langgraph.graph.message import MessagesState
    from langchain_core.messages import AIMessage

    def respond(state):
        return {"messages": [AIMessage(content=f"{NAME} sees {[m.type for m in state['messages']]}")]}

    g = StateGraph(MessagesState)
    g.add_node("respond", respond)
    g.add_edge(START, "respond")
    g.add_edge("respond", END)
    graph = g.compile()
    """
)


@pytest.fixture
def ws(tmp_path, monkeypatch):
    d = tmp_path / "ws"
    d.mkdir()
    (d / "alpha.py").write_text('NAME = "alpha"\n' + _AGENT, encoding="utf-8")
    (d / "beta.py").write_text('NAME = "beta"\n' + _AGENT, encoding="utf-8")
    monkeypatch.setenv("LANGSTAGE_CONFIG_HOME", str(tmp_path / "empty_home"))
    monkeypatch.delenv("LANGSTAGE_AGENT_SPEC", raising=False)
    # A source checkout falls back to examples/agent.py; an installed wheel has none.
    monkeypatch.setattr(cli, "_default_agent_path", lambda: None)
    monkeypatch.chdir(d)
    return d


def _run(*args):
    return CliRunner().invoke(main, list(args))


def _only_thread(ws):
    (thread,) = sessions.load_index(ws.resolve())
    return thread


def test_the_printed_resume_hint_works(ws):
    assert _run("-a", "alpha.py:graph", "first").exit_code == 0
    assert "langstage-cli --resume <id>" in _run("--list-sessions").output
    shown = sessions.display_id(_only_thread(ws))
    r = _run("--resume", shown, "and again")
    assert r.exit_code == 0, r.output
    assert "alpha sees ['human', 'ai', 'human']" in r.output
    assert "resuming with the session's recorded agent alpha.py:graph" in r.output


def test_bare_continue_uses_the_most_recent_sessions_agent(ws):
    assert _run("-a", "alpha.py:graph", "one").exit_code == 0
    assert _run("-a", "beta.py:graph", "two").exit_code == 0
    r = _run("-c", "three")
    assert r.exit_code == 0, r.output
    assert "beta sees ['human', 'ai', 'human']" in r.output


def test_a_module_spec_is_recorded_and_reused(ws):
    assert _run("-a", "langstage_core.demo.tools:graph", "hello").exit_code == 0
    r = _run("-c", "hello again")
    assert r.exit_code == 0, r.output
    assert "recorded agent langstage_core.demo.tools:graph" in r.output


def test_an_explicit_agent_still_wins(ws):
    assert _run("-a", "alpha.py:graph", "first").exit_code == 0
    shown = sessions.display_id(_only_thread(ws))
    r = _run("-a", "beta.py:graph", "--resume", shown, "again")
    assert r.exit_code == 0, r.output
    assert "beta sees" in r.output
    assert "recorded agent" not in r.output
    assert "was created by alpha.py:graph" in r.output  # the #215 note


def test_an_unknown_id_says_so_instead_of_no_agent(ws):
    assert _run("-a", "alpha.py:graph", "first").exit_code == 0
    r = _run("--resume", "zzzz9999", "again")
    assert r.exit_code == 1
    assert "no session matching 'zzzz9999'" in r.output
    assert "No agent specified" not in r.output


def test_a_session_from_before_agents_were_recorded_still_needs_one(ws):
    assert _run("-a", "alpha.py:graph", "old").exit_code == 0
    idx = sessions.load_index(ws.resolve())
    for entry in idx.values():
        entry.pop("agent")
    sessions._save_index(ws.resolve(), idx)
    r = _run("-c", "new")
    assert r.exit_code == 1
    assert "No agent specified" in r.output


def test_a_fresh_run_with_no_agent_is_unchanged(ws):
    assert _run("-a", "alpha.py:graph", "first").exit_code == 0
    r = _run("hello")
    assert r.exit_code == 1
    assert "No agent specified" in r.output
