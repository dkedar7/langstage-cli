"""Piped input next to a MESSAGE: sent with ``-f -``, else a note says it wasn't (gh #256)."""

import os
import subprocess
import sys

import pytest
from click.testing import CliRunner

from langstage_cli.cli import main

NOTE = "add -f - to send both"
CMD = [sys.executable, "-c", "from langstage_cli.cli import main; main()", "--demo"]


def _run(tmp_path, *args, **kwargs):
    env = {**os.environ, "LANGSTAGE_CLI_SESSIONS_DIR": str(tmp_path / "s"), "PYTHONUTF8": "1"}
    return subprocess.run(
        [*CMD, *args], capture_output=True, text=True, cwd=tmp_path, env=env, timeout=120, **kwargs
    )


def test_dash_file_sends_the_input_then_the_message(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    r = CliRunner().invoke(main, ["--demo", "-f", "-", "explain"], input="line 1\nline 2\n")
    assert r.exit_code == 0, r.output
    assert r.stdout == "(demo agent) You said: line 1\nline 2\n\nexplain\n"
    assert r.stderr == ""


def test_dash_file_alone_is_the_message(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    r = CliRunner().invoke(main, ["--demo", "-f", "-"], input="line 1\nline 2\n")
    assert r.exit_code == 0, r.output
    assert r.stdout == "(demo agent) You said: line 1\nline 2\n"


@pytest.mark.parametrize("message", [[], ["explain"]])
def test_dash_file_with_nothing_piped_is_an_error(tmp_path, monkeypatch, message):
    monkeypatch.chdir(tmp_path)
    r = CliRunner().invoke(main, ["--demo", "-f", "-", *message], input="")
    assert r.exit_code == 1 and "no message on stdin" in r.stderr and r.stdout == ""


def test_an_empty_message_or_a_real_file_is_still_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "p.txt").write_text("hi", encoding="utf-8")
    assert CliRunner().invoke(main, ["--demo", "-f", "-", ""], input="x").exit_code == 64
    r = CliRunner().invoke(main, ["--demo", "-f", "p.txt", "explain"], input="x")
    assert r.exit_code == 64 and "Cannot use both" in r.stderr


# --- the note, through real file descriptors ---


def _assert_message_only(r, note):
    assert r.returncode == 0, r.stderr
    assert r.stdout == "(demo agent) You said: explain\n"
    assert r.stderr.count(NOTE) == (1 if note else 0), r.stderr
    if note:
        assert len(r.stderr.strip().splitlines()) == 1, r.stderr


def test_a_pipe_with_data_gets_a_note_and_is_not_read(tmp_path):
    read, write = os.pipe()
    try:
        os.write(write, b"TypeError: x is None\n")
        # The writer stays open: reading to the end would wait forever.
        _assert_message_only(_run(tmp_path, "explain", stdin=read), note=True)
        assert os.read(read, 100) == b"TypeError: x is None\n"
    finally:
        os.close(read)
        os.close(write)


def test_a_redirected_file_gets_a_note(tmp_path):
    path = tmp_path / "error.txt"
    path.write_text("TypeError\n", encoding="utf-8")
    with path.open("rb") as f:
        _assert_message_only(_run(tmp_path, "explain", stdin=f), note=True)
    path.write_text("", encoding="utf-8")
    with path.open("rb") as f:
        _assert_message_only(_run(tmp_path, "explain", stdin=f), note=False)


def test_an_idle_open_pipe_never_blocks_and_is_silent(tmp_path):
    read, write = os.pipe()
    try:
        _assert_message_only(_run(tmp_path, "explain", stdin=read), note=False)
    finally:
        os.close(read)
        os.close(write)


def test_an_empty_closed_pipe_and_dev_null_are_silent(tmp_path):
    _assert_message_only(_run(tmp_path, "explain", input=""), note=False)
    _assert_message_only(_run(tmp_path, "explain", stdin=subprocess.DEVNULL), note=False)


def test_with_dash_file_there_is_no_note(tmp_path):
    r = _run(tmp_path, "-f", "-", "explain", input="TypeError\n")
    assert r.stdout == "(demo agent) You said: TypeError\n\nexplain\n" and r.stderr == ""


@pytest.mark.skipif(sys.platform == "win32", reason="needs a pty")
def test_a_terminal_is_silent(tmp_path):
    master, slave = os.openpty()
    try:
        os.write(master, b"typed ahead\n")
        _assert_message_only(_run(tmp_path, "explain", stdin=slave), note=False)
    finally:
        os.close(master)
        os.close(slave)
