"""Cross-invocation session persistence for langstage-cli (gh #102).

Claude-Code-style continuity at the terminal: a plain ``langstage-cli "..."`` run
persists its conversation so a later ``langstage-cli --continue`` (or ``--resume
<id>``) can pick it back up — WITHOUT the user baking a durable checkpointer into
their own graph. The CLI owns the store; any ``CompiledGraph`` (including ``--demo``)
becomes resumable.

Two pieces live here:

* **The durable store location.** State is a per-workspace SQLite file under the
  config home — ``<config-home>/sessions/<workspace-hash>.sqlite`` — where the config
  home honours ``LANGSTAGE_CONFIG_HOME`` (then legacy ``DEEPAGENTS_CONFIG_HOME``),
  defaulting to ``~/.langstage``. A dedicated ``LANGSTAGE_CLI_SESSIONS_DIR`` overrides
  the whole sessions directory (used to keep tests hermetic). Keying by the resolved
  workspace path matches how the CLI already resolves its workspace, so two projects
  never share a thread namespace. The *checkpointer itself* is attached by the CLI at
  run time (an ``AsyncSqliteSaver`` over this file) — see ``cli.py``.

* **A small session index** (a JSON sidecar next to the sqlite file) mapping each
  ``thread_id`` to ``created`` / ``updated`` timestamps and a snippet of the first user
  message, so ``--resume <id>`` can target one, ``--list-sessions`` can show them, and
  ``--continue`` can pick the most-recently-updated thread.
"""

import hashlib
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

from langstage_core.host.config import _global_toml_path

# Env override for the whole sessions directory. Primarily a hermeticity lever (tests
# point it at a temp dir); a user could also relocate the store with it. Deliberately
# separate from LANGSTAGE_CONFIG_HOME so pointing it at a temp dir never perturbs config
# resolution.
_SESSIONS_DIR_ENV = "LANGSTAGE_CLI_SESSIONS_DIR"

_SNIPPET_MAX = 60

# The ids the CLI mints itself (uuid4). Only these are shortened for display.
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_SHORT_ID_MIN = 8


def _config_home() -> Path:
    """The LangStage config home — ``LANGSTAGE_CONFIG_HOME`` (then legacy
    ``DEEPAGENTS_CONFIG_HOME``), else ``~/.langstage``.

    An override is resolved by core's ``_global_toml_path()`` — the same function that
    locates the global ``config.toml`` — so sessions live beside the config the CLI
    already reads, and the legacy ``DEEPAGENTS_CONFIG_HOME`` gets core's one-time
    deprecation notice instead of being honored silently (gh #154). With no override the
    store stays under ``~/.langstage`` even when only a legacy ``~/.deepagents`` config
    file exists (sessions are a LangStage-era feature; nothing to migrate)."""
    if config_home_source() == "default":
        return Path.home() / ".langstage"
    return _global_toml_path().parent


def config_home_source() -> str:
    """Which env var (if any) relocates the config home, for ``--show-config``'s
    ``[source]`` column — a label only; the value is always resolved through core."""
    for var in ("LANGSTAGE_CONFIG_HOME", "DEEPAGENTS_CONFIG_HOME"):
        if os.getenv(var):
            return f"env:{var}"
    return "default"


def sessions_dir() -> Path:
    """Directory holding every workspace's session store + index."""
    override = os.getenv(_SESSIONS_DIR_ENV)
    if override:
        return Path(override).expanduser()
    return _config_home() / "sessions"


def workspace_key(workspace: Path) -> str:
    """A stable, filesystem-safe key for a resolved workspace path.

    A short SHA-256 hex of the absolute path: stable across runs, collision-safe in
    practice, and never leaks the path into a filename.
    """
    resolved = str(Path(workspace).expanduser().resolve())
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]


def db_path(workspace: Path) -> Path:
    """Path to this workspace's SQLite checkpoint store (parent dir ensured)."""
    d = sessions_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{workspace_key(workspace)}.sqlite"


def _index_path(workspace: Path) -> Path:
    return sessions_dir() / f"{workspace_key(workspace)}.index.json"


def _snippet(text: Optional[str]) -> str:
    """A one-line, length-capped preview of the first user message."""
    if not text:
        return ""
    flat = " ".join(str(text).split())
    return flat if len(flat) <= _SNIPPET_MAX else flat[:_SNIPPET_MAX] + "…"


