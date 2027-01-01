"""Runs at the same time in one directory keep the session list intact (gh #258)."""

import json
import subprocess
import sys

import pytest
from click.testing import CliRunner

from langstage_cli import sessions
from langstage_cli.cli import main


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("LANGSTAGE_CLI_SESSIONS_DIR", str(tmp_path / "sessions"))
    return tmp_path


def test_every_run_is_listed_when_several_write_at_once(ws):
    code = (
        "import sys; from pathlib import Path; from langstage_cli import sessions\n"
        "for i in range(25): sessions.touch_session(Path(sys.argv[1]), f'{sys.argv[2]}-{i}', 'hi ' * i)"
    )
    runs = [
        subprocess.Popen([sys.executable, "-c", code, str(ws), str(n)], stderr=subprocess.PIPE)
        for n in range(4)
    ]
    for run in runs:
        _, err = run.communicate(timeout=120)
        assert run.returncode == 0, err.decode()
    assert len(sessions.list_sessions(ws)) == 100
    assert not list((ws / "sessions").glob("*.tmp"))


def test_a_stray_ending_from_an_older_version_is_read(ws):
    sessions.touch_session(ws, "earlier", "one")
    path = sessions._index_path(ws)
    path.write_text(path.read_text(encoding="utf-8") + "\n  }\n}", encoding="utf-8")
    sessions.touch_session(ws, "next", "two")
    assert {t for t, _ in sessions.list_sessions(ws)} == {"earlier", "next"}
    json.loads(path.read_text(encoding="utf-8"))


def test_a_damaged_list_is_moved_aside_not_saved_over(ws, capsys):
    sessions.touch_session(ws, "earlier", "one")
    path = sessions._index_path(ws)
    path.write_text('{"sessions": {"earlier": {"cre', encoding="utf-8")
    sessions.touch_session(ws, "next", "two")
    (aside,) = path.parent.glob("*.damaged-*.json")
    assert "earlier" in aside.read_text(encoding="utf-8") and aside.name in capsys.readouterr().err
    assert [t for t, _ in sessions.list_sessions(ws)] == ["next"]


def test_a_problem_with_the_list_does_not_stop_the_turn(ws, monkeypatch):
    def full(*a, **k):
        raise OSError("No space left on device")

    monkeypatch.setattr(sessions, "touch_session", full)
    with CliRunner().isolated_filesystem(temp_dir=ws):
        result = CliRunner().invoke(main, ["--demo", "hello"])
    assert result.exit_code == 0 and "hello" in result.stdout
    assert "No space left" in result.stderr
