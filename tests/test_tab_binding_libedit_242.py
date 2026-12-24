"""gh #242: Tab completion is bound in the loaded readline library's syntax, not by OS.

On Linux, a Python whose readline is libedit (every uv-managed Python) ignored the
GNU ``tab: complete`` binding, so Tab did nothing.
"""

from types import SimpleNamespace

from langstage_cli import cli

LIBEDIT = "Importing this module enables command line editing using libedit readline."
GNU = "Importing this module enables command line editing using GNU readline."


def test_backend_attribute_decides_when_present():
    assert (
        cli._tab_binding(SimpleNamespace(backend="editline", __doc__=GNU)) == "bind ^I rl_complete"
    )
    assert cli._tab_binding(SimpleNamespace(backend="readline", __doc__=LIBEDIT)) == "tab: complete"


def test_docstring_decides_on_older_pythons():
    assert cli._tab_binding(SimpleNamespace(__doc__=LIBEDIT)) == "bind ^I rl_complete"
    assert cli._tab_binding(SimpleNamespace(__doc__=GNU)) == "tab: complete"
    assert cli._tab_binding(SimpleNamespace(__doc__=None)) == "tab: complete"


def test_setup_binds_libedit_syntax_on_linux_with_libedit(monkeypatch):
    bound = []
    fake = SimpleNamespace(
        backend="editline",
        __doc__=LIBEDIT,
        set_completer=lambda f: None,
        set_completer_delims=lambda d: None,
        parse_and_bind=bound.append,
    )
    monkeypatch.setattr(cli, "readline", fake, raising=False)
    monkeypatch.setattr(cli, "HAS_READLINE", True)
    monkeypatch.setattr(cli.sys, "platform", "linux")
    cli.setup_readline_completion()
    assert bound == ["bind ^I rl_complete"]
