"""/history shows content-block text and tool calls (gh #231); a paste is one message (gh #232)."""

from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from langstage_cli import cli

# ── gh #231: /history ─────────────────────────────────────────────────────


def test_content_blocks_show_their_text_not_a_repr():
    msg = AIMessage(
        content=[
            {"type": "thinking", "thinking": "The user greeted me.", "signature": "abc"},
            {"type": "text", "text": "Hello! How can I help?"},
        ]
    )
    assert cli._history_text(msg) == "Hello! How can I help?"


def test_a_tool_call_turn_names_the_call():
    msg = AIMessage(
        content="",
        tool_calls=[
            {"name": "demo_lookup", "args": {"query": "use a tool"}, "id": "c1"},
        ],
    )
    assert cli._history_text(msg) == '→ demo_lookup({"query": "use a tool"})'


def test_text_and_tool_use_blocks_with_tool_calls():
    msg = AIMessage(
        content=[
            {"type": "text", "text": "Let me look."},
            {"type": "tool_use", "id": "c1", "name": "search", "input": {"q": "x"}},
        ],
        tool_calls=[{"name": "search", "args": {"q": "x"}, "id": "c1"}],
    )
    assert cli._history_text(msg) == 'Let me look.\n→ search({"q": "x"})'


def test_plain_messages_are_unchanged():
    assert cli._history_text(HumanMessage(content="hi")) == "hi"
    assert cli._history_text(ToolMessage(content='{"a": 1}', tool_call_id="c1")) == '{"a": 1}'
    assert cli._history_text(AIMessage(content=[{"type": "image", "url": "x"}])) == "<image>"


def test_history_command_prints_text(capsys):
    state = SimpleNamespace(
        values={
            "messages": [
                HumanMessage(content="hi"),
                AIMessage(
                    content=[
                        {"type": "thinking", "thinking": "secret plan", "signature": "sig123"},
                        {"type": "text", "text": "Hello!"},
                    ]
                ),
            ]
        }
    )
    graph = SimpleNamespace(get_state=lambda config: state)
    cli.cmd_history("", {"graph": graph, "config": {"configurable": {"thread_id": "t"}}})
    out = capsys.readouterr().out
    assert "Hello!" in out
    assert "sig123" not in out and "'type'" not in out and "secret plan" not in out


# ── gh #232: multi-line input ─────────────────────────────────────────────


def _feed(monkeypatch, lines, pending_after):
    """input() returns ``lines``; the first ``pending_after`` reads have more waiting."""
    it = iter(lines)
    monkeypatch.setattr("builtins.input", lambda *_a, **_k: next(it))
    state = {"n": 0}

    def pending(*_a, **_k):
        state["n"] += 1
        return state["n"] <= pending_after

    monkeypatch.setattr(cli, "_stdin_has_pending", pending)


def test_a_paste_is_one_message_and_keeps_indentation(monkeypatch):
    paste = [
        "Why does this fail?",
        "Traceback (most recent call last):",
        '  File "app.py", line 3, in <module>',
        "KeyError: 'x'",
        "/reset",
    ]
    _feed(monkeypatch, paste, pending_after=len(paste) - 1)
    text, multiline = cli.read_user_message("> ")
    assert multiline is True
    assert text == "\n".join(paste)


def test_a_typed_line_is_a_single_line(monkeypatch):
    _feed(monkeypatch, ["  /reset  "], pending_after=0)
    assert cli.read_user_message("> ") == ("/reset", False)


def test_a_bracketed_paste_line_with_newlines_is_multiline(monkeypatch):
    _feed(monkeypatch, ["first\n/quit\n"], pending_after=0)
    assert cli.read_user_message("> ") == ("first\n/quit", True)


def test_a_typed_block(monkeypatch):
    _feed(monkeypatch, ['"""', "line one", "  /reset stays text", '"""'], pending_after=0)
    assert cli.read_user_message("> ") == ("line one\n  /reset stays text", True)


def test_a_block_with_text_on_the_fence_lines(monkeypatch):
    _feed(monkeypatch, ['"""Explain this:', "x = 1", 'y = 2"""'], pending_after=0)
    assert cli.read_user_message("> ") == ("Explain this:\nx = 1\ny = 2", True)


def test_a_one_line_block(monkeypatch):
    _feed(monkeypatch, ['"""/help"""'], pending_after=0)
    assert cli.read_user_message("> ") == ("/help", True)


def _no_more_input(*_a, **_k):
    raise AssertionError("read_user_message waited for more input")


def test_a_paste_starting_with_a_docstring_is_sent_as_is_236(monkeypatch):
    paste = ['"""Add two numbers."""', "def add(a, b):", "    return a + b"]
    _feed(monkeypatch, [*paste, "/quit"], pending_after=len(paste) - 1)
    assert cli.read_user_message("> ") == ("\n".join(paste), True)


def test_a_paste_starting_with_a_bare_fence_line_is_sent_as_is_236(monkeypatch):
    paste = ['"""', "Module doc.", '"""', "import os"]
    _feed(monkeypatch, paste, pending_after=len(paste) - 1)
    monkeypatch.setattr(cli, "_read_block", _no_more_input)
    assert cli.read_user_message("> ") == ("\n".join(paste), True)


def test_a_pasted_docstring_keeps_its_quotes_236(monkeypatch):
    paste = ['"""', "Only a docstring.", '"""']
    _feed(monkeypatch, paste, pending_after=len(paste) - 1)
    assert cli.read_user_message("> ") == ("\n".join(paste), True)


def test_a_bracketed_paste_starting_with_a_fence_is_sent_as_is_236(monkeypatch):
    _feed(monkeypatch, ['"""Doc."""\nx = 1\n'], pending_after=0)
    monkeypatch.setattr(cli, "_read_block", _no_more_input)
    assert cli.read_user_message("> ") == ('"""Doc."""\nx = 1', True)


def test_an_unclosed_block_ends_at_eof(monkeypatch):
    lines = iter(['"""', "only line"])

    def fake_input(*_a, **_k):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError

    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr(cli, "_stdin_has_pending", lambda *_a, **_k: False)
    assert cli.read_user_message("> ") == ("only line", True)


def test_no_terminal_means_no_pending_input(monkeypatch):
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert cli._stdin_has_pending() is False


def test_a_failing_check_means_no_pending_input(monkeypatch):
    def boom():
        raise ValueError("closed")

    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=boom))
    assert cli._stdin_has_pending() is False


def _echo_graph():
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, MessagesState, StateGraph

    def respond(state):
        return {"messages": [AIMessage(content="ok")]}

    g = StateGraph(MessagesState)
    g.add_node("respond", respond)
    g.add_edge(START, "respond")
    g.add_edge("respond", END)
    return g.compile(checkpointer=MemorySaver())


@pytest.mark.parametrize("pasted_command", ["/reset", "/quit", "!echo hi", "exit"])
def test_the_repl_sends_a_paste_as_one_turn(monkeypatch, pasted_command):
    """The loop runs one turn for a paste, and never a command from inside it."""
    reads = iter([("Why?\n" + pasted_command, True), ("/quit", False)])
    monkeypatch.setattr(cli, "read_user_message", lambda *_a, **_k: next(reads))
    ran_shell = []
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: ran_shell.append(a))
    turns = []
    cli.run_conversation_loop(
        _echo_graph(),
        {"configurable": {"thread_id": "t1"}},
        on_turn=lambda msg, tid: turns.append((msg, tid)),
    )
    assert turns == [("Why?\n" + pasted_command, "t1")]
    assert ran_shell == []
