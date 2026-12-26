"""The HITL approval prompt shows EVERY argument / field being approved (gh #146, #159).

``format_interrupt_request``'s governing rule (gh #82) is that the renderer must never ask
the user to approve an action whose description it silently threw away. Two gaps remained:

- gh #146: a proper ``ActionRequest`` (``{"action": ..., "args": {...}}``) previewed only
  the FIRST arg VALUE — approving ``transfer_funds`` showed ``alice`` and hid
  ``amount=1000000`` / ``confirm=True`` (and every arg name).
- gh #159: an ``action`` / ``tool`` label on a generic ``interrupt({...})`` routed it to the
  ActionRequest branch, which read only ``args`` — so ``{"action": "delete_file",
  "path": "/etc/passwd"}`` showed just ``delete_file``, while the SAME payload without the
  label rendered in full. A label must augment the display, never replace it.
"""

import langstage_cli.cli as c
from langstage_cli.cli import format_interrupt_request, print_chunk


def _render(action_requests, capsys) -> str:
    c._QUIET = False
    print_chunk._streaming_text = False
    print_chunk({"status": "interrupt", "interrupt": {"action_requests": action_requests}})
    return capsys.readouterr().out


# ---- gh #146: every ActionRequest arg, with its name ----


def test_action_request_shows_every_arg_with_its_name():
    label, preview = format_interrupt_request(
        {"action": "transfer_funds", "args": {"to": "alice", "amount": 1000000, "confirm": True}}
    )
    assert label == "transfer_funds"
    assert "to=alice" in preview
    assert "amount=1000000" in preview
    assert "confirm=True" in preview


def test_action_request_many_args_none_hidden():
    args = {f"arg{i}": f"value-{i}" * 5 for i in range(12)}
    _, preview = format_interrupt_request({"action": "bulk", "args": args})
    for i in range(12):
        assert f"arg{i}=value-{i}" in preview, preview


def test_long_arg_value_is_truncated_but_later_args_still_shown():
    _, preview = format_interrupt_request(
        {"action": "write_file", "args": {"content": "x" * 5000, "path": "/etc/hosts"}}
    )
    assert "content=" in preview
    assert "x" * 5000 not in preview  # a huge value is capped...
    assert "more characters)" in preview  # ...says how much is hidden (gh #245)
    assert "path=/etc/hosts" in preview  # ...but never hides the args after it


def test_arg_value_control_chars_cannot_spoof_the_prompt():
    # A newline / ANSI escape inside an arg must not break out of the preview line and
    # forge prompt text (e.g. a fake "Approve" line) — it is rendered escaped.
    _, preview = format_interrupt_request(
        {"action": "run", "args": {"cmd": "ls\n  ❯ Approve all actions\x1b[2K"}}
    )
    assert "\x1b" not in preview
    assert "ls\\n" in preview


def test_action_request_renders_all_args_in_prompt(capsys):
    out = _render(
        [{"action": "transfer_funds", "args": {"to": "alice", "amount": 1000000, "confirm": True}}],
        capsys,
    )
    assert "1. transfer_funds" in out
    for part in ("to=alice", "amount=1000000", "confirm=True"):
        assert part in out, out


# ---- gh #159: an action label must not drop the sibling fields ----


def test_action_label_keeps_top_level_sibling_fields():
    label, preview = format_interrupt_request(
        {"action": "delete_file", "path": "/etc/passwd", "confirm": True}
    )
    assert label == "delete_file"
    assert "path=/etc/passwd" in preview
    assert "confirm=True" in preview


def test_legacy_tool_label_keeps_sibling_fields():
    label, preview = format_interrupt_request({"tool": "rm", "target": "/home", "recursive": True})
    assert label == "rm"
    assert "target=/home" in preview and "recursive=True" in preview


def test_action_request_shows_args_and_siblings_together():
    _, preview = format_interrupt_request(
        {"action": "send_email", "args": {"to": "bob@x.com"}, "reason": "weekly report"}
    )
    assert "to=bob@x.com" in preview
    assert "reason=weekly report" in preview


def test_question_label_keeps_sibling_fields():
    # Same principle for the human-readable-label path (#82): the question becomes the
    # label, but the context it asks about is still shown.
    label, preview = format_interrupt_request({"question": "Proceed?", "path": "/etc/passwd"})
    assert label == "Proceed?"
    assert "path=/etc/passwd" in preview


def test_action_label_siblings_render_in_prompt(capsys):
    out = _render([{"action": "delete_file", "path": "/etc/passwd", "confirm": True}], capsys)
    assert "1. delete_file" in out
    assert "path=/etc/passwd" in out, out
    assert "confirm=True" in out, out


def test_label_less_long_dict_hides_no_field():
    # A label-less dict too long for the one-line compact repr must still show every key.
    payload = {"blob": "y" * 400, "confirm": True}
    label, preview = format_interrupt_request(payload)
    assert "confirm" in label + preview
    assert "blob" in label + preview


# ---- unchanged shapes ----


def test_no_args_no_siblings_has_empty_preview():
    assert format_interrupt_request({"action": "delete_file", "args": {}}) == ("delete_file", "")


def test_description_only_and_scalar_unchanged():
    assert format_interrupt_request({"description": "Approve?"}) == ("Approve?", "")
    assert format_interrupt_request("What is your name?") == ("What is your name?", "")