# How long a run waits for another run's index update, which takes milliseconds.
_LOCK_WAIT = 10.0


@contextmanager
def _index_lock(workspace: Path) -> Iterator[None]:
    """Hold the workspace's index for one load, change and save (gh #258).

    Two runs in one directory used to write over each other: the list was wiped, a run was
    never listed, or it failed before it started. The operating system frees the lock when
    a process ends, however it ends. Raises ``OSError`` if another run keeps it.
    """
    path = _index_path(workspace).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + _LOCK_WAIT
    with open(path, "a+b") as f:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise OSError(f"another run is holding {path}") from None
                time.sleep(0.01)
        try:
            yield
        finally:
            if os.name == "nt":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            # Elsewhere, closing the file frees it.


def _parse_index(text: str) -> Dict[str, dict]:
    """The sessions in an index file's text; ``ValueError`` when it isn't one."""
    # Older versions could leave the end of a longer write after a complete index.
    data, _ = json.JSONDecoder().raw_decode(text.lstrip())
    sessions = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(sessions, dict):
        raise ValueError("not a session index")
    return sessions


def _read_index(workspace: Path) -> str:
    path = _index_path(workspace)
    for attempt in range(20):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:  # Windows, in the instant another run replaces the file
            if attempt == 19:
                raise
            time.sleep(0.01)
    return ""


def load_index(workspace: Path) -> Dict[str, dict]:
    """Load the workspace's ``thread_id -> {created, updated, first_message}`` map.

    A missing or unreadable index degrades to empty — a corrupt sidecar must never
    stop the CLI from running a turn.
    """
    try:
        return _parse_index(_read_index(workspace))
    except (OSError, ValueError):
        return {}


def _load_for_update(workspace: Path) -> Dict[str, dict]:
    """The index about to be changed and saved. One that can't be read is moved aside, not
    saved over, so its sessions can still be recovered by hand."""
    try:
        return _parse_index(_read_index(workspace))
    except FileNotFoundError:
        return {}
    except ValueError:
        path = _index_path(workspace)
        aside = path.with_suffix(f".damaged-{int(time.time())}.json")
        path.replace(aside)
        print(
            f"Note: the list of earlier sessions could not be read. It was moved to {aside}, "
            "and a new list was started.",
            file=sys.stderr,
        )
        return {}


def _save_index(workspace: Path, sessions: Dict[str, dict]) -> None:
    path = _index_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"sessions": sessions}, indent=2), encoding="utf-8")
    try:
        for attempt in range(20):
            try:
                tmp.replace(path)  # a swap, so a crash mid-write can't corrupt the index
                return
            except PermissionError:  # Windows, while another run is reading it
                if attempt == 19:
                    raise
                time.sleep(0.01)
    finally:
        tmp.unlink(missing_ok=True)


def record_session(workspace: Path, thread_id: str, first_message: Optional[str] = None) -> None:
    """Register a NEW thread in the index (no-op if it already exists).

    Called when a fresh session starts, so ``--continue`` / ``--list-sessions`` can see
    it even if the run later errors.
    """
    with _index_lock(workspace):
        sessions = _load_for_update(workspace)
        if thread_id in sessions:
            return
        now = time.time()
        sessions[thread_id] = {
            "created": now,
            "updated": now,
            "first_message": _snippet(first_message),
        }
        _save_index(workspace, sessions)


def touch_session(
    workspace: Path,
    thread_id: str,
    first_message: Optional[str] = None,
    *,
    agent_checkpointer: bool = False,
    agent: Optional[str] = None,
) -> None:
    """Bump a thread's ``updated`` timestamp (creating the entry if missing).

    ``first_message`` fills the snippet only if it is still empty — so the FIRST user
    message of a session sticks, and ``--continue`` orders by real recency of use.

    ``agent_checkpointer`` marks a session whose state lives in the agent's OWN
    checkpointer, not the CLI's store (``"checkpointer": "agent"``), so the session list
    and a resume can say the CLI holds no history for it (gh #128).

    ``agent`` is the resolved agent spec the turn ran (gh #215). It is recorded when the
    entry is created, or filled into an older entry that has none; an entry that already
    names an agent keeps it, so the session stays attributed to the agent that made it.
    """
    with _index_lock(workspace):
        sessions = _load_for_update(workspace)
        entry = sessions.get(thread_id)
        now = time.time()
        if entry is None:
            entry = {"created": now, "updated": now, "first_message": _snippet(first_message)}
            if agent_checkpointer:
                entry["checkpointer"] = "agent"
            if agent:
                entry["agent"] = agent
            sessions[thread_id] = entry
        else:
            entry["updated"] = now
            if not entry.get("first_message") and first_message:
                entry["first_message"] = _snippet(first_message)
            if agent and not entry.get("agent"):
                entry["agent"] = agent
        _save_index(workspace, sessions)


