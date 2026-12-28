"""Approvals from parallel branches are each asked and answered together (gh #248).

The turn loop kept only the last interrupt and sent one answer with no id, which
LangGraph can't match to an approval, so the same menu came back forever.
"""

import textwrap
import time

import pytest
from click.testing import CliRunner

pytest.importorskip("ag_ui_langgraph")

from langstage_cli import cli
from langstage_cli.agui_stream import build_session_agent
from langstage_cli.cli import main, run_single_turn_agui

_AGENT = textwrap.dedent(
    """
    from langgraph.graph import StateGraph, START
    from langgraph.graph.message import MessagesState
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import interrupt
    from langchain_core.messages import AIMessage

    ASK = {ask}

    def branch(who):
        def node(state):
            got = interrupt(ASK[who])
            return {{"messages": [AIMessage(content=f"{{who}} got {{got!r}}")]}}
        return node

    g = StateGraph(MessagesState)
    for who in ASK:
        g.add_node(who, branch(who))
        g.add_edge(START, who)
    graph = g.compile(checkpointer=MemorySaver())
    """
)


def review(who, allowed=("approve", "reject")):
    return {
        "action_requests": [{"name": "send_email", "args": {"to": who}}],
        "review_configs": [{"action_name": "send_email", "allowed_decisions": list(allowed)}],
    }


REVIEWS = {"alice": review("alice"), "bob": review("bob")}


def graph_of(ask):
    namespace = {}
    exec(_AGENT.format(ask=ask), namespace)
    return namespace["graph"]


async def turn(ask, monkeypatch, picks=(), typed=()):
    """One interactive turn; ``picks`` are menu labels, ``typed`` the text entered."""
    picks, typed, menus = list(picks), list(typed), []

    def pick(options, prompt):
        menus.append(options)
        wanted = picks.pop(0)
        return next(i for i, o in enumerate(options) if o.startswith(wanted))

    monkeypatch.setattr(cli, "_stdin_drives_menu", lambda: True)
    monkeypatch.setattr(cli, "select_option", pick)
    monkeypatch.setattr(cli, "_approval_input", lambda: typed.pop(0))
    agent = build_session_agent(graph_of(ask))
    _, had_error = await run_single_turn_agui(agent, "go", "t", interactive=True, verbose=False)
    assert not picks and not typed
    return had_error, len(menus)


def run(coro):
    import asyncio

    async def bounded():
        async with asyncio.timeout(60):
            return await coro

    return asyncio.run(bounded())


def test_each_approval_is_asked_and_gets_its_own_answer(monkeypatch, capsys):
    assert run(turn(REVIEWS, monkeypatch, ["Approve", "Reject"])) == (False, 2)
    out = capsys.readouterr().out
    assert "Approval 1 of 2" in out and "Approval 2 of 2" in out
    first, second = ("alice", "bob") if out.index("alice") < out.index("bob") else ("bob", "alice")
    assert f"{first} got {{'decisions': [{{'type': 'approve'}}]}}" in out
    assert f"{second} got {{'decisions': [{{'type': 'reject'}}]}}" in out


def test_typed_answers_stay_text(monkeypatch, capsys):
    ask = {"alice": "Question A?", "bob": "Question B?"}
    assert run(turn(ask, monkeypatch, ["Provide", "Provide"], ["94110", "true"])) == (False, 2)
    out = capsys.readouterr().out
    assert "got '94110'" in out and "got 'true'" in out


def test_a_custom_decision_is_checked_against_its_own_approval(monkeypatch, capsys):
    ask = {"alice": review("alice", ["approve"]), "bob": review("bob", ["approve"])}
    typed = ['{"type": "reject"}', '{"type": "approve"}']
    assert run(turn(ask, monkeypatch, ["Provide", "Approve"], typed))[0] is False
    out = capsys.readouterr().out
    assert "Nothing was sent; try again." in out
    assert out.count("[{'type': 'approve'}]") == 2


def test_one_approval_looks_as_it_did(monkeypatch, capsys):
    assert run(turn({"alice": review("alice")}, monkeypatch, ["Approve"])) == (False, 1)
    assert "Approval 1 of" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "ask, code, expected",
    [
        (REVIEWS, 0, "Auto-approving 2 pending action(s)"),
        ({"alice": "Name?", "bob": review("bob")}, 0, "Auto-approving 1 pending action(s)"),
        (
            {"alice": review("alice"), "bob": review("bob", ["respond"])},
            2,
            "does not allow approve",
        ),
    ],
)
def test_no_interactive(ask, code, expected, tmp_path, monkeypatch):
    (tmp_path / "sup_agent.py").write_text(_AGENT.format(ask=ask))
    monkeypatch.chdir(tmp_path)
    start = time.monotonic()
    r = CliRunner().invoke(main, ["-a", "sup_agent.py:graph", "go", "--no-interactive"])
    assert r.exit_code == code, r.output
    assert expected in r.output
    assert ("alice got" in r.output and "bob got" in r.output) == (code == 0)
    assert time.monotonic() - start < 60