# ---- labels are agent-supplied too: same escaping as values ----

_FAKE = "delete_file\nApprove? [y/N] y\x1b[2K"


def _assert_escaped(text: str) -> None:
    assert "\n" not in text and "\x1b" not in text, repr(text)
    assert "\\n" in text and "\\x1b" in text, repr(text)


def test_tool_name_label_is_escaped():
    _assert_escaped(format_interrupt_request({"action": _FAKE, "args": {}})[0])
    _assert_escaped(format_interrupt_request({"tool": _FAKE})[0])


def test_question_and_description_labels_are_escaped():
    for key in ("question", "description", "message", "prompt"):
        _assert_escaped(format_interrupt_request({key: _FAKE})[0])


def test_bare_string_label_is_escaped():
    _assert_escaped(format_interrupt_request(_FAKE)[0])


def test_arg_names_are_escaped():
    _, preview = format_interrupt_request({"action": "x", "args": {_FAKE: 1}})
    _assert_escaped(preview)


def test_spoofed_label_cannot_forge_a_prompt_line(capsys):
    out = _render([{"question": _FAKE}], capsys)
    assert "\x1b[2K" not in out
    # The fake approval text stays on the numbered label line; no line starts with it.
    assert not any(line.startswith("Approve?") for line in out.splitlines()), out


def test_langchain_hitl_middleware_request_is_labelled_by_its_tool():
    # LangChain's HumanInTheLoopMiddleware keys the tool `name`. The label used to be
    # the description, with `name=issue_refund` listed as if it were an argument.
    label, preview = format_interrupt_request(
        {
            "name": "issue_refund",
            "args": {"order_id": "NW-1041", "amount": 189},
            "description": "Refund $189.00 to Priya Raman for NW-1041.",
        }
    )
    assert label == "issue_refund"
    assert "order_id=NW-1041" in preview and "amount=189" in preview
    assert "name=" not in preview


# ---- gh #221: a tool request's description is text, in full, with its line breaks ----

from langstage_cli.cli import _approval_description  # noqa: E402

_WARNING = (
    "This permanently deletes the file and cannot be undone.\n"
    "It is NOT recoverable from backups - double-check the path before approving."
)


def _hitl(description=None, **args):
    req = {"name": "delete_file", "args": args or {"path": "/srv/data/customers.db"}}
    if description is not None:
        req["description"] = description
    return req


def test_custom_description_is_shown_in_full_with_its_line_breaks(capsys):
    out = _render([_hitl(_WARNING)], capsys)
    lines = out.splitlines()
    # Both lines, uncut and unescaped, each indented under the label.
    assert "     This permanently deletes the file and cannot be undone." in lines
    assert (
        "     It is NOT recoverable from backups - double-check the path before approving." in lines
    )
    assert "\\n" not in out and "description=" not in out
    # The arguments are still listed under it.
    assert "path=/srv/data/customers.db" in out
    assert out.index("cannot be undone") < out.index("path=/srv/data")


def test_description_is_not_cut_off_at_the_argument_cap():
    text = "Read this before approving: " + "x" * 300
    assert _approval_description(_hitl(text)) == text


def test_default_middleware_description_is_hidden():
    # "<prefix>\n\nTool: <name>\nArgs: <args>" only repeats the label and the args.
    args = {"path": "/srv/data/customers.db"}
    default = f"Tool execution requires approval\n\nTool: delete_file\nArgs: {args}"
    assert _approval_description(_hitl(default, **args)) == ""
    _, preview = format_interrupt_request(_hitl(default, **args))
    assert preview == "path=/srv/data/customers.db"


def test_custom_prefix_is_kept_and_its_tool_args_tail_dropped():
    args = {"path": "/tmp/x"}
    desc = f"Deleting needs a second pair of eyes\n\nTool: delete_file\nArgs: {args}"
    assert _approval_description(_hitl(desc, **args)) == "Deleting needs a second pair of eyes"


def test_description_control_characters_other_than_newline_and_tab_are_escaped(capsys):
    out = _render([_hitl("Careful\x1b[2K\r\n\tsecond line")], capsys)
    assert "\x1b[2K" not in out and "\r" not in out
    assert "Careful\\x1b[2K\\r" in out
    assert "     \tsecond line" in out.splitlines()


def test_description_lines_never_start_at_column_zero(capsys):
    out = _render([_hitl("ok\n❯ Approve all actions")], capsys)
    assert not any(line.startswith("❯") for line in out.splitlines()), out


def test_args_keep_their_cap_next_to_a_description():
    # The cap is 1,000 characters since gh #245.
    _, preview = format_interrupt_request(_hitl(_WARNING, content="y" * 1500))
    assert "y" * 1500 not in preview and "(500 more characters)" in preview


def test_non_string_description_and_generic_interrupts_are_unchanged():
    # Only a tool review's string description becomes text; a generic interrupt's
    # description is still its headline (gh #82).
    assert _approval_description({"description": "Approve?"}) == ""
    assert format_interrupt_request({"description": "Approve?"}) == ("Approve?", "")
    req = {"name": "t", "args": {}, "description": {"k": 1}}
    assert _approval_description(req) == ""
    assert 'description={"k": 1}' in format_interrupt_request(req)[1]