def most_recent_thread(workspace: Path, agent: Optional[str] = None) -> Optional[str]:
    """The most-recently-updated thread id for this workspace, or ``None`` if none.

    With ``agent``, only sessions recorded for that agent count, plus older entries that
    record no agent (written before gh #215), so ``--continue`` never picks up a session
    another agent made.
    """
    sessions = load_index(workspace)
    if agent is not None:
        sessions = {t: e for t, e in sessions.items() if e.get("agent") in (None, "", agent)}
    if not sessions:
        return None
    return max(sessions.items(), key=lambda kv: kv[1].get("updated", 0))[0]


def thread_is_paused(workspace: Path, thread_id: str) -> bool:
    """Whether the thread's latest checkpoint in the CLI's store ends on an ``interrupt()``.

    Read from the store itself, not through a graph, so it works whichever agent is
    loaded (gh #215): a graph without the interrupting node sees no pending task and
    would otherwise let a new message stack onto the paused turn. Anything unreadable
    (no store, no such thread, an agent-owned checkpointer) counts as not paused.
    """
    path = sessions_dir() / f"{workspace_key(workspace)}.sqlite"
    if not path.is_file():
        return False
    try:
        import sqlite3

        from langgraph.checkpoint.sqlite import SqliteSaver

        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            saver = SqliteSaver(conn)
            saver.is_setup = True  # read-only: the tables exist, never create them
            tup = saver.get_tuple({"configurable": {"thread_id": thread_id}})
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - a store we can't read is "not paused"
        return False
    if tup is None:
        return False
    return any(w[1] == "__interrupt__" for w in (tup.pending_writes or ()))


def resolve_thread(workspace: Path, ref: str) -> Optional[str]:
    """Resolve a ``--resume`` reference to a full thread id.

    Accepts an exact id or an unambiguous prefix (``--list-sessions`` shows CLI-minted
    UUIDs in a short form, see ``display_id``). Returns the full id, or ``None`` if it matches nothing / is
    ambiguous.
    """
    matches = match_threads(workspace, ref)
    return matches[0] if len(matches) == 1 else None


def match_threads(workspace: Path, ref: str) -> List[str]:
    """Every thread id a ``--resume`` reference could mean: ``[ref]`` for an exact id,
    else each id starting with ``ref``, most-recently-updated first.

    More than one match is an ambiguous prefix, which the caller reports as such rather
    than as "no match" (gh #124).
    """
    sessions = load_index(workspace)
    if ref in sessions:
        return [ref]
    matches = [(tid, e) for tid, e in sessions.items() if tid.startswith(ref)]
    matches.sort(key=lambda kv: kv[1].get("updated", 0), reverse=True)
    return [tid for tid, _ in matches]


def display_id(thread_id: str, others: Iterable[str] = ()) -> str:
    """How a session id is printed (gh #188).

    A CLI-minted UUID is shortened to its shortest prefix of at least 8 characters
    that no id in ``others`` shares, like ``git log --abbrev``. Any other id (a pinned
    ``[configurable] thread_id`` the user named, e.g. ``project-alpha``) is printed in
    full: such names often share a prefix, and the user has to type one back to
    ``--resume``. Either form is accepted by ``--resume``.
    """
    if not _UUID_RE.match(thread_id):
        return thread_id
    rivals = [o for o in others if o != thread_id]
    n = _SHORT_ID_MIN
    while n < len(thread_id) and any(o.startswith(thread_id[:n]) for o in rivals):
        n += 1
    return thread_id[:n]


def list_sessions(workspace: Path) -> List[Tuple[str, dict]]:
    """All sessions for this workspace, most-recently-updated first."""
    sessions = load_index(workspace)
    return sorted(sessions.items(), key=lambda kv: kv[1].get("updated", 0), reverse=True)
