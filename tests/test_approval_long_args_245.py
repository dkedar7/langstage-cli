"""The approval card no longer hides the end of a long argument (gh #245).

Each value was cut at 80 characters, so `cd /srv/app && … && rm -rf /srv/app/data` was
approved without its end ever being shown. Values now show whole up to 1,000
characters; a longer one says how much is hidden, and the menu offers "Show full
arguments", which prints every value uncut (still escaped).
"""

import io
from contextlib import redirect_stdout

import pytest

from langstage_cli import cli

CMD = (
    "cd /srv/app && python -m pip install -r requirements.txt && python -m pytest -q tests"
    " && rm -rf /srv/app/data"
)


def _frame(**args):
    return {
        "action_requests": [{"name": "execute", "args": args}],
        "review_configs": [{"action_name": "execute", "allowed_decisions": ["approve", "reject"]}],
        "allowed_decisions": ["approve", "reject"],
    }


@pytest.fixture
def tty(monkeypatch):
    monkeypatch.setattr(cli, "_is_a_tty", lambda *a, **k: True)
    monkeypatch.setattr(cli, "_stdin_drives_menu", lambda: True)


def _choose(monkeypatch, *labels):
    shown = []
    picks = iter(labels)

    def fake_select(options, prompt=""):
        shown.append(list(options))
        return options.index(next(picks))

    monkeypatch.setattr(cli, "select_option", fake_select)
    return shown


def test_a_shell_command_is_shown_whole():
    label, preview = cli.format_interrupt_request({"name": "execute", "args": {"command": CMD}})
    assert label == "execute"
    assert preview == f"command={CMD}"
    assert not cli._approval_was_cut(_frame(command=CMD))


def test_a_value_past_the_cap_says_how_much_is_hidden():
    body = "x" * 1000 + "TAIL" + "y" * 196
    _, preview = cli.format_interrupt_request({"name": "write_file", "args": {"content": body}})
    assert preview.endswith("… (200 more characters)")
    assert "TAIL" not in preview
    _, full = cli.format_interrupt_request(
        {"name": "write_file", "args": {"content": body}}, limit=None
    )
    assert "TAIL" in full


def test_show_full_arguments_prints_every_value_then_asks_again(tty, monkeypatch):
    body = "line1\n\x1b[2J" + "z" * 1200 + " && rm -rf /"
    shown = _choose(monkeypatch, "Show full arguments", "Approve all actions")
    out = io.StringIO()
    with redirect_stdout(out):
        resume = cli.handle_interrupt_input(1, interrupt=_frame(command=body))
    assert resume == {"decisions": [{"type": "approve"}]}
    assert shown[0] == shown[1]
    assert "Show full arguments" in shown[0]
    text = out.getvalue()
    assert "&& rm -rf /" in text
    assert "\x1b[2J" not in text and "\\x1b[2J" in text  # still escaped
    assert "\\n" in text  # a newline can't start a forged line


def test_no_show_full_entry_when_nothing_was_cut(tty, monkeypatch):
    shown = _choose(monkeypatch, "Approve all actions")
    with redirect_stdout(io.StringIO()):
        cli.handle_interrupt_input(1, interrupt=_frame(command=CMD))
    assert "Show full arguments" not in shown[0]


def test_a_generic_interrupt_gets_the_entry_too(tty, monkeypatch):
    frame = {"action_requests": [{"question": "Write this?", "body": "b" * 1500 + "END"}]}
    shown = _choose(monkeypatch, "Show full arguments", "Exit")
    out = io.StringIO()
    with redirect_stdout(out), pytest.raises(SystemExit) as e:
        cli.handle_interrupt_input(1, is_generic=True, interrupt=frame)
    assert e.value.code == cli.EXIT_PAUSED
    assert shown[0] == ["Provide a response", "Show full arguments", "Exit"]
    assert "END" in out.getvalue()
