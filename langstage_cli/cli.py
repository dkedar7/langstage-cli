"""
CLI for running arbitrary LangGraph agents from the terminal.
Styled after Claude Code / nanocode.
"""

import asyncio
import atexit
import concurrent.futures
import copy
import json
import os
import queue
import re
import select
import signal
import stat
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager
from importlib.metadata import PackageNotFoundError, version as _pkg_version
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import click

from langstage_cli.exit_codes import EXIT_PAUSED, EXIT_USAGE, Command

from langstage_core import apply_workspace, decisions_resume, load_agent_spec
from langstage_core.console import safe_print, safe_write
from langstage_core.host.config import _env_bool_strict, _warn_malformed_env_value
from langstage_cli import config as config_module
from langstage_cli import sessions

# Platform-specific imports for keyboard input
IS_WINDOWS = sys.platform == "win32"
if IS_WINDOWS:
    import msvcrt
else:
    import termios
    import tty

# Try to import readline for tab completion (not available on all platforms)
try:
    import readline

    HAS_READLINE = True
except ImportError:
    HAS_READLINE = False


# ANSI color codes (matching nanocode style)
RESET, BOLD, DIM = "\033[0m", "\033[1m", "\033[2m"
ITALIC, UNDERLINE = "\033[3m", "\033[4m"
BLUE, CYAN, GREEN, YELLOW, RED = "\033[34m", "\033[36m", "\033[32m", "\033[33m", "\033[31m"
MAGENTA, WHITE, GRAY = "\033[35m", "\033[37m", "\033[90m"

# Bright variants for gradient effects
BRIGHT_CYAN, BRIGHT_BLUE = "\033[96m", "\033[94m"
BRIGHT_GREEN, BRIGHT_YELLOW = "\033[92m", "\033[93m"

# Scriptable single-shot output (gh #53). When a single-shot run is piped (stdout
# is not a TTY) or --quiet is passed, we suppress every decoration — the header
# box, welcome text, "Loaded" line, spinner, tool-call chatter, and timing — and
# strip ANSI, so the pipe/file receives ONLY the agent's reply. Toggled once in
# main(); the render helpers below read it as a module global.
_QUIET = False
# A dumb terminal (TERM=dumb: Emacs shell/compile, vim :!, serial consoles) shows escape
# sequences as literal text, so it gets none at all: no color (via _disable_ansi()), no
# animated spinner, no line clears or cursor hide/show, and a typed-number approval
# menu instead of the arrow-key one. Set once in main(). (gh #182)
_DUMB_TERM = False


def _is_dumb_term() -> bool:
    """``TERM=dumb``: the long-standing "this terminal can't do escapes" convention."""
    return os.environ.get("TERM", "").strip().lower() == "dumb"


def _is_a_tty(stream) -> bool:
    """``stream.isatty()`` that never raises.

    A replaced or closed stream (pytest capture, a detached service, a stream
    swapped for a plain object) may lack ``isatty`` or raise ``ValueError`` on a
    closed file. Treat anything unknowable as "not a terminal" — the safe default
    for both the quiet/scriptable decision and the interactive-approval guard.
    """
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


# The pipe names MSYS2 / Cygwin terminals (mintty, Git Bash) give a pty on Windows.
_MSYS_PTY_RE = re.compile(r"\\(cygwin|msys)-[0-9a-f]+-pty[0-9]+-(from|to)-master")


def _is_msys_pty_name(name: str) -> bool:
    """True when a Windows handle's file name is an MSYS2 / Cygwin pty pipe."""
    return bool(_MSYS_PTY_RE.search(name))


def _win_handle_name(stream) -> Optional[str]:
    """The file name behind ``stream``'s Windows handle, or ``None`` if unknowable.

    ``GetFileInformationByHandleEx(FileNameInfo)``. A mintty pty is a named pipe such as
    ``\\msys-1888ae32e00d56aa-pty0-from-master``.
    """
    try:
        import ctypes
        from ctypes import wintypes

        handle = msvcrt.get_osfhandle(stream.fileno())
        size = 4 + 2 * 1024  # DWORD FileNameLength + WCHAR FileName[]
        buf = ctypes.create_string_buffer(size)
        fn = ctypes.windll.kernel32.GetFileInformationByHandleEx
        fn.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        fn.restype = wintypes.BOOL
        if not fn(handle, 2, buf, size):  # 2 = FileNameInfo
            return None
        length = int.from_bytes(buf.raw[:4], "little")
        return buf.raw[4 : 4 + length].decode("utf-16-le", errors="replace")
    except Exception:  # no fileno, no ctypes, a closed handle: unknowable
        return None


def _win_is_console(stream) -> Optional[bool]:
    """Whether ``stream``'s handle is a real console, or ``None`` if unknowable.

    ``NUL`` is a character device, so ``isatty()`` is True for ``<NUL`` and
    ``</dev/null``. ``GetConsoleMode`` fails on it.
    """
    try:
        import ctypes
        from ctypes import wintypes

        handle = msvcrt.get_osfhandle(stream.fileno())
        mode = wintypes.DWORD()
        fn = ctypes.windll.kernel32.GetConsoleMode
        fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        fn.restype = wintypes.BOOL
        return bool(fn(handle, ctypes.byref(mode)))
    except Exception:
        return None


def _stdin_is_interactive(stream=None) -> bool:
    """Whether a human is typing on stdin: a terminal, not a pipe, file or ``NUL``.

    On POSIX this is ``isatty()``. On Windows two cases need more than ``isatty()``:
    a mintty / Git Bash terminal is a pipe (``isatty()`` False) with an MSYS pty
    name, so it counts as interactive, and ``NUL`` (``isatty()`` True) doesn't.
    A real pipe (``echo hi | langstage-cli``) is never interactive. If the Windows
    checks can't run, the ``isatty()`` answer stands.
    """
    stream = sys.stdin if stream is None else stream
    tty = _is_a_tty(stream)
    if not IS_WINDOWS:
        return tty
    if tty:
        console = _win_is_console(stream)
        return tty if console is None else console
    name = _win_handle_name(stream)
    return name is not None and _is_msys_pty_name(name)


def _stdin_drives_menu(stream=None) -> bool:
    """Whether the arrow-key approval menu can read keys from stdin (gh #217).

    On POSIX the menu reads the stdin fd through termios, so it needs ``isatty()``.
    On Windows ``get_key()`` reads keys with ``msvcrt.getch()``, which reads the
    console, not stdin. So stdin itself has to be that console. ``NUL`` passes
    ``isatty()`` but isn't one: it used to reach the menu, and ``getch()`` then
    waited forever for keys nobody would type. A mintty / Git Bash pty is a pipe that
    ``getch()`` can't read either, so it stays "not a terminal" for the menu, though
    it does count as interactive for the REPL's own line input. If the console check
    can't run, the ``isatty()`` answer stands.
    """
    stream = sys.stdin if stream is None else stream
    tty = _is_a_tty(stream)
    if not IS_WINDOWS or not tty:
        return tty
    console = _win_is_console(stream)
    return tty if console is None else console


def _disable_ansi() -> None:
    """Blank every ANSI constant so nothing colorized reaches a pipe, a file or a
    ``NO_COLOR`` terminal (gh #172).

    The render helpers reference these as module globals at call time, so
    reassigning them here strips color everywhere without threading a flag
    through every ``print``. ``render_markdown`` then also drops its ``**``/`` ` ``
    markers cleanly (empty wrappers), leaving plain text.
    """
    global RESET, BOLD, DIM, ITALIC, UNDERLINE, BLUE, CYAN, GREEN, YELLOW, RED
    global MAGENTA, WHITE, GRAY, BRIGHT_CYAN, BRIGHT_BLUE, BRIGHT_GREEN, BRIGHT_YELLOW
    RESET = BOLD = DIM = ITALIC = UNDERLINE = BLUE = CYAN = GREEN = YELLOW = RED = ""
    MAGENTA = WHITE = GRAY = BRIGHT_CYAN = BRIGHT_BLUE = BRIGHT_GREEN = BRIGHT_YELLOW = ""


def _status(msg: str) -> None:
    """Emit a status/diagnostic line off the reply stream: to stderr in quiet
    mode (so it never pollutes the piped answer), to stdout otherwise.

    In quiet/scriptable mode also drop a leading ``⏺ `` marker. The glyph is a
    literal in the caller's f-string (``f"{RED}⏺ Error: …{RESET}"``), not an ANSI
    code, so ``_disable_ansi()`` — which blanks the surrounding color — leaves it
    in place. Quiet mode is documented to suppress it, and the #74 fix only routed
    around it for ``BrokenPipeError``; stripping it here, in one place, completes
    that suppression so every error/diagnostic path matches the bare ``Error: …``
    that ``print_chunk`` already emits on its own quiet error branch. (gh #76)
    """
    if _QUIET:
        msg = msg.removeprefix("⏺ ")
    # safe_print: a status line can carry agent/config text (an exception message, a
    # path under a localized user folder) the console can't encode (core console.py).
    safe_print(msg, file=sys.stderr if _QUIET else sys.stdout)


def _fmt_exc(e: BaseException) -> str:
    """Render an exception for a top-level ``Error:`` line, naming the class.

    Many "my agent doesn't load yet" exceptions have an EMPTY ``str(e)`` — a bare
    ``assert x`` (``AssertionError('')``), ``raise NotImplementedError``,
    ``raise RuntimeError()`` — so a handler that prints only ``{e}`` collapsed to a
    blank, typeless ``Error:`` with nothing to act on (gh #109). Fall back to the
    class name when the message is empty, and prefix it otherwise, so the load/top-
    level path names the type just like the runtime turn-error path (which core
    renders as ``{type(exc).__name__}: {exc}``).
    """
    msg = str(e)
    return f"{type(e).__name__}: {msg}" if msg else type(e).__name__


# Keys the terminal CLI never honors, so `--show-config` / `/config` omit them and
# the diagnostic only advertises knobs that actually do something. The inherited
# HostConfig server keys — it starts no server (host/port/debug are inert) and the
# header box uses the loaded graph's name, not `title` (gh #36) — plus `stream_mode`,
# which has had no effect since the AG-UI streaming migration (gh #62), and
# `async_mode`, inert since ADR 0003 collapsed every turn onto the one async AG-UI
# path (gh #88).
_INERT_KEYS = ["host", "port", "debug", "title", "stream_mode", "async_mode"]

# Sentinel value of a bare ``--resume`` (no id): list this workspace's sessions instead
# of resuming one. Matches the click option's ``flag_value``. (gh #102)
_RESUME_LIST_SENTINEL = "__LIST__"

# Spinner frames for thinking animation
SPINNER_FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]


# Version info — read from package metadata so it never drifts from pyproject.
try:
    __version__ = _pkg_version("langstage-cli")
except PackageNotFoundError:  # pragma: no cover - editable/source checkout
    __version__ = "0.0.0+local"


# Slash command registry
class SlashCommand:
    """Represents a slash command with its handler and metadata."""

    def __init__(
        self,
        name: str,
        handler: callable,
        description: str,
        aliases: Optional[List[str]] = None,
        usage: Optional[str] = None,
    ):
        self.name = name
        self.handler = handler
        self.description = description
        self.aliases = aliases or []
        self.usage = usage or f"/{name}"

    def execute(self, args: str, context: Dict[str, Any]) -> Optional[str]:
        """Execute the command with given arguments and context."""
        return self.handler(args, context)


class CommandRegistry:
    """Registry for slash commands."""

    def __init__(self):
        self._commands: Dict[str, SlashCommand] = {}
        self._alias_map: Dict[str, str] = {}

    def register(self, command: SlashCommand):
        """Register a slash command."""
        self._commands[command.name] = command
        for alias in command.aliases:
            self._alias_map[alias] = command.name

    def get(self, name: str) -> Optional[SlashCommand]:
        """Get a command by name or alias."""
        # Check if it's an alias
        if name in self._alias_map:
            name = self._alias_map[name]
        return self._commands.get(name)

    def all_commands(self) -> List[SlashCommand]:
        """Get all registered commands."""
        return list(self._commands.values())

    def parse_input(self, user_input: str) -> Tuple[Optional[str], str]:
        """Parse user input to extract command name and arguments.

        Returns:
            Tuple of (command_name, arguments) or (None, original_input) if not a command
        """
        if not user_input.startswith("/"):
            return None, user_input

        # Split into command and args
        parts = user_input[1:].split(maxsplit=1)
        cmd_name = parts[0].lower() if parts else ""
        args = parts[1] if len(parts) > 1 else ""

        return cmd_name, args


# Global command registry
command_registry = CommandRegistry()


def rl_wrap(code: str) -> str:
    """Wrap ANSI escape code for readline to ignore in length calculations.

    On terminals, ANSI codes are invisible but counted in string length.
    This causes issues with line wrapping when using input().
    Wrapping with \\001 and \\002 tells readline to ignore these characters.
    """
    if HAS_READLINE and code:
        return f"\001{code}\002"
    return code


def make_prompt(text: str = "❯", color: str | None = None) -> str:
    """Create a prompt string with proper readline escaping for ANSI codes.

    This prevents line wrapping issues on Windows and other terminals.
    """
    prompt_color = BRIGHT_BLUE if color is None else color
    return f"{rl_wrap(BOLD)}{rl_wrap(prompt_color)}{text}{rl_wrap(RESET)} "


def register_command(
    name: str,
    description: str,
    aliases: Optional[List[str]] = None,
    usage: Optional[str] = None,
):
    """Decorator to register a slash command handler."""

    def decorator(func):
        command = SlashCommand(
            name=name,
            handler=func,
            description=description,
            aliases=aliases or [],
            usage=usage,
        )
        command_registry.register(command)
        return func

    return decorator


class Spinner:
    """A simple terminal spinner for showing activity with elapsed time."""

    def __init__(self, message: str = "Thinking"):
        self.message = message
        self.running = False
        self.thread = None
        self.frame_idx = 0
        self.start_time = None
        # Whether stop() has already emitted its line-clear. See stop(). (gh #84)
        self._stopped = False
        # Visible width of the last frame drawn, for the escape-free clear in stop().
        self._width = 0

    def _spin(self):
        """Run the spinner animation with elapsed time display."""
        while self.running:
            frame = SPINNER_FRAMES[self.frame_idx % len(SPINNER_FRAMES)]
            elapsed = time.time() - self.start_time
            elapsed_str = f"{int(elapsed)}s"
            # The message can change while this runs (a progress update), so fit it to one
            # line, which is all ``\r`` can redraw, and cover what is left of a longer one.
            message = _fit_line(self.message, len(f"{frame} ... {elapsed_str}") + 1)
            width = _cells(f"{frame} {message}... {elapsed_str}")
            pad = " " * max(0, self._width - width)
            self._width = width
            # Never let a stdout hiccup in this daemon thread crash the run.
            try:
                print(
                    f"\r{CYAN}{frame}{RESET} {DIM}{message}... {elapsed_str}{RESET}{pad}",
                    end="",
                    flush=True,
                )
            except (UnicodeEncodeError, ValueError):
                pass
            self.frame_idx += 1
            time.sleep(0.08)

    def start(self, since: Optional[float] = None):
        """Start the spinner, counting from ``since`` (now by default). On a dumb terminal it can't redraw a line, so print the
        message once as a plain line and don't animate (gh #182)."""
        self._stopped = False
        self.start_time = time.time() if since is None else since
        if _DUMB_TERM:
            try:
                print(f"{self.message}...", flush=True)
            except (UnicodeEncodeError, ValueError):
                pass
            return
        self.running = True
        self.thread = threading.Thread(target=self._spin, daemon=True)
        self.thread.start()

    def stop(self):
        """Stop the spinner and clear its line. Idempotent — a second stop() is a
        no-op (gh #84).

        The line-clear below is ``CR`` + ``CSI 2K`` ("erase entire line"), which is
        only ever correct while the cursor is still parked on the spinner's own
        animated line. ``run_single_turn_agui()`` stops the spinner twice per turn:
        once on the first chunk (correct — that clears "Thinking…") and again in its
        ``finally``, which exists so a turn that streams NO chunks still clears the
        line instead of leaving a dangling "Thinking…". But by the time the
        ``finally`` runs on a normal turn the reply has been printed with ``end=""``
        and no terminating newline, so the cursor sits on the *reply's* last line —
        and the second clear erased it. On a real terminal the user saw their prompt
        and the timing line with the agent's answer wiped out (a one-line reply
        vanished entirely; a multi-line reply lost its last line). Guarding on
        ``_stopped`` keeps the useful first clear and the no-chunk safety net while
        making the redundant second call harmless.
        """
        if self._stopped:
            return
        self._stopped = True
        self.running = False
        if self.thread:
            self.thread.join(timeout=0.2)
        if _DUMB_TERM:
            return  # start() printed a whole line; there is nothing to clear (gh #182)
        # Clear the spinner line. With color off (NO_COLOR, or stdout not a terminal:
        # _disable_ansi() has blanked RESET), overwrite it with spaces instead of CSI 2K
        # so that output carries no escape sequence at all. (gh #172)
        if RESET:
            print("\r\033[2K", end="", flush=True)
        else:
            print("\r" + " " * self._width + "\r", end="", flush=True)


def _cells(text: str) -> int:
    """How many terminal columns ``text`` takes (a CJK character or an emoji takes two)."""
    return sum(
        0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1
        for c in text
    )


def _fit_line(text: str, taken: int) -> str:
    """``text`` cut to what is left of a terminal line once ``taken`` columns are used."""
    try:
        columns = os.get_terminal_size().columns or 80
    except (OSError, ValueError):
        columns = 80
    room = max(8, columns - taken - 1)
    if _cells(text) <= room:
        return text
    while text and _cells(text) > room - 1:
        text = text[:-1]
    return text.rstrip() + "…"


def get_terminal_width() -> int:
    """Get terminal width, floored at a sane minimum and capped at 100 for readability.

    A pty forked without an initialized window size (pexpect/expect automation, some CI
    pseudo-ttys, editor terminals, process supervisors) reports ``columns == 0`` WITHOUT
    raising ``OSError`` — so the old `min(cols, 100)` returned 0, and the header box's
    borders (`"─" * (width - 2)`) collapsed to `╭╮`/`╰╯` while content rows overflowed
    (gh #71). Floor at 40 so the banner always renders."""
    try:
        cols = os.get_terminal_size().columns
    except OSError:
        cols = 80
    return min(max(cols, 40), 100)


def separator(style: str = "light") -> str:
    """Return a styled separator line.

    Args:
        style: 'light' for thin line, 'heavy' for thick line, 'dots' for dotted
    """
    width = get_terminal_width()
    if style == "heavy":
        return f"{DIM}{'━' * width}{RESET}"
    elif style == "dots":
        return f"{DIM}{'·' * width}{RESET}"
    else:
        return f"{DIM}{'─' * width}{RESET}"


def print_welcome():
    """Print a welcome message with tips."""
    tips = [
        f"Type {CYAN}/help{RESET} for commands",
        f"Use {CYAN}/c{RESET} to clear conversation",
        f"Press {CYAN}Ctrl+C{RESET} to stop a running turn",
        f"Press {CYAN}Tab{RESET} to autocomplete commands",
    ]
    tip = tips[int(time.time()) % len(tips)]  # Rotate tips
    print(f"\n{DIM}Tip: {tip}{RESET}\n")


def _resume_agent_flag(demo: bool, agent_spec: Optional[str], source: Optional[str]) -> str:
    """The agent part of the "Resume with:" hint (gh #238), with a trailing space.

    Empty when a bare ``langstage-cli -c`` resolves the same agent (env, toml, the
    default agent or the session's recorded one). An agent given on the command line
    must be named again, or ``-c`` continues the configured agent's session instead.
    """
    if demo:
        return "--demo "
    if source != "override" or not agent_spec:
        return ""
    shown = f'"{agent_spec}"' if any(c.isspace() for c in agent_spec) else agent_spec
    return f"-a {shown} "


def _paused_hint(thread_id: str, persisted: bool, agent_flag: str = "") -> None:
    """The stderr line printed when a run ends paused at an approval (gh #234)."""
    if persisted and thread_id:
        how = f"Resume with:  langstage-cli {agent_flag}-c   (or --resume {thread_id[:8]})"
    elif persisted:
        how = f"Resume with:  langstage-cli {agent_flag}-c"
    else:
        how = "This session isn't saved, so it can't be resumed"
    print(f"{YELLOW}⏸ Turn paused at an approval (exit 2). {how}{RESET}", file=sys.stderr)


def print_goodbye():
    """Print a goodbye message."""
    print(f"\n{DIM}Goodbye!{RESET}\n")


def get_agent_name(graph) -> str:
    """Extract agent name from graph object, defaulting to 'Agent'."""
    # Try common attribute names for agent/graph name
    for attr in ("name", "agent_name", "_name", "__name__"):
        if hasattr(graph, attr):
            name = getattr(graph, attr)
            if name and isinstance(name, str):
                return name
    # Check if it's a compiled graph with a name in builder
    if hasattr(graph, "builder") and hasattr(graph.builder, "name"):
        name = graph.builder.name
        if name and isinstance(name, str):
            return name
    return "Agent"


def get_agent_description(graph) -> Optional[str]:
    """Extract agent description from graph object, if available."""
    # Try common attribute names for agent description
    for attr in ("description", "agent_description", "_description", "__doc__"):
        if hasattr(graph, attr):
            desc = getattr(graph, attr)
            if desc and isinstance(desc, str) and desc.strip():
                return desc.strip()
    # Check if it's a compiled graph with a description in builder
    if hasattr(graph, "builder") and hasattr(graph.builder, "description"):
        desc = graph.builder.description
        if desc and isinstance(desc, str) and desc.strip():
            return desc.strip()
    return None


def text_to_ascii_art(text: str) -> List[str]:
    """Convert text to ASCII art using a clean block font.

    Returns a list of strings, one per line of the ASCII art.
    All characters are exactly 3 chars wide for consistent spacing.
    """
    # Clean 3-line block font - each char is exactly 3 wide
    FONT = {
        "A": ["▄▀▄", "█▀█", "▀ ▀"],
        "B": ["█▀▄", "█▀▄", "▀▀▀"],
        "C": ["▄▀▀", "█  ", "▀▀▀"],
        "D": ["█▀▄", "█ █", "▀▀▀"],
        "E": ["█▀▀", "█▀▀", "▀▀▀"],
        "F": ["█▀▀", "█▀▀", "▀  "],
        "G": ["▄▀▀", "█▀█", "▀▀▀"],
        "H": ["█ █", "█▀█", "▀ ▀"],
        "I": ["▀█▀", " █ ", "▀▀▀"],
        "J": ["▀▀█", "  █", "▀▀▀"],
        "K": ["█ █", "█▀▄", "▀ ▀"],
        "L": ["█  ", "█  ", "▀▀▀"],
        "M": ["█▄█", "█ █", "▀ ▀"],
        "N": ["█▀█", "█ █", "▀ ▀"],
        "O": ["▄▀▄", "█ █", "▀▀▀"],
        "P": ["█▀▄", "█▀▀", "▀  "],
        "Q": ["▄▀▄", "█ █", "▀▀█"],
        "R": ["█▀▄", "█▀▄", "▀ ▀"],
        "S": ["▄▀▀", "▀▀▄", "▀▀▀"],
        "T": ["▀█▀", " █ ", " ▀ "],
        "U": ["█ █", "█ █", "▀▀▀"],
        "V": ["█ █", "█ █", " ▀ "],
        "W": ["█ █", "█▀█", "▀ ▀"],
        "X": ["▀▄▀", " █ ", "▀ ▀"],
        "Y": ["█ █", " █ ", " ▀ "],
        "Z": ["▀▀█", " █ ", "█▀▀"],
        "0": ["▄▀▄", "█ █", "▀▀▀"],
        "1": ["▄█ ", " █ ", "▀▀▀"],
        "2": ["▀▀█", "▄▀▀", "▀▀▀"],
        "3": ["▀▀█", " ▀█", "▀▀▀"],
        "4": ["█ █", "▀▀█", "  ▀"],
        "5": ["█▀▀", "▀▀▄", "▀▀▀"],
        "6": ["▄▀▀", "█▀█", "▀▀▀"],
        "7": ["▀▀█", "  █", "  ▀"],
        "8": ["▄▀▄", "█▀█", "▀▀▀"],
        "9": ["▄▀█", "▀▀█", "▀▀▀"],
        " ": ["   ", "   ", "   "],
        "-": ["   ", "▀▀▀", "   "],
        "_": ["   ", "   ", "▀▀▀"],
        ".": ["   ", "   ", " ▀ "],
    }

    # Default char for unknown characters
    DEFAULT = ["   ", " █ ", "   "]

    lines = ["", "", ""]
    for char in text.upper():
        char_art = FONT.get(char, DEFAULT)
        for i in range(3):
            lines[i] += char_art[i] + " "

    # Remove only the final trailing space we added (not internal spaces from chars like T, P)
    return [line[:-1] if line.endswith(" ") else line for line in lines]


def print_header_box(agent_name: str, cwd: str, description: Optional[str] = None):
    """Print an elegant header with ASCII art agent name, optional description, and cwd."""
    term_width = get_terminal_width()

    # Box drawing characters
    TL, TR, BL, BR = "╭", "╮", "╰", "╯"  # corners
    H, V = "─", "│"  # horizontal and vertical

    # Calculate inner width (accounting for borders and padding)
    inner_width = term_width - 4  # 2 for borders, 2 for padding

    # Generate ASCII art for agent name
    ascii_lines = text_to_ascii_art(agent_name)
    ascii_width = max(len(line) for line in ascii_lines) if ascii_lines else 0

    # Use ASCII art if it fits in terminal width
    use_ascii = ascii_width <= inner_width

    # Build cwd line with label
    cwd_label = "cwd: "
    max_cwd_len = inner_width - len(cwd_label)
    cwd_display = cwd if len(cwd) <= max_cwd_len else "..." + cwd[-(max_cwd_len - 3) :]
    cwd_with_label = f"{cwd_label}{cwd_display}"
    cwd_line = cwd_with_label.center(inner_width)

    # Print the box with gradient-style coloring
    print()
    print(f"{BRIGHT_CYAN}{TL}{H * (term_width - 2)}{TR}{RESET}")

    if use_ascii:
        # Print ASCII art lines centered
        for line in ascii_lines:
            centered_line = line.center(inner_width)
            print(
                f"{BRIGHT_CYAN}{V}{RESET} {BOLD}{BRIGHT_CYAN}{centered_line}{RESET} {BRIGHT_CYAN}{V}{RESET}"
            )
    else:
        # Fall back to plain text if ASCII art doesn't fit
        title_line = agent_name.center(inner_width)
        safe_print(
            f"{BRIGHT_CYAN}{V}{RESET} {BOLD}{BRIGHT_CYAN}{title_line}{RESET} {BRIGHT_CYAN}{V}{RESET}"
        )

    # Print description line if available
    if description:
        # Truncate description if too long
        desc_display = (
            description
            if len(description) <= inner_width
            else description[: inner_width - 3] + "..."
        )
        desc_line = desc_display.center(inner_width)
        safe_print(f"{CYAN}{V}{RESET} {DIM}{ITALIC}{desc_line}{RESET} {CYAN}{V}{RESET}")

    safe_print(f"{CYAN}{V}{RESET} {DIM}{cwd_line}{RESET} {CYAN}{V}{RESET}")
    print(f"{CYAN}{BL}{H * (term_width - 2)}{BR}{RESET}")


# A fence opener/closer line: up to 3 spaces, then ``` or ~~~ (3+), then an info string.
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
# Inline spans, tried at the earliest position; on a tie the earlier pattern wins, so
# ***x*** beats **x** beats *x*. A delimiter opens only when followed by a non-space and
# closes only when preceded by one (CommonMark's flanking rule, simplified), so a `* item`
# bullet or `5 * 3` is never emphasis (gh #155). A link URL may hold one level of
# balanced parentheses, e.g. `.../Merge_sort_(algorithm)` (gh #161).
_INLINE_RULES = (
    ("link", re.compile(r"\[([^\]]+)\]\(((?:[^()\s]|\([^()\s]*\))+)\)")),
    ("strong_em", re.compile(r"(?<!\*)\*\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*\*(?!\*)")),
    ("strong", re.compile(r"(?<!\*)\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*(?!\*)")),
    ("em", re.compile(r"(?<!\*)\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?!\*)")),
)
# Placeholder for a protected token (code span / escaped char): NUL-delimited index.
_PROTECTED_RE = re.compile(r"\x00(\d+)\x00")
_ESCAPABLE = set("\\`*_{}[]()#+-.!|~<>")


def _protect_code_and_escapes(line: str, protected: List[Tuple[str, str]]) -> str:
    """Swap code spans and backslash escapes for placeholders (gh #156, #161).

    Code spans bind tighter than emphasis and links, so their content must never reach
    those rules. A code span is a backtick run closed by a run of the same length on the
    same line. An unmatched run stays literal. ``\\*`` is a literal ``*``, not a delimiter.
    """
    out: List[str] = []
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n and line[i + 1] in _ESCAPABLE:
            protected.append(("lit", line[i + 1]))
            out.append(f"\x00{len(protected) - 1}\x00")
            i += 2
            continue
        if ch == "`":
            j = i
            while j < n and line[j] == "`":
                j += 1
            run = line[i:j]
            close = line.find(run, j)
            # The closing run must be exactly as long (not part of a longer run).
            while close != -1 and close + len(run) < n and line[close + len(run)] == "`":
                k = close
                while k < n and line[k] == "`":
                    k += 1
                close = line.find(run, k)
            if close == -1:
                out.append(run)
                i = j
                continue
            body = line[j:close]
            if len(body) >= 2 and body[0] == " " and body[-1] == " " and body.strip():
                body = body[1:-1]
            protected.append(("code", body))
            out.append(f"\x00{len(protected) - 1}\x00")
            i = close + len(run)
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _render_inline(text: str, stack: Tuple[str, ...], protected: List[Tuple[str, str]]) -> str:
    """Render emphasis and links in ``text`` under the enclosing ``stack`` of styles.

    Closing a span emits RESET and then re-opens every enclosing style, so an inner
    ``*italic*`` inside ``**bold**`` doesn't end the bold early (gh #161).
    """
    styles = {"strong_em": BOLD + ITALIC, "strong": BOLD, "em": ITALIC, "link": UNDERLINE}
    reopen = "".join(stack)

    def plain(seg: str) -> str:
        def sub(m: "re.Match[str]") -> str:
            kind, value = protected[int(m.group(1))]
            if kind == "code":
                return f"{CYAN}{value}{RESET}{reopen}"
            return value

        return _PROTECTED_RE.sub(sub, seg)

    out: List[str] = []
    pos = 0
    while True:
        best = None
        for kind, rule in _INLINE_RULES:
            m = rule.search(text, pos)
            if m and (best is None or m.start() < best[1].start()):
                best = (kind, m)
        if best is None:
            break
        kind, m = best
        style = styles[kind]
        out.append(plain(text[pos : m.start()]))
        out.append(style)
        out.append(_render_inline(m.group(1), stack + (style,), protected))
        out.append(f"{RESET}{reopen}")
        if kind == "link":
            # Keep the URL visible after the underlined text, as Rich does; under
            # NO_COLOR / TERM=dumb this is plain "text (url)" (gh #228). A link whose
            # text is its URL shows it once.
            url = _PROTECTED_RE.sub(lambda p: protected[int(p.group(1))][1], m.group(2))
            text_raw = _PROTECTED_RE.sub(lambda p: protected[int(p.group(1))][1], m.group(1))
            if text_raw.strip() != url:
                out.append(f" ({url})")
        pos = m.end()
    out.append(plain(text[pos:]))
    return "".join(out)


def render_markdown(text: str) -> str:
    """Render markdown formatting for terminal display.

    Supports **bold**, *italic*, ***both***, `code`, [links](url), backslash escapes,
    and fenced code blocks. A small tokenizing pass, not layered regexes:

    1. Fenced blocks (```` ``` ```` / ``~~~``) are split out by line first. The fence
       lines are kept (dimmed) and the body is shown verbatim in the code color, with no
       inline processing (gh #157). An unclosed fence runs to the end of the text.
    2. Outside fences, each line is rendered on its own, so a style never leaks across
       lines. Code spans and escapes become placeholders before any emphasis rule runs,
       so their content is literal (gh #156).
    3. Emphasis and links are matched with flanking rules (gh #155) and rendered with a
       style stack, so nested emphasis keeps the outer style (gh #161).

    The output is lossless: every character that isn't a markdown delimiter survives,
    and a link's URL is shown after its text, ``text (url)`` (gh #228).
    """
    out: List[str] = []
    fence: Optional[str] = None  # the opening fence run while inside a block
    for line in text.split("\n"):
        kind, fence = _md_line_kind(line, fence)
        out.append(_md_render_piece(line, kind))
    return "\n".join(out)


def _md_line_kind(line: str, fence: Optional[str]) -> Tuple[str, Optional[str]]:
    """Classify one line as ``"fence"``, ``"code"`` or ``"text"``; return the new fence."""
    m = _FENCE_RE.match(line)
    if fence is None:
        if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            return "fence", m.group(1)
        return "text", None
    if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
        return "fence", None
    return "code", fence


def _md_render_piece(piece: str, kind: str) -> str:
    """Render a line, or part of one, of the given kind."""
    if kind == "fence":
        return f"{DIM}{piece}{RESET}"
    if kind == "code":
        return f"{CYAN}{piece}{RESET}" if piece else piece
    protected: List[Tuple[str, str]] = []
    return _render_inline(_protect_code_and_escapes(piece, protected), (), protected)


# Characters that can start markdown in a text line, or end a code block. Until one shows
# up, a line's tokens render as themselves and can be written straight away.
_MD_TEXT_SPECIALS = frozenset("*[`\\~")
_MD_CODE_SPECIALS = frozenset("`~")


class _MarkdownStream:
    """Render a token-streamed reply exactly as ``render_markdown`` would (gh #160).

    Rendering each chunk alone never styled a span that crossed a chunk boundary
    (``**very`` + `` important stuff**``). ``render_markdown`` styles line by line, so a
    line is the unit here: tokens are written as they arrive until the line holds a
    character that could start markdown; from there the rest of the line is held and
    rendered when the line (or the message) ends. Plain prose still streams per token.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.line = ""  # the current line so far
        self.emitted = 0  # how much of it is already written
        self.fence: Optional[str] = None

    def feed(self, text: str) -> str:
        out: List[str] = []
        for i, part in enumerate(text.split("\n")):
            if i:
                out.append(self._end_line())
                out.append("\n")
            holding = self.emitted < len(self.line)
            self.line += part
            if holding:
                continue
            specials = _MD_CODE_SPECIALS if self.fence else _MD_TEXT_SPECIALS
            n = next((j for j, ch in enumerate(part) if ch in specials), len(part))
            if n:
                out.append(_md_render_piece(part[:n], "code" if self.fence else "text"))
                self.emitted += n
        return "".join(out)

    def flush(self) -> str:
        """End the message: return whatever is held and forget the fence state."""
        out = self._end_line()
        self.fence = None
        return out

    def _end_line(self) -> str:
        kind, self.fence = _md_line_kind(self.line, self.fence)
        rest = self.line[self.emitted :]
        self.line, self.emitted = "", 0
        return _md_render_piece(rest, kind) if rest else ""


# The reply streaming in the default (non-quiet, non-verbose) render.
_md_stream = _MarkdownStream()


def _flush_markdown() -> None:
    """Write any held markdown of the streaming reply (message end or a non-text event)."""
    tail = _md_stream.flush()
    if tail:
        safe_write(tail, flush=True)


def parse_agent_spec(agent_spec: str) -> Tuple[str, str]:
    """
    Parse agent spec format: path/to/file.py:variable_name.

    Args:
        agent_spec: Agent specification string

    Returns:
        Tuple of (file_path, variable_name)

    Raises:
        ValueError: If format is invalid
    """
    if ":" not in agent_spec:
        raise ValueError(
            f"Invalid agent spec format: '{agent_spec}'. "
            f"Expected format: 'path/to/file.py:variable_name'"
        )

    parts = agent_spec.rsplit(":", 1)
    file_path = parts[0]
    variable_name = parts[1]

    if not file_path.endswith(".py"):
        raise ValueError(f"Agent spec file must be a .py file: {file_path}")

    return file_path, variable_name


def spec_inline_graph_name(spec: Optional[str]) -> Optional[str]:
    """The graph name a spec pins inline (``app.py:prod`` -> ``prod``), else ``None``.

    An inline name wins over ``-g`` / ``[agent] graph_name``. Only a trailing ``:token``
    with no path separator counts, so a Windows drive-letter colon
    (``C:\\path\\agent.py``) is not taken for a name.
    """
    if not spec or ":" not in spec:
        return None
    tail = spec.rpartition(":")[2]
    if tail and "/" not in tail and "\\" not in tail:
        return tail
    return None


def load_graph(
    spec: str,
    default_graph_name: str = "graph",
    attach_default_checkpointer: bool = True,
    *,
    base_dir: Optional[Path] = None,
    stdout_to_stderr: bool = False,
):
    """
    Load a graph from either a file path or module path.

    Delegates the actual import to the shared
    ``langstage_core.host.load_agent_spec`` loader, while preserving
    this CLI's convenience of a bare path (no ``:name``), which defaults to
    ``default_graph_name``.

    Supports formats:
        - path/to/file.py (uses default_graph_name)
        - path/to/file.py:graph_name
        - package.module (uses default_graph_name)
        - package.module:graph_name

    Args:
        spec: File path or module path, optionally with :graph_name suffix
        default_graph_name: Graph name to use if not specified in spec
        base_dir: Where a relative file path / project-local dotted module resolves
            (core's ``load_agent_spec(base_dir=)``). Default: the cwd.
        stdout_to_stderr: Send the agent module's import-time ``print``s to stderr, so
            they can't corrupt a scriptable reply on stdout (gh #136).

    Returns:
        Tuple of (graph, graph_name).

    Raises:
        TypeError: the spec resolved to a ``str`` rather than an agent (core, gh #149).
    """
    path_or_module = spec
    graph_name = default_graph_name
    inline = spec_inline_graph_name(spec)
    if inline is not None:
        path_or_module = spec.rpartition(":")[0]
        graph_name = inline

    # Core owns spec import semantics: a file spec's own dir goes on sys.path so the
    # agent can import its siblings (gh #145), a project-local dotted spec falls back to
    # base_dir (gh #141), and a str attribute raises a clean TypeError instead of being
    # re-read as a second spec (gh #149).
    graph = load_agent_spec(
        f"{path_or_module}:{graph_name}",
        base_dir=base_dir,
        stdout_to_stderr=stdout_to_stderr,
    )
    # Skip the in-memory default when a durable per-workspace saver will be attached
    # instead (session persistence, gh #102) — else build_agent's in-memory fallback
    # would win and cross-invocation memory would be lost.
    if attach_default_checkpointer:
        _ensure_checkpointer(graph)
    return graph, graph_name


def _ensure_checkpointer(graph: Any) -> None:
    """Attach an in-memory checkpointer if the graph has none.

    The interactive loop sends only the latest message each turn and relies on
    the graph's checkpointer (keyed by ``configurable.thread_id``) for multi-turn
    memory. Many bring-your-own graphs — including the README's own minimal
    example — compile without one, which left the "conversation loop" amnesiac
    and ``/history`` erroring ("No checkpointer set"). Auto-attach an in-memory
    default (same as the web stage) so memory and ``/history`` work out of the
    box; a user-supplied checkpointer is left untouched. Pass your own (durable)
    checkpointer for persistence across runs. (gh #38)
    """
    if getattr(graph, "checkpointer", None) is not None:
        return
    try:
        from langgraph.checkpoint.memory import InMemorySaver

        graph.checkpointer = InMemorySaver()
    except Exception:  # noqa: BLE001 - best effort; the loop still runs, just stateless
        pass


def _with_checkpointer(graph: Any, saver: Any) -> Any:
    """Return ``graph`` bound to ``saver`` WITHOUT mutating the caller's object.

    The per-turn durable ``AsyncSqliteSaver`` is closed when its turn ends. Assigning it
    onto the loaded graph in place left that closed saver attached to the object —
    which, for a module-level graph that stays cached in ``sys.modules`` (``--demo``,
    any ``pkg.mod:attr`` spec), made the next in-process run treat it as a
    user-supplied checkpointer and fail ``ValueError: no active connection``. Bind a
    copy instead (``Pregel.copy``, the same move core's ``build_agent`` makes for its
    in-memory default since 1.0.36, gh core#163). A graph-like without ``copy`` falls
    back to the in-place set; one that rejects the attribute (``None``, a dict — the
    wrong-type case, gh #117) is returned untouched so ``build_agent``'s clean
    ``TypeError`` still names it.
    """
    try:
        return graph.copy(update={"checkpointer": saver})
    except Exception:  # noqa: BLE001 - not a Pregel graph; fall back below
        pass
    try:
        graph.checkpointer = saver
    except Exception:  # noqa: BLE001 - defer to build_agent's clean type validation
        pass
    return graph


def _default_agent_path() -> Optional[Path]:
    """The bundled example agent a source checkout falls back to, or ``None``.

    Only a source checkout ships ``examples/agent.py``; an installed wheel has none, so
    a run with no spec there fails with "No agent specified".
    """
    path = Path(__file__).parent.parent / "examples" / "agent.py"
    return path if path.exists() else None


# A MESSAGE that is really an agent spec: ``my_agent.py:graph`` or ``pkg.module:agent``.
_SPEC_LIKE = re.compile(r"^(?:(?:[A-Za-z]:)?[^\s:]+\.py|[A-Za-z_][\w.]*):[A-Za-z_]\w*$")


def _looks_like_agent_spec(message: Optional[str]) -> bool:
    """Whether a positional MESSAGE looks like an agent spec meant for ``-a`` (gh #186)."""
    return bool(message) and bool(_SPEC_LIKE.match(message.strip()))


def _no_agent_toml_hint(cfg: Any, toml_sources: list) -> List[str]:
    """Lines explaining why a ``langstage.toml`` that was read supplied no spec (gh #148).

    A top-level ``spec``, an ``[agents]`` table or a typo'd ``[agent] spce`` is ignored
    as an unknown key, and the run failed with a bare "No agent specified" that pointed
    at the env var. Name the file and the ignored keys instead. Empty when no config
    file was involved.
    """
    try:
        issues = [
            i
            for i in cfg.config_issues()
            if i.get("kind") in ("unknown_toml_key", "malformed_toml")
        ]
    except Exception:  # noqa: BLE001 - a hint must never mask the real error
        issues = []
    if not toml_sources and not issues:
        return []
    lines = []
    if toml_sources:
        read = ", ".join(str(p) for p in toml_sources)
        lines.append(f"Read {read}, but it has no [agent] spec.")
    unknown = [i["key"] for i in issues if i.get("kind") == "unknown_toml_key"]
    if unknown:
        lines.append(
            f"  unknown TOML keys (ignored - a typo or wrong table?): {', '.join(unknown)}"
        )
    lines.extend(f"  {i['message']}" for i in issues if i.get("kind") == "malformed_toml")
    lines.append('  The spec goes in the [agent] table:  [agent]  spec = "path/to/agent.py:graph"')
    return lines


def _note_agent_checkpointer(checkpointer: Any) -> None:
    """Say so when the agent's own checkpointer makes persistence a no-op (gh #128).

    A user-supplied checkpointer wins, so the CLI never opens its session store. With an
    in-memory one (``compile(checkpointer=MemorySaver())``, as in many examples) nothing
    survives the process, which ``--continue`` / ``--resume`` would otherwise hide. A
    durable checkpointer of the agent's own is fine and gets no note.
    """
    try:
        from langgraph.checkpoint.memory import InMemorySaver
    except ImportError:  # pragma: no cover - langgraph always ships it
        return
    if isinstance(checkpointer, InMemorySaver):
        print(
            "note: the agent has its own in-memory checkpointer "
            f"({type(checkpointer).__name__}), so the CLI's session store is not used and "
            "nothing is kept across runs. Compile the graph without checkpointer= to let "
            "the CLI persist sessions.",
            file=sys.stderr,
        )


def _note_dropped_graph_name(cfg: Any, spec: Optional[str]) -> None:
    """Note an explicit ``-g`` / ``graph_name`` that the spec's inline ``:name`` overrides.

    The inline name wins (documented), but the configured one used to be dropped with
    no signal (gh #129).
    """
    inline = spec_inline_graph_name(spec)
    source = cfg.sources.get("graph_name", "default")
    if inline is None or source == "default" or inline == cfg.graph_name:
        return
    print(
        f"note: graph_name '{cfg.graph_name}' ignored ([{source}]): the spec names its "
        f"graph inline (:{inline}), so graph '{inline}' runs.",
        file=sys.stderr,
    )


def _reconcile_graph_name(report: str, cfg: Any) -> str:
    """Rewrite a ``describe()`` report's ``graph_name`` line to the graph that runs.

    ``describe()`` shows the configured ``graph_name``, but a spec with an inline
    ``:name`` overrides it, so ``--show-config`` named a graph that does not run
    (gh #129). Show the spec's name, and the configured one as ignored.
    """
    inline = spec_inline_graph_name(getattr(cfg, "agent_spec", None))
    if inline is None or inline == cfg.graph_name:
        return report
    source = cfg.sources.get("graph_name", "default")
    tail = (
        f"   (graph_name '{cfg.graph_name}' [{source}] ignored: the spec names its graph)"
        if source != "default"
        else "   (from the spec's inline :name)"
    )
    line = f"  {'graph_name':<16} = {inline:<26} [spec :{inline}]{tail}"
    return re.sub(r"(?m)^  graph_name\s+=.*$", lambda _m: line, report, count=1)


def _with_shown_bare_spec(cfg: Any) -> Any:
    """``cfg`` with a bare ``file.py`` spec shown the way the run resolves it (gh #213).

    Core rebases a ``file.py:attr`` spec from a toml onto the toml's directory and
    expands ``~``, but its spec parser needs the ``:attr``, so the CLI's colon-less
    ``file.py`` form came through untouched. The run makes up for it (the toml dir is
    the load's base), but ``--show-config`` and ``/config`` printed the raw value: a
    path that doesn't exist from a subdirectory. This applies core's rule to the bare
    form, on a copy, so the diagnostic names the file that actually loads.
    """
    spec = getattr(cfg, "agent_spec", None)
    split = _split_py_file_spec(spec.strip()) if isinstance(spec, str) else None
    if split is None or split[1]:
        return cfg  # not a bare .py path: core already shows it resolved
    raw = split[0]
    file_path = Path(raw).expanduser()
    toml_dir = cfg.toml_dir_for("agent_spec") if hasattr(cfg, "toml_dir_for") else None
    if toml_dir is not None and not file_path.anchor:
        file_path = Path(toml_dir) / file_path
    elif file_path == Path(raw):
        return cfg  # nothing to resolve: keep the user's exact spelling
    shown = copy.copy(cfg)
    if hasattr(cfg, "_sources"):
        shown._sources = dict(cfg._sources)
    shown.agent_spec = str(file_path)
    return shown


def _describe(cfg: Any, **kwargs: Any) -> str:
    """``cfg.describe(**kwargs)`` showing the graph that actually runs (gh #129)
    and the agent file it loads (gh #213)."""
    shown = _with_shown_bare_spec(cfg)
    return _reconcile_graph_name(shown.describe(**kwargs), shown)


def _split_py_file_spec(spec: str) -> Optional[Tuple[str, str]]:
    """Split a ``path.py[:attr]`` agent spec into ``(file_path, suffix)`` when the
    path part is a ``.py`` FILE path; return ``None`` for module specs / non-specs.

    ``suffix`` is the reattachable ``":attr"`` (or ``""`` for a bare path). The
    ``path:attr`` split is the same one ``load_graph`` uses and stays Windows
    drive-letter safe: a trailing ``':token'`` is a graph-name suffix only when it
    has no path separator, so ``C:\\x.py:graph`` keeps its drive colon and splits at
    the final ``:graph``. Used by ``_absolutize_file_spec`` (cwd base, gh #30); a
    toml-sourced spec needs no rebasing here — core resolves it against the toml's
    own directory (langstage-core 1.0.36, gh #116).
    """
    if not spec:
        return None
    path_part, suffix = spec, ""
    if ":" in spec:
        head, _, tail = spec.rpartition(":")
        if tail and "/" not in tail and "\\" not in tail:
            path_part, suffix = head, f":{tail}"
    # Only a .py file path is a resolvable file; a module path (pkg.mod) is not.
    if not path_part.endswith(".py"):
        return None
    return path_part, suffix


def _absolutize_file_spec(spec: str) -> str:
    """Resolve a relative *file-path* agent spec to an absolute path against the
    current cwd.

    The CLI chdirs into ``LANGSTAGE_WORKSPACE_ROOT`` before loading the agent, so
    a relative ``-a my_agent.py:graph`` would otherwise be looked up under the
    workspace root instead of where the user actually invoked the command (and
    put the file). Resolving the file part up front keeps the spec anchored to
    the invocation cwd. Module specs (``pkg.mod:attr``) and already-absolute
    paths pass through unchanged. (gh #30)
    """
    parsed = _split_py_file_spec(spec)
    if parsed is None:
        return spec
    path_part, suffix = parsed
    return f"{Path(path_part).expanduser().resolve()}{suffix}"


def _session_agent_id(spec: str, base_dir: Path, graph_name: str) -> str:
    """The agent a session is recorded under in the session index (gh #215).

    A file spec becomes its absolute path (resolved against ``base_dir``, the same base
    the spec was loaded from), so one agent reads alike from any subdirectory; a module
    spec stays as typed. The graph attribute is always named, so ``agent.py`` and
    ``agent.py:graph`` are the same agent.
    """
    parsed = _split_py_file_spec(spec)
    if parsed is not None:
        path = Path(parsed[0]).expanduser()
        if not path.is_absolute():
            path = Path(base_dir) / path
        return f"{path.resolve()}:{graph_name}"
    module = spec.rsplit(":", 1)[0] if ":" in spec else spec
    return f"{module}:{graph_name}"


def _shown_agent(agent: Optional[str], workspace: Path) -> str:
    """A recorded agent as the session list and notes print it: a file inside the
    workspace relative to it, one under the home directory with ``~``."""
    if not agent:
        return "-"
    parsed = _split_py_file_spec(agent)
    if parsed is None:
        return agent
    path, suffix = Path(parsed[0]), parsed[1]
    for root, prefix in ((Path(workspace), ""), (Path.home(), "~/")):
        try:
            return f"{prefix}{path.relative_to(root).as_posix()}{suffix}"
        except ValueError:
            continue
    return agent


# Per-value cap on the tool-call card (default output; ``-v`` shows values in full).
_TOOL_ARG_VALUE_MAX = 50


def get_tool_arg_preview(args: Dict[str, Any], verbose: bool = False) -> str:
    """The arguments a tool was called with, for the tool-call card.

    A lone argument shows as its bare value (``read_file └─ docs/a.md``). Several show
    as ``name=value`` pairs, every one of them: showing only the first misstated the
    call, ``add(a=17, b=25)`` read as "add 17" (gh #184). Each value is capped at 50
    characters unless ``verbose``. Values are escaped before they are truncated, so a
    tool arg can't move the cursor or retitle the terminal, and a cut can't leave half
    an escape sequence live (gh #180).
    """
    if not args:
        return ""
    limit = None if verbose else _TOOL_ARG_VALUE_MAX
    if not isinstance(args, dict):
        return _approval_text(args, limit)
    if len(args) == 1:
        (value,) = args.values()
        return _approval_text(str(value), limit)
    return ", ".join(
        f"{_approval_text(str(k), None)}={_approval_text(v, limit)}" for k, v in args.items()
    )


# Per-value cap for the HITL approval preview. Values are truncated, never dropped: the
# user must see EVERY field they approve (gh #146, #159), just not a 5 KB file body inline.
# 1,000 characters shows nearly any shell command whole; a value cut here says how much
# is hidden, and the menu offers "Show full arguments" (gh #245; it was 80, which hid
# the end of a command such as `… && rm -rf …`).
_APPROVAL_VALUE_MAX = 1000
# Above this total width the fields go one per line instead of a single comma-joined row.
_APPROVAL_LINE_MAX = 100
# Human-readable fields a generic interrupt dict may use as its headline (gh #82).
_INTERRUPT_LABEL_KEYS = ("description", "question", "message", "prompt")


def _escape_controls(text: str, keep: str = "") -> str:
    """Show every non-printable character escaped (``ESC`` -> ``\\x1b``), except ``keep``.

    Agent-supplied text that the CLI frames itself (an approval preview, a reasoning
    block) must not move the cursor, recolor the terminal or start a line of its own.
    """
    return "".join(ch if ch.isprintable() or ch in keep else repr(ch)[1:-1] for ch in text)


def _approval_text(value: Any, limit: Optional[int] = _APPROVAL_VALUE_MAX) -> str:
    """One field of the approval preview as a single, escaped, length-capped line.

    Non-printable characters (newlines, ANSI escapes) are shown escaped, so a tool arg
    can't break out of its line and forge prompt text above the Approve/Reject menu.
    """
    if isinstance(value, str):
        text = value
    elif isinstance(value, (dict, list, tuple)):
        try:
            text = json.dumps(value, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(value)
    else:
        text = str(value)
    text = _escape_controls(text)
    if limit is not None and len(text) > limit:
        return text[:limit] + "..."
    return text


def _approval_value(value: Any, limit: Optional[int] = _APPROVAL_VALUE_MAX) -> str:
    """One approval field's value, escaped; a cut one ends by saying how much is hidden."""
    text = _approval_text(value, None)
    if limit is not None and len(text) > limit:
        return f"{text[:limit]}… ({len(text) - limit} more characters)"
    return text


def _approval_pairs(action: Dict[str, Any], skip: Tuple[str, ...]) -> List[Tuple[Any, Any]]:
    """The ``(name, value)`` pairs :func:`_approval_fields` shows for an interrupt dict."""
    pairs: List[Tuple[Any, Any]] = []
    for key, val in action.items():
        if key in skip:
            continue
        if key == "args" and isinstance(val, dict):
            pairs.extend(val.items())
        elif key == "args" and val in (None, "", [], ()):
            continue
        else:
            pairs.append((key, val))
    return pairs


def _approval_fields(
    action: Dict[str, Any], skip: Tuple[str, ...], limit: Optional[int] = _APPROVAL_VALUE_MAX
) -> str:
    """Every field of an interrupt dict (minus the ``skip`` headline keys) as ``k=v``.

    An ``args`` dict is flattened into its own ``k=v`` pairs (the ActionRequest payload,
    gh #146); every other top-level key is shown too (gh #159). Pairs are kept as a list,
    not a dict, so an arg and a sibling sharing a name can't shadow each other.
    """
    pairs = _approval_pairs(action, skip)
    parts = [f"{_approval_text(k, None)}={_approval_value(v, limit)}" for k, v in pairs]
    joined = ", ".join(parts)
    return joined if len(joined) <= _APPROVAL_LINE_MAX else "\n".join(parts)


def _tool_key(action: Any) -> str | None:
    """The key naming the tool in a tool-review ``ActionRequest``, or None.

    deepagents and our own demos key it ``action`` (the #69 convention) or the legacy
    ``tool``. LangChain 1.x's ``HumanInTheLoopMiddleware``, which deepagents'
    ``interrupt_on`` uses, keys it ``name``, next to an ``args`` dict. ``name`` counts
    only with ``args``, so a generic ``interrupt({"name": "Ada"})`` stays generic.
    """
    if not isinstance(action, dict):
        return None
    for key in ("action", "tool"):
        if action.get(key):
            return key
    if action.get("name") and isinstance(action.get("args"), dict):
        return "name"
    return None


def _approval_description(action: Any) -> str:
    """A tool-review request's ``description``, as text for the approver (gh #221).

    ``HumanInTheLoopMiddleware`` (and deepagents' ``interrupt_on``) puts the request's
    own human-readable text under ``description``: a warning the developer configured,
    or the default ``"<prefix>\\n\\nTool: <name>\\nArgs: <args>"``. It is shown in full,
    with its line breaks, rather than as one more capped ``k=v`` field. Every other
    control character is still escaped. The default's ``Tool:``/``Args:`` tail only
    repeats the label and the argument list shown under it, so it is dropped, and so is
    the default prefix (``"Tool execution requires approval"``) left on its own, which
    says nothing the ``Action Required`` banner doesn't.

    Returns ``""`` when there is nothing to show (not a tool review, no description,
    or only the default text). The caller indents every line under the label.
    """
    key = _tool_key(action)
    if not key:
        return ""
    text = action.get("description")
    if not isinstance(text, str):
        return ""
    name = action.get(key)
    if isinstance(name, str):
        # The middleware's default layout: the prefix, a blank line, then Tool/Args.
        m = re.match(rf"(.*?)\n\nTool: {re.escape(name)}\nArgs: ", text, re.S)
        if m:
            text = m.group(1)
            if text.strip() == _HITL_DEFAULT_PREFIX:
                return ""
    text = _escape_controls(text.strip("\n").rstrip(), keep="\n\t")
    return text if text.strip() else ""


# LangChain HumanInTheLoopMiddleware's default ``description_prefix``.
_HITL_DEFAULT_PREFIX = "Tool execution requires approval"


def _print_approval_description(text: str) -> None:
    """Print a tool request's description under its label, every line indented, so a
    line of it can't sit at column 0 where a menu option or prompt would."""
    for line in text.split("\n") if text else []:
        safe_print(f"     {line}")


def format_interrupt_request(
    action: Any, limit: Optional[int] = _APPROVAL_VALUE_MAX
) -> Tuple[str, str]:
    """Render one HITL interrupt ``action_request`` to a ``(label, preview)`` pair.

    A generic LangGraph ``interrupt(...)`` may carry ANY value, not just a
    deepagents ``ActionRequest``. The renderer must never ask the user to approve
    an action whose description it silently threw away (gh #82), so the preview
    lists EVERY field being approved as ``name=value`` (each value capped, never
    dropped; one per line when long):

    - a deepagents/langchain ``ActionRequest`` (tool name under ``action`` — the
      convention #69 fixed — the legacy ``tool`` key, or ``name`` next to ``args``,
      LangChain's ``HumanInTheLoopMiddleware`` shape) -> tool name + all of its
      ``args`` (not just the first value, gh #146) + any sibling fields (an
      ``action`` label on a generic dict must not hide the rest of it, gh #159);
    - any other dict -> its first human-readable field
      (``description``/``question``/``message``/``prompt``) + the remaining fields,
      else a compact JSON repr of the whole payload (or, if that would be cut off,
      every field in the preview) — instead of the old, content-dropping ``unknown``;
    - a bare string / scalar -> the value itself (a ``.get`` on it used to raise).

    Every agent-supplied string — the label (tool name, question text, bare string)
    as well as each field name and value — is escaped the same way, so none of them
    can inject a newline / ANSI escape that forges prompt lines.

    The preview may span several lines (``\n``-joined); the caller indents them.
    """
    if isinstance(action, dict):
        key = _tool_key(action)
        if key:
            # A string description is shown as text by _approval_description (gh #221),
            # not as a capped, escaped description=... field.
            skip = (key, "description") if isinstance(action.get("description"), str) else (key,)
            return _approval_text(action[key], None), _approval_fields(
                action, skip=skip, limit=limit
            )
        for key in _INTERRUPT_LABEL_KEYS:
            val = action.get(key)
            if isinstance(val, str) and val.strip():
                return _approval_text(val, None), _approval_fields(action, skip=(key,), limit=limit)
        # No recognized field — surface the payload compactly, never "unknown". If the
        # one-line repr would be cut off (hiding later keys), list every field instead
        # (an uncut dict repr always ends in "}", so a "..." tail means it was capped).
        compact = _compact_repr(action)
        if not compact.endswith("..."):
            return _approval_text(compact, None), ""
        return "Approval requested", _approval_fields(action, skip=(), limit=limit)
    return _approval_text(action, None), ""


def _interrupt_actions(interrupt: Optional[Dict[str, Any]]) -> List[Any]:
    """The requests an interrupt frame shows: its action requests, else its raw value."""
    if not isinstance(interrupt, dict):
        return []
    actions = interrupt.get("action_requests") or []
    if actions:
        return list(actions)
    raw = interrupt.get("value")
    if raw is None:
        raw = interrupt.get("interrupt")
    return [] if raw in (None, "", {}, []) else [raw]


def _approval_was_cut(interrupt: Optional[Dict[str, Any]]) -> bool:
    """Whether the approval card cut any value short (gh #245)."""
    return any(
        format_interrupt_request(a) != format_interrupt_request(a, limit=None)
        for a in _interrupt_actions(interrupt)
    )


def _print_full_arguments(interrupt: Optional[Dict[str, Any]]) -> None:
    """Every request of the interrupt with its values uncut, still escaped (gh #245)."""
    print(f"\n{YELLOW}Full arguments{RESET}")
    for i, action in enumerate(_interrupt_actions(interrupt)):
        label, preview = format_interrupt_request(action, limit=None)
        safe_print(f"  {DIM}{i + 1}. {label}{RESET}")
        _print_approval_preview(preview)


# The approval menu entry that prints the values the card cut short (gh #245).
_SHOW_FULL = "Show full arguments"


def _print_approval_preview(preview: str) -> None:
    """Print an approval preview under its label; a multi-line preview (one field per
    line, gh #146) keeps every line aligned under the ``└─``."""
    for n, line in enumerate(preview.split("\n") if preview else []):
        safe_print(f"     {DIM}{'└─' if n == 0 else '  '} {line}{RESET}")


def _compact_repr(value: Any) -> str:
    """A one-line, length-capped repr for an unrecognized interrupt payload."""
    try:
        text = json.dumps(value, default=str, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
    return text if len(text) <= 120 else text[:120] + "..."


def _is_generic_interrupt(action_requests: List[Any]) -> bool:
    """Whether an interrupt is a generic/scalar ``interrupt(value)`` rather than a
    deepagents tool-REVIEW interrupt — the same distinction #82/#95 draw when
    RENDERING, applied to the RESUME (gh #99).

    A deepagents/langchain ``ActionRequest`` is a dict keyed ``action`` (the #69
    convention) or the legacy ``tool``, so it gets the approval menu. Core's
    ``decisions_resume`` then answers in the shape the graph reads: the decision list,
    or True / False for a plain dict (langstage #276). Anything else — a bare
    string / scalar (the canonical ``value = interrupt("What is your name?")``
    form, which core surfaces as a single string action request), or a plain dict
    without that key — is generic: its contract is "``interrupt`` returns exactly
    what I was resumed with", so it must resume with the RAW value the user gives,
    never a ``{"decisions": [...]}`` approval envelope it never asked for.
    """
    if not action_requests:
        return True
    # A LangChain HumanInTheLoopMiddleware request ({"name", "args"}) is a tool review
    # too; reading only action/tool offered "Provide a response" instead of the
    # approval menu for every agent using LangChain's standard HITL middleware.
    return not all(_tool_key(a) for a in action_requests)


# Indent of a reasoning block's lines, so they sit under its label (gh #178).
_REASONING_INDENT = "  "


def _reasoning_text(delta: str) -> str:
    """One reasoning delta, escaped and indented for the terminal (gh #178).

    Reasoning gets the approval preview's escaping: a carriage return, ANSI escape or
    other control character is shown escaped, so it can't move the cursor, end the dim
    style or overwrite a line. Line breaks (and tabs) are kept, since a chain of thought
    runs over many lines, but every new line is indented under the block, so no line
    of reasoning starts at column 0 the way a prompt or a ``⏺`` reply does.
    """
    text = _escape_controls(delta.replace("\r\n", "\n"), keep="\n\t")
    return text.replace("\n", "\n" + _REASONING_INDENT)


def _print_reasoning(chunk: Dict[str, Any], verbose: bool) -> None:
    """Render a ``reasoning`` frame: a reasoning model's chain of thought (gh #178).

    It is not the answer, so it is shown dim, under its own label, ahead of the answer
    it leads to: ``✻ Thinking`` with the text indented below it, or under ``-v`` a
    ``[node:reasoning]`` prefix in the style of the ``[node]`` reply label. Consecutive
    deltas join into one block. Text, a tool call or a node change ends the block, so a
    later stretch of reasoning gets a label of its own.
    """
    text = chunk.get("reasoning") or ""
    if not text:
        return
    node = chunk.get("node") or "unknown"
    if not print_chunk._streaming_reasoning or print_chunk._reasoning_node != node:
        _flush_markdown()
        if print_chunk._streaming_text or print_chunk._streaming_reasoning:
            print()  # end the open line; the block starts on its own
        print_chunk._streaming_text = False  # the answer after it gets a fresh marker
        if verbose:
            safe_write(f"{DIM}[{node}:reasoning]{RESET} ")
        else:
            safe_write(f"{DIM}✻ Thinking{RESET}\n{_REASONING_INDENT}")
        print_chunk._streaming_reasoning = True
        print_chunk._reasoning_node = node
    safe_write(f"{DIM}{_reasoning_text(text)}{RESET}", flush=True)


# How long a line of streaming text must have been still before a progress update may
# break it: tokens arriving are a sign of life already.
_TEXT_QUIET_SECONDS = 1.0


def _show_progress(
    chunk: Dict[str, Any], spinner: "Spinner", verbose: bool, since: float, last_text: float
) -> "Spinner":
    """Show what the agent says it is doing (langstage-core#282); returns the live spinner.

    The update takes the place of "Thinking" on the spinner's line, so a tool that
    reports often doesn't fill the screen. Under ``-v`` each update also gets a dim line
    of its own. A terminal that can't redraw a line shows them only under ``-v``.
    """
    text = _escape_controls(str(chunk.get("text") or "")).strip()
    if not text:
        return spinner
    if not verbose:
        if _DUMB_TERM:
            return spinner
        if not spinner._stopped:
            spinner.message = text
            return spinner
    mid_line = print_chunk._streaming_text or print_chunk._streaming_reasoning
    if mid_line and not verbose and time.time() - last_text < _TEXT_QUIET_SECONDS:
        return spinner
    spinner.stop()
    if mid_line:
        _flush_markdown()
        print()
        print_chunk._streaming_text = False  # text after it starts with a fresh marker
        print_chunk._streaming_reasoning = False
    if verbose:
        node = _escape_controls(str(chunk.get("node") or "unknown"))
        safe_print(f"{DIM}[{node}:progress] {text}{RESET}")
        if _DUMB_TERM:
            return spinner
    spinner = Spinner("Thinking" if verbose else text)
    spinner.start(since)
    return spinner


def format_result_preview(result: str) -> str:
    """Format a result preview with line count indicator.

    The first line is escaped before it is cut, so a tool result (a fetched page, a
    file) can't clear the screen or forge a line the CLI printed (gh #180).
    """
    if not result:
        return "(empty)"
    lines = result.replace("\r\n", "\n").split("\n")
    lines[0] = _escape_controls(lines[0])
    preview = lines[0][:60]
    if len(lines) > 1:
        preview += f" ... +{len(lines) - 1} lines"
    elif len(lines[0]) > 60:
        preview += "..."
    return preview


def format_duration(seconds: float) -> str:
    """Format duration in human-readable format."""
    if seconds < 1:
        return f"{seconds * 1000:.0f}ms"
    elif seconds < 60:
        return f"{seconds:.1f}s"
    else:
        minutes = int(seconds // 60)
        secs = seconds % 60
        return f"{minutes}m {secs:.1f}s"


def print_timing(duration: float, verbose: bool = False):
    """Print response timing information."""
    formatted = format_duration(duration)
    if verbose:
        print(f"\n{DIM}Response time: {formatted}{RESET}")
    else:
        print(f"\n{DIM}{formatted}{RESET}")


def print_chunk(chunk: Dict[str, Any], verbose: bool = False):
    """
    Pretty print a chunk from the stream using Claude Code styling.

    Args:
        chunk: The chunk dictionary
        verbose: Whether to show verbose output
    """
    status = chunk.get("status")

    if status == "streaming":
        # Handle text chunks - cyan bullet with text
        if "chunk" in chunk:
            text = chunk["chunk"]
            node = chunk.get("node", "unknown")
            # A new message starts a new paragraph even within one node: a node that
            # returns two AIMessages, or core's finished-message frames (1.0.36), carry
            # a different message_id per message. Tokens of one message share an id, so
            # they still join unbroken. Frames without an id fall back to the node rule.
            # (gh #119)
            message_id = chunk.get("message_id")
            new_block = print_chunk._streaming_text and (
                print_chunk._streaming_node != node
                or (message_id is not None and print_chunk._streaming_message_id != message_id)
            )
            print_chunk._streaming_message_id = message_id
            if _QUIET:
                # Scriptable path (gh #53): emit the raw reply text only — no cyan
                # bullet, no [node] label, and no markdown re-rendering, so a pipe
                # gets exactly what the model produced. But when the streaming node
                # changes mid-turn, insert a bare newline (no marker/color) so two
                # nodes' messages don't run together (…up.The capital…). The gh #43
                # node-change break landed in the verbose/non-verbose branches but not
                # here, so the scriptable path — the one output mode meant to be
                # machine-parseable — was the only one that dropped the boundary
                # (gh #74). Tokens of a single message share one node, so they still
                # join unbroken.
                if new_block:
                    print()  # new message mid-turn — break so the messages don't concatenate
                safe_write(text, flush=True)
                print_chunk._streaming_node = node
                print_chunk._streaming_text = True
                return
            if print_chunk._streaming_reasoning:
                print()  # end the reasoning block's line; the answer starts its own (gh #178)
                print_chunk._streaming_reasoning = False
            if verbose:
                # Print the [node] label ONCE per streamed run — when a text run
                # starts, or the node changes mid-stream — then append subsequent
                # tokens with no label. A token-streaming model emits one chunk per
                # token, so prefixing [node] on every chunk jammed it before every
                # token. The #34 fix covered only the non-verbose branch. (gh #40)
                if not print_chunk._streaming_text or new_block:
                    if print_chunk._streaming_text:
                        print()  # new message mid-run — break before the new label
                    print(f"{DIM}[{node}]{RESET} ", end="")
                    print_chunk._streaming_node = node
                    print_chunk._streaming_text = True
                safe_write(text)
            else:
                # Print the cyan bullet ONCE at the start of a streamed AI turn AND
                # again when the node changes mid-turn, then append subsequent tokens
                # with no marker. A token-streaming model emits one chunk per token, so
                # a per-chunk marker jammed a `⏺` before every token (gh #34); but a
                # per-turn-only marker ran two nodes' messages together on one line with
                # no separator (gh #43). Break + re-mark on a node change.
                # Markdown is rendered across chunks, not per chunk, so a span that
                # spans several tokens is still styled (gh #160).
                if not print_chunk._streaming_text or new_block:
                    if print_chunk._streaming_text:
                        _flush_markdown()
                        print()  # new message mid-turn — break before the new marker
                    _md_stream.reset()
                    safe_write(f"{CYAN}⏺{RESET} {_md_stream.feed(text)}")
                    print_chunk._streaming_node = node
                    print_chunk._streaming_text = True
                else:
                    safe_write(_md_stream.feed(text))

        # Reasoning-model chain of thought, dim and labelled ahead of the answer (gh #178)
        elif "reasoning" in chunk:
            if _QUIET:
                return  # not the reply: scriptable output omits it, like tool chatter
            _print_reasoning(chunk, verbose)

        # Handle tool calls - green tool name
        elif "tool_calls" in chunk:
            if _QUIET:
                return  # tool chatter is decoration; scriptable output omits it
            _flush_markdown()
            print_chunk._streaming_text = False  # a non-text event ends the text run
            print_chunk._streaming_reasoning = False  # the "\n● name" below ends its line
            for tool_call in chunk["tool_calls"]:
                tool_name = _escape_controls(str(tool_call["name"]))  # gh #180
                args = tool_call.get("args", {})
                arg_preview = get_tool_arg_preview(args, verbose)

                safe_print(f"\n{GREEN}● {tool_name}{RESET}")
                if arg_preview:
                    safe_print(f"  {DIM}└─ {arg_preview}{RESET}")

        # Handle tool results - indented with result preview
        elif "tool_result" in chunk:
            if _QUIET:
                return  # tool chatter is decoration; scriptable output omits it
            _flush_markdown()
            if print_chunk._streaming_text or print_chunk._streaming_reasoning:
                print()  # never glue a result onto the end of a text line (gh #119)
            print_chunk._streaming_text = False
            print_chunk._streaming_reasoning = False
            result = chunk.get("tool_result", "")
            preview = format_result_preview(str(result))
            safe_print(f"  {DIM}   ↳ {preview}{RESET}")

    elif status == "interrupt":
        _flush_markdown()
        if not _QUIET:
            # A quiet reply stays open: text after an auto-approval is a new message and
            # starts its own line, and a turn that stops here ends the line first.
            print_chunk._streaming_text = False
        print_chunk._streaming_reasoning = False
        if _QUIET:
            # The `⚠ Action Required` banner is human-facing decoration — like the
            # tool-call / tool-result chatter above, the scriptable path omits it so
            # the machine-readable reply on stdout carries ONLY the agent's text and
            # is never corrupted by the banner (a leading blank line, the literal `⚠`
            # glyph, and the pending-action list). Under --no-interactive the
            # `Auto-approving …` diagnostic still goes to stderr, so a log/human still
            # sees what was approved. (gh #77)
            return
        interrupt_data = chunk.get("interrupt", {})
        action_requests = interrupt_data.get("action_requests", [])

        print(f"\n{YELLOW}⚠ Action Required{RESET}")
        if action_requests:
            for i, action in enumerate(action_requests):
                # #69 taught the deepagents/langchain `ActionRequest` shape (tool name
                # under `action`). But a generic `interrupt(...)` carries arbitrary
                # values — a plain dict rendered `1. unknown` (dropping e.g. `question`)
                # and a bare string raised `'str' has no attribute 'get'`. Render ANY
                # payload actionably (gh #82); the structured tool path is unchanged.
                label, args_preview = format_interrupt_request(action)
                safe_print(f"  {DIM}{i + 1}. {label}{RESET}")
                _print_approval_description(_approval_description(action))
                _print_approval_preview(args_preview)
        else:
            # No structured action_requests. A bare-string/scalar interrupt loses its
            # payload upstream (core's AG-UI adapter JSON-decodes it to `{}`), but if a
            # raw value survives on the frame, surface it; otherwise say so, so the user
            # never approves against a blank, contentless banner. (gh #82)
            raw = interrupt_data.get("value")
            if raw is None:
                raw = interrupt_data.get("interrupt")
            if raw in (None, "", {}, []):
                print(f"  {DIM}(no action details provided){RESET}")
            else:
                label, args_preview = format_interrupt_request(raw)
                safe_print(f"  {DIM}{label}{RESET}")
                _print_approval_description(_approval_description(raw))
                _print_approval_preview(args_preview)

    elif status == "complete":
        _flush_markdown()
        if not (_QUIET and chunk.get("outcome") == "interrupted"):  # paused: see above
            print_chunk._streaming_text = False  # turn over; next turn starts a fresh marker
        print_chunk._streaming_reasoning = False

    elif status == "error":
        _flush_markdown()
        print_chunk._streaming_text = False
        print_chunk._streaming_reasoning = False
        # An error can quote tool output; show its control bytes escaped (gh #180).
        error_msg = _escape_controls(str(chunk.get("error", "Unknown error")), keep="\n\t")
        # Keep stdout clean for the pipe; errors go to stderr. (gh #53)
        out = sys.stderr if _QUIET else sys.stdout
        if _QUIET:
            safe_print(f"Error: {error_msg}", file=out)
        else:
            safe_print(f"\n{RED}✗ Error: {error_msg}{RESET}", file=out)
        # A turn-time error gets the same -v escalation as a load error (gh #153): under
        # -v the turn ran with LANGSTAGE_DEBUG, so core put the traceback on the frame;
        # otherwise point at -v.
        tb = chunk.get("traceback")
        if verbose and tb:
            tb = _escape_controls(str(tb).rstrip(), keep="\n\t")
            safe_print(f"{DIM}{tb}{RESET}", file=out)
        elif not verbose:
            safe_print(f"{DIM}Re-run with -v for the full traceback.{RESET}", file=out)


def _end_reply_line() -> None:
    """End a quiet reply's line before a turn stops paused, so stdout ends with a newline
    and the notice on stderr doesn't land on the reply's line."""
    if _QUIET and print_chunk._streaming_text:
        print(flush=True)
        print_chunk._streaming_text = False


# Whether the current AI turn has already emitted its leading cyan bullet. Tracked
# across per-chunk print_chunk() calls so a token-streamed reply gets one marker,
# not one per token (gh #34). Reset on any non-text event and at each turn start.
print_chunk._streaming_text = False
# The node whose tokens are currently streaming, so verbose mode prints the
# [node] label once per run instead of before every token (gh #40).
print_chunk._streaming_node = None
# The message_id of the text run in progress: a change is a message boundary (gh #119).
print_chunk._streaming_message_id = None
# Whether a reasoning block is open (its label printed, its line not yet ended), and the
# node it belongs to: a change of node starts a new block (gh #178).
print_chunk._streaming_reasoning = False
print_chunk._reasoning_node = None


# How long a bare Esc waits for the rest of an escape sequence. Terminals send an arrow
# key's bytes together, so 50 ms is plenty locally and still fine over ssh; anything
# slower is treated as a lone Esc (gh #211).
_ESC_SEQUENCE_TIMEOUT = 0.05


def _read_escape_sequence(read_byte, pending) -> str:
    """Map the bytes after an ``ESC`` to a key name.

    ``pending()`` says whether another byte arrives within the escape timeout, and
    ``read_byte()`` reads one. A lone Esc (nothing follows) is ``"esc"``. ``ESC [ A`` /
    ``ESC O A`` (normal and application cursor mode) are ``"up"``, ``... B`` is
    ``"down"``. Any other sequence (Alt+key, Home, F-keys, modified arrows) is read to
    its end and ignored (``""``), so its bytes can't leak into the next key.
    """
    if not pending():
        return "esc"
    ch2 = read_byte()
    if ch2 not in ("[", "O"):
        return ""
    body = ""
    # A CSI sequence ends at a byte in 0x40-0x7E; parameters (digits, ';') come before.
    for _ in range(16):
        if not pending():
            return ""
        ch = read_byte()
        body += ch
        if "@" <= ch <= "~":
            break
    if body == "A":
        return "up"
    if body == "B":
        return "down"
    return ""


def get_key() -> str:
    """Read a single keypress from stdin (cross-platform).

    Returns ``"up"``, ``"down"``, ``"enter"``, ``"ctrl-c"``, ``"ctrl-d"``, ``"esc"``,
    the character typed, or ``""`` for a key the menus don't use. A bare Esc returns
    at once instead of blocking for a second byte, which used to swallow the next
    keypress (often the Ctrl-C meant to leave, gh #211).
    """
    if IS_WINDOWS:
        # Windows implementation using msvcrt. Special keys come as a \x00 / \xe0
        # prefix plus a scan code, so a lone \x1b is always Esc.
        ch = msvcrt.getch()
        if ch in (b"\x00", b"\xe0"):  # Special keys (arrows, function keys)
            ch2 = msvcrt.getch()
            if ch2 == b"H":
                return "up"
            elif ch2 == b"P":
                return "down"
            return ""  # Home, F-keys, ...: a scan code, not a character
        elif ch in (b"\r", b"\n"):
            return "enter"
        elif ch == b"\x03":  # Ctrl+C
            return "ctrl-c"
        elif ch in (b"\x04", b"\x1a"):  # Ctrl+D, or Ctrl+Z (the Windows console's EOF)
            return "ctrl-d"
        elif ch == b"\x1b":
            return "esc"
        return ch.decode("utf-8", errors="ignore")
    else:
        # Unix implementation using termios/tty. Bytes are read straight from the fd:
        # sys.stdin's text buffer could hold the rest of an escape sequence where
        # select() can't see it, which would turn an arrow key into an Esc.
        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)

        def read_byte() -> str:
            return os.read(fd, 1).decode("latin-1")

        def pending() -> bool:
            return bool(select.select([fd], [], [], _ESC_SEQUENCE_TIMEOUT)[0])

        try:
            # TCSANOW, not setraw's default TCSAFLUSH: a flush would throw away keys
            # typed ahead (the Enter of a quick "3⏎") before this read could see them.
            tty.setraw(fd, termios.TCSANOW)
            ch = read_byte()
            if ch == "":  # end of input
                return "ctrl-d"
            if ch == "\x1b":
                return _read_escape_sequence(read_byte, pending)
            elif ch == "\r" or ch == "\n":
                return "enter"
            elif ch == "\x03":  # Ctrl+C
                return "ctrl-c"
            elif ch == "\x04":  # Ctrl+D
                return "ctrl-d"
            return ch
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


# Keys that leave the arrow-key menu without deciding anything, like the dumb-terminal
# menu's Ctrl-C / end of input: exit 2, the turn stays paused (gh #174, gh #211).
_MENU_LEAVE_KEYS = ("ctrl-c", "ctrl-d", "esc", "q", "Q")


def select_option(options: List[str], prompt: str = "Select an option:") -> int:
    """
    Interactive option selector using arrow keys.

    Up/Down move the highlight, a digit ``1``-``N`` moves it to that option (the dumb
    terminal menu's numbering), and Enter picks the highlighted option. Ctrl-C,
    Ctrl-D, Esc and ``q`` leave the menu: exit 2, the turn stays paused. Any other key
    is ignored. Before gh #211 every key but the arrows was ignored, so typing ``3``
    then Enter to pick **Exit** approved the action that was highlighted.

    Args:
        options: List of option strings to display
        prompt: Prompt to show above options

    Returns:
        Index of selected option (0-based)
    """
    if _DUMB_TERM:
        return _select_option_typed(options, prompt)
    selected = 0
    num_options = len(options)

    # Hide cursor
    print("\033[?25l", end="")

    try:
        print(f"\n{BOLD}{prompt}{RESET}")
        print(f"{DIM}  ↑/↓ or 1-{num_options} to choose · Enter to confirm · Esc to leave{RESET}")

        # Print initial options
        for i, opt in enumerate(options):
            if i == selected:
                print(f"  {CYAN}❯ {opt}{RESET}")
            else:
                print(f"    {DIM}{opt}{RESET}")

        while True:
            try:
                key = get_key()
            except KeyboardInterrupt:  # Ctrl-C delivered as SIGINT, not as a key
                key = "ctrl-c"

            if key == "up" and selected > 0:
                selected -= 1
            elif key == "down" and selected < num_options - 1:
                selected += 1
            elif len(key) == 1 and key.isdigit() and 1 <= int(key) <= num_options:
                selected = int(key) - 1
            elif key == "enter":
                break
            elif key in _MENU_LEAVE_KEYS:
                # Leaving abandons the prompt the same way the menu's Exit does:
                # nothing was decided and the turn stays paused on the interrupt, so
                # exit 2 (ADR 0007). Ctrl-C used to exit 0, "turn completed", which let
                # `langstage-cli ... && next-step` run on an aborted approval (gh #174);
                # Ctrl-D and Esc were ignored (gh #211).
                print("\033[?25h", end="")  # Show cursor
                sys.exit(EXIT_PAUSED)
            else:
                continue  # an ignored key: nothing to redraw

            # Move cursor up to redraw options
            print(f"\033[{num_options}A", end="")

            # Redraw options
            for i, opt in enumerate(options):
                # Clear line and print option
                print("\033[2K", end="")  # Clear line
                if i == selected:
                    print(f"  {CYAN}❯ {opt}{RESET}")
                else:
                    print(f"    {DIM}{opt}{RESET}")

        return selected
    finally:
        # Show cursor
        print("\033[?25h", end="")


def _select_option_typed(options: List[str], prompt: str) -> int:
    """The approval menu as a numbered list and a typed choice.

    The arrow-key menu redraws itself with cursor-up and line-clear escapes, which a
    dumb terminal prints as literal text, and editor shells (Emacs ``M-x shell``) send
    whole lines, not keypresses (gh #182). A mintty / Git Bash pty on Windows feeds
    lines to stdin but not the keypresses ``msvcrt.getch()`` reads, so it gets this
    menu too (gh #219).

    A choice is the option's number, or a word that starts exactly one option's label
    (``a`` or ``approve`` for "Approve all actions", ``r``, ``e`` ...). Enter alone
    picks the first option. ``q``, Ctrl-C or end of input abandon the prompt the same
    way the arrow-key menu's Esc does: exit 2, paused.
    """
    print(f"\n{prompt}")
    for i, opt in enumerate(options, 1):
        print(f"  {i}. {opt}")
    while True:
        try:
            raw = _prompt_line(f"Choose 1-{len(options)} [1]: ").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            sys.exit(EXIT_PAUSED)
        if not raw:
            return 0
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return int(raw) - 1
        word = raw.lower()
        if word in ("q", "quit"):
            print()
            sys.exit(EXIT_PAUSED)
        matches = [i for i, opt in enumerate(options) if opt.lower().startswith(word)]
        if len(matches) == 1:
            return matches[0]
        print(f"Enter a number from 1 to {len(options)}, or the start of an option's name.")


def _prompt_line(prompt: str) -> str:
    """``input()`` at an approval prompt, where one Ctrl-C raises ``KeyboardInterrupt``.

    The approval prompts run inside the turn's ``asyncio.Runner``, whose SIGINT handler
    (Python 3.11+) only schedules a task cancel on the first Ctrl-C. A blocking
    ``input()`` never yields to the loop, so that press was swallowed and only a
    second one exited (gh #189). The default handler is put back for the duration of
    the read, so the first press reaches the caller's ``except KeyboardInterrupt``.
    """
    try:
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    except ValueError:  # not the main thread: signal handlers can't be changed here
        return input(prompt)
    try:
        return input(prompt)
    finally:
        signal.signal(signal.SIGINT, previous)


def handle_interrupt_input(
    num_actions: int = 1, is_generic: bool = False, interrupt: Optional[Dict[str, Any]] = None
) -> Any:
    """
    Read an answer or a tool-review decision and return the graph's resume payload.

    Args:
        num_actions: Number of pending tool calls that need decisions
        is_generic: True for a generic/scalar ``interrupt(value)`` (gh #99), False
            for a deepagents tool-REVIEW interrupt.
        interrupt: The interrupt frame's payload (``action_requests``,
            ``review_configs``, ``allowed_decisions``), used to check a custom decision
            before it is sent (gh #195).

    Returns:
        For a deepagents tool-review interrupt, a ``{"decisions": [...]}`` envelope
        (unchanged — the tool-review protocol). For a generic interrupt, the RAW
        value the user provides, UNWRAPPED, so ``value = interrupt("What is your
        name?")`` gets exactly that value back instead of a ``{"decisions": [...]}``
        envelope it never asked for (gh #99).
    """
    # The approval menu is arrow-key driven, so it needs a real terminal on stdin.
    # Without this guard a piped / CI / cron run (`… "do X" </dev/null`) printed the
    # cursor-hide escape and the whole menu to STDOUT — violating the contract that a
    # piped single-shot run carries only the agent's reply — and then crashed inside
    # get_key(): `termios.tcgetattr()` raises on a non-tty, surfacing as a cryptic
    # `Error: (25, 'Inappropriate ioctl for device')`. Check BEFORE anything is
    # printed, and fail loudly rather than auto-approving: an interrupt() is a request
    # for human review, so silently approving an action nobody saw is worse than
    # stopping. `--no-interactive` remains the documented way to opt into
    # auto-approval, and the message points at it. (gh #86) On Windows `<NUL` passes
    # isatty() but can't feed the menu's msvcrt.getch(), so it's checked too (gh #217).
    # A mintty / Git Bash pty is a person at a terminal whose keypresses getch() can't
    # read either, but it does feed lines, so it gets the typed menu (gh #219).
    typed = not _stdin_drives_menu() and _stdin_is_interactive()
    if not typed and not _stdin_drives_menu():
        _end_reply_line()
        print(
            "Error: approval required but stdin is not a terminal.\n"
            + (
                "Re-run with --no-interactive to continue with an empty answer."
                if is_generic  # a question: there is nothing to approve
                else "Re-run with --no-interactive to auto-approve pending actions."
            ),
            file=sys.stderr,
        )
        # The run is fine but paused on human input: the family "paused" code (ADR 0007).
        sys.exit(EXIT_PAUSED)
    pick = _select_option_typed if typed else select_option

    if is_generic:
        # A generic interrupt() asks for an arbitrary value, not tool approval, so
        # "Approve/Reject" have no meaning and wrapping the answer in
        # {"decisions": [...]} corrupts it (gh #99). Collect a raw value and resume
        # with it UNWRAPPED: the canonical `value = interrupt("What is your name?")`
        # case, where the user types `Alice` and the agent must receive `"Alice"`,
        # not an envelope. What was typed is the answer, as text (gh #206).
        # A menu would consume the first keystrokes as shortcuts (gh #252).
        # Only a shortened preview needs the option to see the rest.
        if _approval_was_cut(interrupt):
            options = ["Provide a response", _SHOW_FULL, "Exit"]
            while True:
                choice = options[pick(options, "How would you like to respond?")]
                if choice == "Exit":
                    sys.exit(EXIT_PAUSED)
                if choice != _SHOW_FULL:
                    break
                _print_full_arguments(interrupt)
        print(
            f"{DIM}Type your answer. It is sent as text; a JSON object or array is sent as data. "
            f"Ctrl+C to leave the turn paused.{RESET}"
        )
        return _generic_answer(_approval_input())

    # "Approve all" / "Reject all" are offered only when every pending action allows
    # that verb. They used to be offered always, so on HumanInTheLoopMiddleware(
    # allowed_decisions=["approve", "edit"]) "Reject all" sent a decision the
    # middleware refuses and the turn errored (gh #197).
    entries = []
    if _all_actions_allow("approve", num_actions, interrupt):
        entries.append(("Approve all actions", "approve"))
    if _all_actions_allow("reject", num_actions, interrupt):
        entries.append(("Reject all actions", "reject"))
    if _approval_was_cut(interrupt):
        entries.append((_SHOW_FULL, "full"))
    entries += [("Provide custom decision (JSON)", "custom"), ("Exit", "exit")]
    options = [label for label, _ in entries]

    while True:
        action = entries[pick(options, "How would you like to proceed?")][1]

        if action == "full":
            _print_full_arguments(interrupt)
            continue  # nothing sent; show the menu again
        if action in ("approve", "reject"):
            return decisions_resume([{"type": action} for _ in range(num_actions)])
        elif action == "custom":
            decisions = _prompt_custom_decision(num_actions, interrupt)
            if decisions is _BACK_TO_MENU:
                continue  # nothing sent; show the menu again
            return decisions_resume(decisions)
        else:
            sys.exit(EXIT_PAUSED)  # left while paused on the interrupt (ADR 0007)


def _generic_answer(raw: str) -> Any:
    """The value a typed answer to a generic ``interrupt()`` resumes the graph with.

    The answer is the text that was typed, the way ``input()`` would return it. Every
    answer used to be tried as JSON first, so a ZIP code ``94110`` reached the graph
    as an int, ``true`` as a bool, ``1e3`` as a float, and ``null`` as ``None``, which
    LangGraph reads as "no answer" and asks the question again (gh #206).

    One exception keeps a structured answer possible (gh #99): text that is a
    complete JSON object or array (``{"a": 1}``, ``["Alice", "B"]``) is sent as that
    dict or list. Nothing else is decoded, so ``[sic] yes`` and ``"quoted"`` stay
    exactly as typed, quotes and surrounding spaces included.
    """
    text = raw.strip()
    if text[:1] in ("{", "["):
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            return raw
        if isinstance(value, (dict, list)):
            return value
    return raw


# Returned by _prompt_custom_decision when the user goes back to the menu. A sentinel,
# not None, because `null` is valid JSON a user could type as a decision.
_BACK_TO_MENU = object()


def _approval_input() -> str:
    """Read one line at an approval prompt.

    Ctrl-C or end of input here abandons the approval like Ctrl-C at the menu: the
    turn stays paused on the interrupt, so exit 2 (ADR 0007, gh #174).
    """
    try:
        return _prompt_line(make_prompt("❯", BLUE))
    except (KeyboardInterrupt, EOFError):
        print()
        sys.exit(EXIT_PAUSED)


def _prompt_custom_decision(
    num_actions: int = 1, interrupt: Optional[Dict[str, Any]] = None
) -> Any:
    """Read the "Provide custom decision (JSON)" answer as a list of decisions.

    Invalid JSON shows the parse error and asks again. It used to send a reject for
    every pending action, so a typo while editing a call rejected it and resumed the
    agent (gh #174). A decision the interrupt would refuse is caught the same way:
    once LangGraph has a resume value for an interrupt, a failed resume keeps it and
    every later answer replays it, so it must be checked before it is sent (gh #195).
    An empty line returns ``_BACK_TO_MENU`` and nothing is sent.
    """
    print("Enter your decision as JSON (one decision is applied to all actions):")
    print(f"{DIM}  {_decision_shapes(_allowed_verbs(interrupt, 0), interrupt)}{RESET}")
    print(f"{DIM}Press Enter on an empty line to go back to the menu.{RESET}")
    while True:
        json_str = _approval_input().strip()
        if not json_str:
            return _BACK_TO_MENU
        try:
            value = json.loads(json_str)
        except json.JSONDecodeError as e:
            print(f"{RED}⏺ Invalid JSON: {e}. Nothing was sent; try again.{RESET}")
            continue
        decisions, problem = _check_custom_decision(value, num_actions, interrupt)
        if problem is None:
            return decisions
        print(f"{RED}⏺ {problem} Nothing was sent; try again.{RESET}")


_FALLBACK_VERBS = ("approve", "edit", "reject", "respond")


def _allowed_verbs(interrupt: Optional[Dict[str, Any]], index: int) -> List[str]:
    """The decision verbs the interrupt allows for its ``index``-th action.

    LangChain's HumanInTheLoopMiddleware lists them per tool in ``review_configs``;
    core also puts the union on the frame as ``allowed_decisions``.
    """
    interrupt = interrupt if isinstance(interrupt, dict) else {}
    requests = interrupt.get("action_requests")
    configs = interrupt.get("review_configs")
    if isinstance(requests, list) and isinstance(configs, list) and index < len(requests):
        key = _tool_key(requests[index])
        name = requests[index].get(key) if key else None
        for rc in configs:
            if isinstance(rc, dict) and rc.get("action_name") == name:
                verbs = rc.get("allowed_decisions")
                if isinstance(verbs, list) and verbs:
                    return [str(v) for v in verbs]
    verbs = interrupt.get("allowed_decisions")
    if isinstance(verbs, list) and verbs:
        return [str(v) for v in verbs]
    return list(_FALLBACK_VERBS)


def _all_actions_allow(verb: str, num_actions: int, interrupt: Optional[Dict[str, Any]]) -> bool:
    """Whether every pending action allows ``verb`` (gh #197)."""
    from langstage_core import normalize_decision

    return all(
        normalize_decision(verb, _allowed_verbs(interrupt, i)) == verb
        for i in range(max(num_actions, 1))
    )


def _decision_shapes(allowed: List[str], interrupt: Optional[Dict[str, Any]] = None) -> str:
    """One line showing the JSON shape of each allowed decision.

    The fields are LangChain HumanInTheLoopMiddleware's. Every interrupt core checks
    as one (:func:`_is_hitl_request`) gets them, so a shape the hint shows is a shape
    core accepts (gh #209). Other interrupts get the bare ``{"type": ...}`` of each verb.
    """
    shapes = (
        {}
        if not _is_hitl_request(interrupt)
        else {
            "approve": '{"type": "approve"}',
            "reject": '{"type": "reject", "message": "why"}',
            "respond": '{"type": "respond", "message": "reply"}',
            "edit": '{"type": "edit", "edited_action": {"name": "tool", "args": {...}}}',
        }
    )
    order = [v for v in _FALLBACK_VERBS if v in allowed] + [
        v for v in allowed if v not in _FALLBACK_VERBS
    ]
    return " | ".join(shapes.get(v, f'{{"type": "{v}"}}') for v in order)


# Key under which _stream_turn puts the graph's own pending interrupt value on the
# interrupt payload it hands the approval prompt (gh #209).
_PENDING_VALUE = "_pending_value"


def _is_hitl_request(interrupt: Optional[Dict[str, Any]]) -> bool:
    """Whether core checks answers to this interrupt as a HITL request (gh #209).

    Core's resume path validates a decision when the graph's pending interrupt value
    is a dict with an ``action_requests`` list (``langstage_core.resume``), whether
    or not it carries ``review_configs``. The frame can't tell: core normalizes every
    interrupt (a legacy ``HumanInterrupt`` list, a plain dict) into ``action_requests``.
    So the turn loop reads the graph's own value and puts it on the payload under
    ``_PENDING_VALUE``; this applies core's test to it. Without it (no checkpointer,
    or more than one interrupt pending) a non-empty ``review_configs`` is the sign.
    """
    if not isinstance(interrupt, dict):
        return False
    if _PENDING_VALUE in interrupt:
        value = interrupt[_PENDING_VALUE]
        return isinstance(value, dict) and isinstance(value.get("action_requests"), list)
    configs = interrupt.get("review_configs")
    return isinstance(configs, list) and bool(configs)


def _check_custom_decision(
    value: Any, num_actions: int, interrupt: Optional[Dict[str, Any]]
) -> Tuple[List[Any], Optional[str]]:
    """Check a typed custom decision against the pending interrupt (gh #195).

    Returns ``(decisions, None)`` with one decision per pending action, or
    ``([], problem)`` naming what is wrong. One decision object applies to every
    action. A pasted ``{"decisions": [...]}`` envelope (or a bare list) is unwrapped
    and must hold one decision, or one per action.
    """
    from langstage_core import normalize_decision

    if isinstance(value, dict) and "decisions" in value and "type" not in value:
        value = value["decisions"]
    if isinstance(value, list):
        if len(value) == 1:
            value = value * num_actions
        elif len(value) != num_actions:
            return [], (
                f"Got {len(value)} decisions for {num_actions} pending action(s); "
                "give one decision, or one per action."
            )
        items = value
    else:
        items = [value] * num_actions

    for i, decision in enumerate(items):
        if not isinstance(decision, dict) or not isinstance(decision.get("type"), str):
            return [], (
                'A decision is a JSON object with a "type", e.g. {"type": "approve"}; '
                f"allowed: {', '.join(_allowed_verbs(interrupt, i))}."
            )

    # A HITL request is checked by core, with the same rules and against the same
    # value its resume path checks (core gh #227, gh #209). Other interrupts read
    # their own payload, so only the verb is checked here.
    if _is_hitl_request(interrupt):
        from langstage_core import decision_problems

        target = interrupt.get(_PENDING_VALUE, interrupt)
        problems = decision_problems({"decisions": list(items)}, target)
        if problems:
            return [], "; ".join(problems) + "."
        return list(items), None
    for i, decision in enumerate(items):
        allowed = _allowed_verbs(interrupt, i)
        if normalize_decision(decision["type"], allowed) is None:
            return [], (
                f"Decision type '{decision['type']}' is not allowed here; "
                f"allowed: {', '.join(allowed)}."
            )
    return list(items), None


def print_help():
    """Print formatted help information."""
    print(f"\n{BOLD}{BRIGHT_CYAN}Commands{RESET}")
    print(f"{DIM}{'─' * 40}{RESET}")

    # Get all registered commands and display them
    commands = command_registry.all_commands()
    for cmd in sorted(commands, key=lambda c: c.name):
        aliases_str = ""
        if cmd.aliases:
            # Each alias as its own cyan "/x" token. The old
            # `…join([""] + aliases)[4:]` sliced into the leading ANSI escape,
            # leaking a literal "36m" and bleeding color (gh #-dogfood).
            aliases_str = "".join(f", {CYAN}/{alias}{RESET}" for alias in cmd.aliases)
        print(f"  {CYAN}/{cmd.name}{RESET}{aliases_str}")
        print(f"    {DIM}{cmd.description}{RESET}")

    print()
    print(f"{BOLD}{BRIGHT_CYAN}Shortcuts{RESET}")
    print(f"{DIM}{'─' * 40}{RESET}")
    print(f"  {CYAN}Tab{RESET}               Autocomplete commands")
    print(
        f"  {CYAN}Ctrl+C{RESET}            Stop the running turn; at the prompt, press twice to exit"
    )
    print(f"  {CYAN}!command{RESET}          Run a command in your shell; the agent doesn't see it")
    print(
        f"  {CYAN}↑/↓{RESET}, {CYAN}1-9{RESET}         Choose an approval option ({CYAN}Esc{RESET} leaves)"
    )
    print()


# --- Built-in Slash Commands ---


@register_command(
    name="help",
    description="Show this help message",
    aliases=["h", "?"],
)
def cmd_help(args: str, context: Dict[str, Any]) -> Optional[str]:
    """Display help information."""
    if args:
        # Show help for a specific command
        cmd = command_registry.get(args)
        if cmd:
            print(f"\n{BOLD}{BRIGHT_CYAN}/{cmd.name}{RESET}")
            print(f"  {cmd.description}")
            if cmd.aliases:
                print(f"  {DIM}Aliases: /{', /'.join(cmd.aliases)}{RESET}")
            if cmd.usage:
                print(f"  {DIM}Usage: {cmd.usage}{RESET}")
            print()
        else:
            print(f"{YELLOW}Unknown command: /{args}{RESET}")
    else:
        print_help()
    return None


@register_command(
    name="quit",
    description="Exit the CLI",
    aliases=["q", "exit"],
)
def cmd_quit(args: str, context: Dict[str, Any]) -> Optional[str]:
    """Exit the CLI."""
    return "exit"  # Special return value to signal exit


@register_command(
    name="clear",
    description="Clear conversation history",
    aliases=["c"],
)
def cmd_clear(args: str, context: Dict[str, Any]) -> Optional[str]:
    """Clear the conversation history."""
    context["config"]["configurable"]["thread_id"] = str(uuid.uuid4())
    print(f"\n{GREEN}✓ Conversation cleared{RESET}\n")
    return None


@register_command(
    name="version",
    description="Show version information",
    aliases=["v"],
)
def cmd_version(args: str, context: Dict[str, Any]) -> Optional[str]:
    """Display version information."""
    print(f"\n{BOLD}{BRIGHT_CYAN}langstage-cli{RESET} v{__version__}")
    agent_name = context.get("agent_name", "Unknown")
    print(f"{DIM}Agent: {agent_name}{RESET}\n")
    return None


@register_command(
    name="status",
    description="Show current session status",
    aliases=["s"],
)
def cmd_status(args: str, context: Dict[str, Any]) -> Optional[str]:
    """Display current session status."""
    config = context.get("config", {})
    thread_id = config.get("configurable", {}).get("thread_id", "N/A")
    agent_name = context.get("agent_name", "Unknown")
    verbose = context.get("verbose", False)

    print(f"\n{BOLD}{BRIGHT_CYAN}Session Status{RESET}")
    print(f"{DIM}{'─' * 30}{RESET}")
    print(f"  {DIM}Agent:{RESET}       {agent_name}")
    shown_id = sessions.display_id(thread_id)
    print(f"  {DIM}Thread ID:{RESET}   {shown_id}{'...' if shown_id != thread_id else ''}")
    # No "Mode: async/sync" line: since ADR 0003 there is exactly one (async) path,
    # so the value was reporting a distinction the runtime does not have (gh #88).
    print(f"  {DIM}Verbose:{RESET}     {'on' if verbose else 'off'}")
    print(f"  {DIM}CWD:{RESET}         {os.getcwd()}")
    # Session persistence, when active (gh #102): so it's discoverable and honored-as-
    # advertised (persistence on/off, durable store path).
    session_info = config.get("_session_info")
    if isinstance(session_info, dict) and session_info.get("persist"):
        durable = session_info.get("durable")
        how = "durable" if durable else "the agent's own checkpointer; CLI store not used"
        print(f"  {DIM}Persist:{RESET}     on ({how})")
        if session_info.get("store"):
            print(f"  {DIM}Store:{RESET}       {session_info['store']}")
    elif isinstance(session_info, dict) and session_info.get("read_only"):
        print(f"  {DIM}Persist:{RESET}     off (--no-persist: read-only resume, nothing saved)")
    print()
    return None


def _live_resolved_report(config: Dict[str, Any], context: Dict[str, Any]) -> str:
    """Render the full resolved-config diagnostic from LIVE runtime state (gh #97).

    Bare ``/config`` used to print ``_resolved_config_report`` — a string frozen at
    startup — so after a runtime mutation (``/verbose``, ``/config verbose on``,
    ``/reset``) it contradicted ``/status``, the single-key ``/config <key>`` read, and
    even its own ``✓ Set`` line, and mislabelled an overridden value ``[default]``.

    Instead we re-render the ONE ``describe()`` diagnostic from the ``CodeConfig``
    resolved at startup, overlaid with live state: ``verbose`` from
    ``context["verbose"]`` and the live ``[configurable]`` values (so a ``/reset``
    thread_id shows through). The stored cfg keeps its startup-frozen
    ``_sources``/``_toml_paths``, so this RE-RENDERS rather than RE-RESOLVES — it can't
    pick up the ``LANGSTAGE_WORKSPACE_ROOT`` that ``apply_workspace`` self-publishes, so
    the #64 fix still holds and static keys keep their true provenance.

    A field changed at runtime is relabelled ``[override]`` (never ``[default]``),
    reusing ``describe()``'s own source vocabulary so the live view agrees with
    ``/status`` and ``/config <key>``. Falls back to the frozen snapshot string only
    when the resolved cfg is unavailable (e.g. a hand-built test context).
    """
    # The session-persistence block (gh #108), computed at startup, appended to every
    # rendering so /config surfaces persistence exactly as --show-config does.
    persist_block = config.get("_persist_diagnostic")

    resolved_cfg = config.get("_resolved_config")
    if resolved_cfg is None:
        # No live cfg to render from: honour the startup snapshot as-is, and only
        # re-resolve if even that is absent (never re-resolve otherwise — gh #64).
        report = config.get("_resolved_config_report")
        if report is None:
            from langstage_cli.config import CodeConfig

            report = _describe(
                CodeConfig.resolve(),
                omit_keys=_INERT_KEYS,
                configurable=config.get("configurable") or None,
            )
        if persist_block:
            report += "\n" + persist_block
        return report

    # Overlay the one runtime-mutable field (verbose) onto a copy, keeping every static
    # key's frozen provenance. Relabel it [override] only when it actually differs from
    # the startup-resolved value, so an unchanged value keeps its true source.
    live_cfg = copy.copy(resolved_cfg)
    live_cfg._sources = dict(resolved_cfg.sources)
    live_verbose = context.get("verbose", resolved_cfg.verbose)
    if live_verbose != resolved_cfg.verbose:
        live_cfg.verbose = live_verbose
        live_cfg._sources["verbose"] = "override"

    # Overlay live [configurable] values onto the startup key set, so /reset's new
    # thread_id shows through while the table's shape stays byte-identical to startup
    # (a key absent at startup — e.g. an auto thread_id when the TOML set none — stays
    # hidden, keeping /config's table matching --show-config's).
    snap_conf = config.get("_snap_configurable")
    live_conf = config.get("configurable") or {}
    overlaid = None
    if isinstance(snap_conf, dict) and snap_conf:
        overlaid = {k: live_conf.get(k, v) for k, v in snap_conf.items()}

    report = _describe(live_cfg, omit_keys=_INERT_KEYS, configurable=overlaid)
    if persist_block:
        report += "\n" + persist_block
    return report


@register_command(
    name="config",
    description="Show or set configuration",
    aliases=["cfg"],
    usage="/config [key] [value]",
)
def cmd_config(args: str, context: Dict[str, Any]) -> Optional[str]:
    """Show or modify configuration."""
    config = context.get("config", {})

    if not args:
        print(f"\n{BOLD}{BRIGHT_CYAN}Configuration{RESET}")
        print(f"{DIM}{'─' * 30}{RESET}")

        sources = config.get("_toml_sources", [])
        if sources:
            print(f"  {DIM}TOML sources:{RESET}")
            for src in sources:
                print(f"    {DIM}- {src}{RESET}")
        else:
            print(f"  {DIM}TOML sources:{RESET} {DIM}(none — using defaults){RESET}")

        # Full resolved view — the COMPLETE describe() diagnostic (fields + source +
        # env/TOML keys + the [configurable] table), RE-RENDERED from live state so it
        # reflects runtime mutations (/verbose, /config verbose on, /reset) and agrees
        # with /status and /config <key> instead of contradicting them (gh #97). This
        # re-renders the startup-resolved cfg (frozen provenance) rather than
        # re-resolving, so workspace_root's source stays truthful — the #64 fix holds —
        # and the startup table still matches --show-config byte-for-byte (gh #64, #66).
        report = _live_resolved_report(config, context)
        for line in report.splitlines():
            safe_print(f"  {line}")
        print()
    else:
        parts = args.split(maxsplit=1)
        if len(parts) == 1:
            key = parts[0]
            configurable = config.get("configurable", {})
            if key in configurable:
                print(f"\n{CYAN}{key}:{RESET} {configurable[key]}\n")
            elif key in ("verbose", "stream_mode"):
                # async_mode is gone from this map: it was a dead knob whose only
                # remaining job was to report itself back to the user (gh #88).
                print(f"\n{CYAN}{key}:{RESET} {context.get(key)}\n")
            else:
                print(f"{YELLOW}Unknown config key: {key}{RESET}")
        else:
            key, value = parts
            if key == "verbose":
                context["verbose"] = value.lower() in ("true", "1", "on", "yes")
                print(f"{GREEN}✓ Set verbose = {context['verbose']}{RESET}")
            else:
                print(f"{YELLOW}Cannot modify {key} at runtime (edit langstage.toml){RESET}")
    return None


async def _aget_state_via_durable_saver(graph: Any, store_path: str, config: Dict[str, Any]) -> Any:
    """Read graph state through the ASYNC checkpointer API on a freshly-opened saver.

    In the shipped persist-on default (gh #102) the durable checkpointer is an
    ``AsyncSqliteSaver`` opened INSIDE each turn's own event loop and closed when the turn
    ends (its aiosqlite connection can't cross loops) — so by the time ``/history`` runs
    there is no live saver. A SYNC ``graph.get_state()`` against that async-only, already-
    closed saver schedules ``aget_tuple()`` as a never-awaited coroutine and surfaces
    ``Event loop is closed`` plus a ``RuntimeWarning`` (gh #106). Mirror
    ``_run_turn_persistent``: open a fresh saver over the SAME SQLite file in THIS loop and
    read through the async API, so ``/history`` renders on a normal persist-on run.
    """
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    async with AsyncSqliteSaver.from_conn_string(store_path) as saver:
        return await _with_checkpointer(graph, saver).aget_state(config)


def _history_text(msg: Any) -> str:
    """A stored message as ``/history`` shows it (gh #231).

    Content blocks (ChatAnthropic, reasoning models, the OpenAI Responses API) show
    their text, not the list's Python repr; thinking and its signature are left out,
    as the live render collapses them. A turn that calls tools names each call, so a
    tool-call-only turn isn't an empty ``Agent:`` entry.
    """
    content = getattr(msg, "content", msg)
    if isinstance(content, str):
        parts = [content]
    elif isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                kind = block.get("type")
                if kind == "text" and isinstance(block.get("text"), str):
                    parts.append(block["text"])
                elif kind in _HISTORY_SKIPPED_BLOCKS:
                    continue  # reasoning isn't the reply; tool calls are listed below
                elif kind:
                    parts.append(f"<{kind}>")
    else:
        parts = [str(content)]
    for call in getattr(msg, "tool_calls", None) or ():
        if not isinstance(call, dict):
            continue
        try:
            args = json.dumps(call.get("args", {}), ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            args = str(call.get("args"))
        parts.append(f"→ {call.get('name') or 'tool'}({args})")
    return "\n".join(p for p in parts if p)


#: Content blocks ``/history`` leaves out: reasoning, and tool calls (named instead).
_HISTORY_SKIPPED_BLOCKS = frozenset(
    {
        "thinking",
        "redacted_thinking",
        "reasoning",
        "tool_use",
        "tool_call",
        "function_call",
        "server_tool_use",
    }
)


@register_command(
    name="history",
    description="Show recent messages (if available)",
    aliases=["hist"],
)
def cmd_history(args: str, context: Dict[str, Any]) -> Optional[str]:
    """Display conversation history if available."""
    graph = context.get("graph")
    config = context.get("config", {})

    if graph is None:
        print(f"{YELLOW}No graph available{RESET}")
        return None

    # The durable per-workspace store (gh #102), when persistence is on: read history
    # through the async saver on its own loop (gh #106) instead of the sync get_state,
    # which can't drive the closed AsyncSqliteSaver.
    session_info = config.get("_session_info") if isinstance(config, dict) else None
    # (A read-only resume, gh #147, has a store too — its throwaway snapshot.)
    store_path = session_info.get("store") if isinstance(session_info, dict) else None

    try:
        # Prefer the async read on the durable store; otherwise the sync path still works
        # (an in-memory checkpointer, e.g. --no-persist, drives get_state fine).
        state = None
        if store_path:
            state = asyncio.run(_aget_state_via_durable_saver(graph, store_path, config))
        elif hasattr(graph, "get_state"):
            state = graph.get_state(config)
        else:
            print(f"{DIM}Graph does not support state retrieval{RESET}")
            return None

        if state and hasattr(state, "values"):
            messages = state.values.get("messages", [])
            if messages:
                print(f"\n{BOLD}{BRIGHT_CYAN}Conversation History{RESET}")
                print(f"{DIM}{'─' * 40}{RESET}")

                # Show last N messages
                limit = 10
                if args:
                    try:
                        limit = int(args)
                    except ValueError:
                        pass

                for msg in messages[-limit:]:
                    role = getattr(msg, "type", "unknown")
                    content = _history_text(msg)

                    if role == "human":
                        print(f"\n  {BRIGHT_BLUE}You:{RESET}")
                    elif role == "ai":
                        print(f"\n  {BRIGHT_CYAN}Agent:{RESET}")
                    else:
                        print(f"\n  {DIM}{role}:{RESET}")

                    # A stored tool result is outside content: escape it, then
                    # truncate (gh #180).
                    content = _escape_controls(str(content), keep="\n\t")
                    if len(content) > 200:
                        content = content[:200] + "..."
                    content = content.replace("\n", "\n  ")  # keep lines under the label
                    safe_print(f"  {DIM}{content}{RESET}")
                print()
            else:
                print(f"{DIM}No messages in history{RESET}")
        else:
            print(f"{DIM}No state available{RESET}")
    except Exception as e:
        safe_print(f"{DIM}Could not retrieve history: {e}{RESET}")

    return None


@register_command(
    name="reset",
    description="Reset the session (clear history and restart)",
    aliases=["restart"],
)
def cmd_reset(args: str, context: Dict[str, Any]) -> Optional[str]:
    """Reset the session."""
    context["config"]["configurable"]["thread_id"] = str(uuid.uuid4())
    print(f"\n{GREEN}✓ Session reset{RESET}")
    print(f"{DIM}New thread ID: {context['config']['configurable']['thread_id'][:8]}...{RESET}\n")
    return None


@register_command(
    name="verbose",
    description="Toggle verbose output mode",
    usage="/verbose [on|off]",
)
def cmd_verbose(args: str, context: Dict[str, Any]) -> Optional[str]:
    """Toggle or set verbose output mode.

    Bare ``/verbose`` flips the current value — honouring the advertised "Toggle
    verbose output mode" contract (gh #79) — while ``/verbose on|off`` sets it
    explicitly. Either way the new state is reported.
    """
    verbose = context.get("verbose", False)
    if args:
        if args.lower() in ("on", "true", "1"):
            verbose = True
        elif args.lower() in ("off", "false", "0"):
            verbose = False
        else:
            print(f"{YELLOW}Usage: /verbose [on|off]{RESET}")
            return None
    else:
        # Bare /verbose toggles, matching the "Toggle" description (gh #79).
        verbose = not verbose
    context["verbose"] = verbose
    print(f"{GREEN}✓ Verbose mode {'enabled' if verbose else 'disabled'}{RESET}")
    return None


def get_command_suggestions(partial: str) -> List[str]:
    """Get command suggestions based on partial input.

    Args:
        partial: Partial command name (without leading /)

    Returns:
        List of matching command names
    """
    partial_lower = partial.lower()
    suggestions = []

    for cmd in command_registry.all_commands():
        # Check main command name
        if cmd.name.startswith(partial_lower):
            suggestions.append(cmd.name)
        # Check aliases
        for alias in cmd.aliases:
            if alias.startswith(partial_lower) and cmd.name not in suggestions:
                suggestions.append(cmd.name)

    return sorted(suggestions)


def command_completer(text: str, state: int) -> Optional[str]:
    """Readline completer for slash commands.

    Args:
        text: Current text being completed
        state: State index for multiple completions

    Returns:
        Next completion or None
    """
    # Only complete if starting with /
    if not text.startswith("/"):
        return None

    partial = text[1:]  # Remove leading /
    suggestions = ["/" + s for s in get_command_suggestions(partial)]

    if state < len(suggestions):
        return suggestions[state]
    return None


# ── Multi-line input (gh #232) ────────────────────────────────────────────
#
# input() returns one line, so a pasted multi-line prompt used to become one turn per
# line, and a pasted "/reset" line ran as a command. A paste arrives as a burst: when
# more input is already waiting right after a line, the lines are one message. A
# terminal whose readline brackets pastes returns the newlines inside one line; that
# is one message too. Typed multi-line input goes in a """ block.

#: How long to wait for the rest of a paste after each line. A person can't type the
#: next key this fast after Enter; a terminal delivering a paste always does.
_PASTE_GAP_SECONDS = 0.05

#: Opens and closes a typed multi-line message.
_BLOCK_FENCE = '"""'


def _stdin_has_pending(timeout: float = _PASTE_GAP_SECONDS) -> bool:
    """Whether more terminal input is already waiting (the rest of a paste).

    False when stdin isn't an interactive terminal, or the check fails: then each
    line stands alone, as before.
    """
    try:
        if not sys.stdin.isatty():
            return False
        if IS_WINDOWS:
            deadline = time.monotonic() + timeout
            while True:
                if msvcrt.kbhit():
                    return True
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.005)
        ready, _, _ = select.select([sys.stdin], [], [], timeout)
        return bool(ready)
    except Exception:  # noqa: BLE001 - no terminal to ask: treat lines one at a time
        return False


def _read_block(first: str) -> str:
    '''The rest of a """ block whose opening line (after the fence) is ``first``.'''
    lines = [first] if first.strip() else []
    while True:
        try:
            line = input("" if _QUIET else make_prompt("…", DIM))
        except EOFError:
            break
        if line.rstrip().endswith(_BLOCK_FENCE):
            last = line.rstrip()[: -len(_BLOCK_FENCE)]
            if last.strip():
                lines.append(last)
            break
        lines.append(line)
    return "\n".join(lines)


def read_user_message(prompt: str) -> Tuple[str, bool]:
    '''Read one message from the REPL: ``(text, multiline)`` (gh #232).

    - A line on its own is a message, a slash command or a ``!`` command, as before.
    - A paste is one message, newlines and indentation kept. ``multiline`` is True, so
      a line inside it that starts with ``/`` or ``!`` is text, never a command.
    - A typed line that starts with """ opens a block that ends at a line ending with
      """; the lines between are one message. Inside a paste, """ is just text.
    '''
    lines = [input(prompt)]
    while _stdin_has_pending():
        try:
            lines.append(input(""))
        except EOFError:
            break
    text = "\n".join(lines)
    stripped = text.strip()
    # The fence is for typing: only a single typed line opens a block. A paste that
    # starts with """ (a Python docstring) is sent as-is, quotes kept (gh #236).
    if "\n" not in stripped and stripped.startswith(_BLOCK_FENCE):
        body = stripped[len(_BLOCK_FENCE) :]
        if body.strip() and body.rstrip().endswith(_BLOCK_FENCE):
            # Opened and closed on one line.
            body = body.rstrip()[: -len(_BLOCK_FENCE)]
        else:
            body = _read_block(body.lstrip(" "))
        return body.strip("\n").rstrip(), True
    if "\n" in stripped:
        # Drop the blank lines and spaces around it, but keep each line's indentation
        # (a pasted traceback keeps its shape).
        return text.strip("\n").rstrip(), True
    return stripped, False


def setup_readline_completion():
    """Set up readline for tab completion of slash commands."""
    if not HAS_READLINE:
        return

    readline.set_completer(command_completer)
    readline.set_completer_delims(" \t\n")

    readline.parse_and_bind(_tab_binding(readline))


def _tab_binding(module) -> str:
    """The Tab binding in the syntax of the readline library actually loaded (gh #242).

    libedit (macOS, and every python-build-standalone Python that uv downloads, Linux
    included) ignores GNU's ``tab: complete``; GNU readline doesn't know libedit's
    ``bind ^I rl_complete``. Choosing by OS left Tab dead on uv-managed Linux Pythons.
    Python 3.13+ says which one it is in ``readline.backend``; older ones in the
    module docstring.
    """
    backend = getattr(module, "backend", None)
    if backend is None:
        backend = (
            "editline" if "libedit" in (getattr(module, "__doc__", None) or "") else "readline"
        )
    return "bind ^I rl_complete" if backend == "editline" else "tab: complete"


_DEBUG_ENV = "LANGSTAGE_DEBUG"


@contextmanager
def _debug_tracebacks(enabled: bool):
    """Turn on core's error-frame tracebacks for the wrapped turn when ``enabled``.

    Core attaches ``traceback`` to the terminal ``error`` frame only when the resolved
    ``debug`` is on (``LANGSTAGE_DEBUG``), resolved per error — so setting the env var for
    the turn is enough. ``-v`` is the CLI's documented "show me more" knob, and the load
    path already prints a traceback under it; this gives turn-time errors the same
    (gh #153). A value the user set themselves is left alone, and ours is removed after
    the turn so nothing leaks into the rest of the process.
    """
    if not enabled or os.environ.get(_DEBUG_ENV):
        yield
        return
    os.environ[_DEBUG_ENV] = "1"
    try:
        yield
    finally:
        os.environ.pop(_DEBUG_ENV, None)


async def run_single_turn_agui(
    agent,
    message: Optional[str],
    thread_id: str,
    interactive: bool = True,
    verbose: bool = False,
) -> tuple[float, bool]:
    """Stream a turn through the in-process AG-UI adapter. Returns
    ``(elapsed_seconds, had_error)`` — ``had_error`` is True if any frame reported
    ``status == "error"``, so a single-shot caller can exit non-zero (gh #47).
    adapter, rendering with the same ``print_chunk``. Text + tool calls/results
    reach parity with the default path (and tool *results* are also shown).

    Interrupts are fully supported (ADR 0002 gate 2, resolved): an interrupt is
    displayed, the decision is collected, and the turn resumes through core's resume
    wire (``RunAgentInput.resume[]`` on ag-ui-langgraph 0.0.43+, so no deprecation /
    JSON-parse warning is logged — gh #126, #137), including the ``--no-interactive``
    auto-approve behavior.

    Under ``verbose`` (``-v``) the turn runs with ``LANGSTAGE_DEBUG`` enabled, so an
    exception inside a node/tool arrives with its traceback on the error frame and
    ``print_chunk`` shows it (gh #153).
    """
    start_time = time.time()
    _ask_approvals.waited = 0.0

    def elapsed() -> float:
        return time.time() - start_time - _ask_approvals.waited

    if message is None:
        # Opening a paused session with no message (`-c` / `--resume` in a terminal):
        # show the pending approval now and finish the paused turn, sending nothing
        # new. Nothing pending: nothing to run (gh #244).
        if not await _pending_interrupt(agent, thread_id):
            return 0.0, False
        _status(
            f"{YELLOW}⏺ This session is paused at an approval from its previous turn; "
            f"answer it to finish that turn.{RESET}"
        )
        # A message sent to a paused thread is not delivered (core drops it and raises
        # the interrupt again), so the empty one below only brings the approval back.
        had_error, _, _, _ = await _stream_turn(agent, "", thread_id, interactive, verbose)
        return elapsed(), had_error
    # A session left paused at an approval (exit 2) re-raises that interrupt when a new
    # message arrives, and the message is dropped. Resolve the pending approval the way
    # this run resolves any approval, then send the message (gh #191).
    if await _pending_interrupt(agent, thread_id):
        if interactive:
            note = "answer it first, then your message is sent."
        else:
            note = "auto-approving it first (--no-interactive), then your message is sent."
        _status(
            f"{YELLOW}⏺ This session is paused at an approval from its previous turn; {note}{RESET}"
        )
        try:
            had_error, produced, saw_interrupt, tool_results = await _stream_turn(
                agent, message, thread_id, interactive, verbose
            )
        except SystemExit:
            _status(f"{DIM}⏺ Your message was not sent; the session is still paused.{RESET}")
            raise
        if saw_interrupt:  # the pass only answered the old approval
            if produced:
                print()  # the previous turn's reply ends; the new message's begins
            more_error, more_produced, _, tool_results = await _stream_turn(
                agent, message, thread_id, interactive, verbose
            )
            had_error = had_error or more_error
            # Quiet mode: the first pass's reply already reached stdout, so the run
            # as a whole printed something even if the new message's turn did not.
            produced = more_produced or (_QUIET and produced)
    else:
        had_error, produced, _, tool_results = await _stream_turn(
            agent, message, thread_id, interactive, verbose
        )
    if _QUIET and not had_error and not produced:
        # Nothing reached stdout. A turn that ends on a tool result (a
        # `return_direct` tool) has its answer in that result: print it (gh #204).
        produced = await _print_final_tool_results(agent, thread_id, tool_results)
    if not had_error and not produced:
        had_error = not await _render_empty_turn(agent, thread_id)
    return elapsed(), had_error


async def _pending_interrupt(agent: Any, thread_id: str) -> bool:
    """Whether the thread is paused on an ``interrupt()`` its last turn raised."""
    graph = getattr(agent, "graph", None)
    if not thread_id or graph is None or not hasattr(graph, "aget_state"):
        return False
    try:
        state = await graph.aget_state({"configurable": {"thread_id": thread_id}})
    except Exception:  # noqa: BLE001 - no checkpointer / no state: nothing is pending
        return False
    if getattr(state, "interrupts", None):
        return True
    return any(getattr(task, "interrupts", None) for task in getattr(state, "tasks", ()) or ())


async def _pending_interrupt_value(
    agent: Any, thread_id: str, interrupt_id: Optional[str] = None
) -> Tuple[bool, Any]:
    """``(True, value)`` for the thread's pending interrupt, else ``(False, None)``.

    This is the value core's resume path checks a decision against, before the
    frame normalizes it for display (gh #209). When several are pending (parallel
    branches), ``interrupt_id`` says which one is meant (gh #248).
    """
    graph = getattr(agent, "graph", None)
    if not thread_id or graph is None or not hasattr(graph, "aget_state"):
        return False, None
    try:
        state = await graph.aget_state({"configurable": {"thread_id": thread_id}})
    except Exception:  # noqa: BLE001 - no checkpointer / no state: nothing to read
        return False, None
    tasks = getattr(state, "tasks", None) or ()
    pending = [i for t in tasks for i in (getattr(t, "interrupts", None) or ())]
    if len(pending) > 1:
        pending = [i for i in pending if interrupt_id and getattr(i, "id", None) == interrupt_id]
    if len(pending) != 1:
        return False, None
    return True, getattr(pending[0], "value", None)


def _approval_shape(approval: Dict[str, Any]) -> Tuple[int, bool]:
    """``(number of pending actions, is it a generic interrupt())`` for one approval."""
    requests = approval.get("action_requests") or []
    return len(requests) or 1, _is_generic_interrupt(requests)


def _resume_with(approvals: List[Dict[str, Any]], answers: List[Any]) -> Any:
    """The resume payload: the one answer, or each answer under its approval's id.

    LangGraph takes several answers as ``{interrupt_id: answer}`` (gh #248). Typed text
    is encoded here, because core decodes each string in the map as it does a lone one
    (gh #206).
    """
    from langstage_cli.agui_stream import text_resume

    if len(approvals) == 1:
        return answers[0]
    return {a.get("interrupt_id"): text_resume(answer) for a, answer in zip(approvals, answers)}


def _ask_approvals(approvals: List[Dict[str, Any]]) -> Any:
    """Ask every pending approval in turn and return the payload that answers them all.

    Parallel branches can each pause for one. LangGraph resumes them together, so
    nothing is sent until the last is answered; leaving a menu leaves them all pending.
    """
    asked = time.time()
    answers = []
    for i, approval in enumerate(approvals, 1):
        num_actions, generic = _approval_shape(approval)
        if len(approvals) > 1:
            print(f"\n{YELLOW}Approval {i} of {len(approvals)}{RESET}")
            for request in approval.get("action_requests") or []:
                label, preview = format_interrupt_request(request)
                safe_print(f"  {DIM}{label}{RESET}")
                _print_approval_preview(preview)
        answers.append(handle_interrupt_input(num_actions, is_generic=generic, interrupt=approval))
    _ask_approvals.waited += time.time() - asked
    return _resume_with(approvals, answers)


#: Seconds this turn spent waiting for the user, which its response time leaves out.
_ask_approvals.waited = 0.0


def _auto_answers(approvals: List[Dict[str, Any]]) -> Any:
    """The ``--no-interactive`` answer to every pending approval, or exit 2."""
    shapes = [_approval_shape(approval) for approval in approvals]
    for approval, (num_actions, generic) in zip(approvals, shapes):
        # --no-interactive can only approve. An action that doesn't allow approve
        # would refuse the decision and error the turn, so stop paused instead and
        # say why (gh #197).
        if not generic and not _all_actions_allow("approve", num_actions, approval):
            _end_reply_line()
            print(
                "Error: approval required, but the pending action does not allow "
                f"approve (allowed: {', '.join(_allowed_verbs(approval, 0))}).\n"
                "Answer it in an interactive session.",
                file=sys.stderr,
            )
            sys.exit(EXIT_PAUSED)
    if any(generic for _, generic in shapes):
        # A generic interrupt() (gh #99): there is no action to "approve", and resuming
        # with a {"decisions": [...]} envelope would hand the agent an approval it never
        # asked for (`Hello, {'decisions': [...]}!`). Nobody can supply the requested
        # value non-interactively, so resume with an empty value, one the agent could
        # plausibly have received: that keeps the "run to completion" contract.
        _status(
            f"{DIM}Auto-resuming generic interrupt with an empty value (--no-interactive){RESET}"
        )
    actions = sum(num_actions for num_actions, generic in shapes if not generic)
    if actions:
        # Auto-approve and resume so the agent runs to completion (gh #32).
        _status(f"{DIM}Auto-approving {actions} pending action(s) (--no-interactive){RESET}")
    return _resume_with(
        approvals,
        [
            "" if generic else decisions_resume([{"type": "approve"} for _ in range(num_actions)])
            for num_actions, generic in shapes
        ],
    )


# The prefix of the error core raises when it refuses a decision before resuming
# (``langstage_core.resume.InvalidDecisionError``): nothing was sent, and the same
# approval is still pending (core gh #227).
_REFUSED_DECISION = "InvalidDecisionError:"


async def _stream_turn(
    agent: Any, message: str, thread_id: str, interactive: bool, verbose: bool
) -> tuple[bool, bool, bool]:
    """One message through the adapter, answering interrupts until the run ends.

    Returns ``(had_error, produced, saw_interrupt, tool_results)``.

    ``produced`` is whether the turn showed the user anything. In a terminal that is
    any text, reasoning, tool frame or interrupt (gh #120). In quiet mode only reply
    text reaches stdout, so only reply text counts: tool frames, reasoning and the
    approval banner are all dropped there, and counting them let a turn print nothing
    and exit 0 (gh #204).

    ``tool_results`` is the text of the tool results the turn ended on: those that
    arrived after the last reply text and the last tool call. A `return_direct` tool
    leaves its answer there, with no assistant text after it.
    """
    from langstage_cli.agui_stream import agui_stream_updates

    print_chunk._streaming_text = False  # fresh marker state per turn (gh #34)
    print_chunk._streaming_reasoning = False
    _md_stream.reset()
    had_error = False
    produced = False  # see the docstring: what counts depends on quiet mode
    saw_interrupt = False
    tool_results: List[str] = []  # results since the last reply text / tool call
    resume = None  # first pass sends the message; later passes carry the decision

    pending_prompt = None  # the last approvals asked, to ask again if refused (gh #209)

    while True:
        approvals: List[Dict[str, Any]] = []  # several when parallel branches pause (gh #248)
        refused_decision = False
        started = last_text = time.time()
        # No spinner in quiet mode — its \r animation is terminal-only chrome that
        # would corrupt a piped reply. (gh #53)
        spinner = None if _QUIET else Spinner("Thinking")
        if spinner:
            spinner.start()
        try:
            with _debug_tracebacks(verbose):
                async for chunk in agui_stream_updates(agent, message, thread_id, resume=resume):
                    if "progress" in chunk:
                        # Not the reply, so a pipe never sees it.
                        if spinner:
                            spinner = _show_progress(chunk, spinner, verbose, started, last_text)
                        continue
                    if spinner:
                        spinner.stop()
                    if chunk.get("chunk") or chunk.get("reasoning"):
                        last_text = time.time()
                    if (
                        resume is not None
                        and interactive
                        and pending_prompt is not None
                        and chunk.get("status") == "error"
                        and str(chunk.get("error", "")).startswith(_REFUSED_DECISION)
                    ):
                        # Core refused the answer before resuming, so nothing was sent
                        # and the approval is still pending. Say so in place and ask it
                        # again, rather than failing the turn and dropping the user at
                        # the main prompt with the approval unanswered (gh #209).
                        refused = str(chunk["error"])[len(_REFUSED_DECISION) :].strip()
                        print(f"{RED}⏺ {_escape_controls(refused)}{RESET}")
                        refused_decision = True
                        continue
                    print_chunk(chunk, verbose=verbose)
                    if chunk.get("status") == "error":
                        had_error = True
                    if _QUIET:
                        if chunk.get("chunk"):
                            produced = True
                    elif chunk.get("status") == "interrupt" or any(
                        chunk.get(k) for k in _CONTENT_KEYS
                    ):
                        produced = True
                    if chunk.get("chunk") or chunk.get("tool_calls"):
                        tool_results = []  # the agent went on: those weren't the answer
                    elif "tool_result" in chunk:
                        tool_results.append(_tool_result_text(chunk.get("tool_result")))
                    if chunk.get("status") == "interrupt":
                        saw_interrupt = True
                        approvals.append(chunk.get("interrupt") or {})
        finally:
            if spinner:
                spinner.stop()
            _flush_markdown()  # a stream that ends without `complete` keeps no held text

        if refused_decision and not approvals:
            resume = _ask_approvals(pending_prompt)
        elif approvals and interactive:
            # Check a custom decision against the value core will check it against,
            # not the frame's display copy (gh #209).
            for i, approval in enumerate(approvals):
                found, value = await _pending_interrupt_value(
                    agent, thread_id, approval.get("interrupt_id")
                )
                if found:
                    approvals[i] = {**approval, _PENDING_VALUE: value}
            pending_prompt = approvals
            resume = _ask_approvals(approvals)
        elif approvals:
            resume = _auto_answers(approvals)
        else:
            break

    return had_error, produced, saw_interrupt, tool_results


# Chunk keys that carry turn output a user sees in a terminal (text, reasoning, tool
# frames). Quiet mode prints only the text, so there only "chunk" counts (gh #204).
_CONTENT_KEYS = ("chunk", "reasoning", "tool_calls", "tool_result", "extraction")


def _tool_result_text(result: Any) -> str:
    """A tool result as the text a script should capture."""
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    if isinstance(result, (dict, list)):
        try:
            return json.dumps(result, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(result)
    return str(result)


async def _ends_on_assistant_message(agent: Any, thread_id: str) -> bool:
    """Whether the thread's last message is the assistant's (so not a tool result).

    Frames can't tell a `return_direct` turn from one where the model read the tool
    result and then wrote an empty message: both stream a tool call, its result and
    nothing else. The saved state can. ``False`` when there is no readable state.
    """
    graph = getattr(agent, "graph", None)
    if not thread_id or graph is None or not hasattr(graph, "aget_state"):
        return False
    try:
        state = await graph.aget_state({"configurable": {"thread_id": thread_id}})
    except Exception:  # noqa: BLE001 - no checkpointer / no state: go by the frames
        return False
    values = getattr(state, "values", None)
    messages = values.get("messages") if isinstance(values, dict) else None
    if not isinstance(messages, (list, tuple)) or not messages:
        return False
    last = messages[-1]
    if isinstance(last, dict):
        kind = last.get("type") or last.get("role")
    else:
        kind = getattr(last, "type", None)
    return kind in ("ai", "assistant", "AIMessageChunk")


async def _print_final_tool_results(agent: Any, thread_id: str, results: List[str]) -> bool:
    """Quiet mode: print the tool results a turn ended on as its reply (gh #204).

    A `return_direct` tool's result *is* the agent's answer, and no assistant text
    follows it. Quiet mode dropped it as tool chatter, so ``answer=$(langstage-cli …)``
    captured an empty string with exit 0. Each result the turn ended on is printed
    as-is, one per line when several tools ran in the last step, the way two messages
    in one turn are separated. Returns ``False``, printing nothing, when there is no
    result text or the model had the last word and left it empty: that turn produced
    nothing, and the caller reports it.
    """
    texts = [text for text in results if text]
    if not texts or await _ends_on_assistant_message(agent, thread_id):
        return False
    safe_write("\n".join(texts), flush=True)
    return True


async def _render_empty_turn(agent: Any, thread_id: str) -> bool:
    """A turn completed with no message: show the graph's final state, or fail clearly.

    The CLI renders the ``messages`` channel, so a graph whose state has other keys
    (``{"query", "answer"}``) produced a blank turn with exit 0 and no diagnostic, while
    ``--verify`` failed the same turn (gh #120). Print the state's non-``messages``
    values instead, with a note on stderr saying why. With nothing to show, report the
    empty turn and return ``False`` so a single-shot run exits 1, as ``--verify`` does.
    """
    values: Dict[str, Any] = {}
    graph = getattr(agent, "graph", None)
    if graph is not None and hasattr(graph, "aget_state"):
        try:
            state = await graph.aget_state({"configurable": {"thread_id": thread_id}})
            raw = getattr(state, "values", None)
            if isinstance(raw, dict):
                values = {k: v for k, v in raw.items() if k != "messages"}
        except Exception:  # noqa: BLE001 - no state to show: fall through to the error
            values = {}
    if values:
        print(
            'note: the agent produced no message (langstage-cli renders the "messages" '
            "channel); showing the graph's final state instead.",
            file=sys.stderr,
        )
        safe_print(json.dumps(values, indent=2, default=str, ensure_ascii=False))
        return True
    _status(
        f"{RED}⏺ Error: the turn produced no output (0 chars): the graph wrote no "
        f"assistant message.{RESET}"
    )
    _status(
        f'{DIM}langstage-cli renders the "messages" channel; make sure the graph '
        f"writes to a messages-keyed state.{RESET}"
    )
    return False


def _verify_target(graph: Any, toml_configurable: Any) -> Any:
    """What ``--verify`` hands core's ``verify``: the graph a run would drive.

    A run forwards the ``[configurable]`` table (minus ``thread_id``, which is per
    run) to the graph through ``build_session_agent`` (gh #57). ``--verify`` used to
    pass the bare graph, so an agent reading ``config["configurable"][...]`` ran fine
    and failed the CI gate with a ``KeyError`` (gh #202). With keys to forward, build
    the agent the same way a run does. The probe still uses its own fresh thread, so a
    pinned ``thread_id`` is dropped. If the build fails (a wrong-type export), return
    the bare graph so core turns it into its usual clean ``ok=False`` verdict.
    """
    configurable = dict(toml_configurable) if isinstance(toml_configurable, dict) else {}
    configurable.pop("thread_id", None)
    if not configurable:
        return graph
    from langstage_cli.agui_stream import build_session_agent

    try:
        return build_session_agent(graph, config={"configurable": configurable})
    except Exception:  # noqa: BLE001 - let core report the bad agent
        return graph


def _empty_turn_state_keys(graph: Any, thread_id: str, result: Any) -> List[str]:
    """The non-``messages`` state keys behind a ``--verify`` "no content" failure.

    Core's verdict fails a turn that completed cleanly with no content, which is right
    for surfaces that only show messages. The CLI also shows a graph's final state
    when there's no message (``_render_empty_turn``, gh #120), so a single-shot run
    passed a ``{"query", "answer"}`` graph that ``--verify`` failed (gh #200). Return
    the keys that run would show, or ``[]`` when the failure is anything else (an
    error, no completion) or there is no state, so both paths give one verdict.
    """
    if result.saw_error or not result.saw_complete or result.content_chars:
        return []
    try:
        state = graph.get_state({"configurable": {"thread_id": thread_id}})
    except Exception:  # noqa: BLE001 - no readable state: keep core's verdict
        return []
    raw = getattr(state, "values", None)
    if not isinstance(raw, dict):
        return []
    return [k for k in raw if k != "messages"]


class _DaemonThreadPool(concurrent.futures.ThreadPoolExecutor):
    """The turn loop's default executor: daemon worker threads nothing waits for (gh #192).

    LangGraph runs sync nodes and tools on the loop's default executor. A stock
    ``ThreadPoolExecutor`` is joined twice when Ctrl-C ends a turn: ``asyncio.run``
    shuts the default executor down and waits, and the interpreter joins every pool
    thread at exit. A cancelled future can't stop a thread, so a hung ``def`` tool kept
    the process alive after ``Goodbye!``/``Aborted!``. These threads are daemons and
    ``shutdown`` never joins them, so an abandoned call dies with the process. It
    subclasses ``ThreadPoolExecutor`` only because ``set_default_executor`` requires one;
    ``submit`` and ``shutdown`` replace the base pool, whose threads are never started.
    """

    def __init__(self) -> None:
        super().__init__(thread_name_prefix="langstage-cli-turn")
        self._jobs: "queue.SimpleQueue[Any]" = queue.SimpleQueue()
        self._idle = threading.Semaphore(0)
        self._workers = 0
        self._lock = threading.Lock()
        self._shutdown = False
        self.busy = 0  # calls running now; a cancelled turn can leave some (gh #229)

    def submit(self, fn, /, *args, **kwargs):  # type: ignore[override]
        with self._lock:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            future: concurrent.futures.Future = concurrent.futures.Future()
            self._jobs.put((future, fn, args, kwargs))
            if not self._idle.acquire(blocking=False):
                self._workers += 1
                threading.Thread(target=self._work, name="langstage-cli-turn", daemon=True).start()
        return future

    def _work(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            future, fn, args, kwargs = job
            if future.set_running_or_notify_cancel():
                with self._lock:
                    self.busy += 1
                try:
                    result, error = fn(*args, **kwargs), None
                except BaseException as exc:  # noqa: BLE001 - delivered to the awaiting task
                    result, error = None, exc
                with self._lock:
                    self.busy -= 1
                if error is not None:
                    future.set_exception(error)
                else:
                    future.set_result(result)
                del result, error
            del job, future, fn, args, kwargs
            self._idle.release()

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        # Never joins (see the class docstring). Idle workers exit on their sentinel; a
        # worker still inside a call finishes it, or dies with the process.
        with self._lock:
            if self._shutdown:
                return
            self._shutdown = True
            for _ in range(self._workers):
                self._jobs.put(None)


_turn_runners = threading.local()


def _turn_runner() -> "asyncio.Runner":
    """The session's ``asyncio.Runner``: one loop, reused by every turn (gh #223).

    A runner per turn, closed afterwards, broke every other REPL turn for agents on
    ``ChatOpenAI`` with "RuntimeError: Event loop is closed": the OpenAI SDK's cached
    async client keeps pooled connections bound to the loop that opened them, so the
    next turn tripped over the closed loop. The loop's default executor is the
    abandonable ``_DaemonThreadPool`` (gh #192). The runner is closed at exit.
    """
    runner = getattr(_turn_runners, "runner", None)
    if runner is None:
        runner = asyncio.Runner()
        pool = _DaemonThreadPool()
        runner.get_loop().set_default_executor(pool)
        _turn_runners.runner = runner
        _turn_runners.pool = pool
        atexit.register(_close_turn_runner, runner)
    return runner


def _close_turn_runner(runner: "asyncio.Runner") -> None:
    try:
        runner.close()
    except Exception:  # noqa: BLE001 - best-effort teardown at exit
        pass


class TurnCancelled(KeyboardInterrupt):
    """Ctrl-C stopped a turn, and the turn finished unwinding (gh #229).

    The REPL returns to its prompt on this. It is still a ``KeyboardInterrupt``, so a
    single-shot run aborts on it as before. A second press while the turn is unwinding
    raises a plain ``KeyboardInterrupt``, which leaves the REPL too.
    """


def _run_turn(coro: Any) -> Any:
    """Run one turn on the session's loop, whose sync work can be abandoned (gh #192).

    Ctrl-C handling is ``Runner.run``'s own (a cancel, then ``KeyboardInterrupt``), as
    with ``asyncio.run``. Tasks the turn left behind are cancelled when it ends, as
    ``asyncio.run`` would, but the loop stays open for the next turn (gh #223).
    Raises :class:`TurnCancelled` when the cancelled turn unwound (gh #229).
    """
    runner = _turn_runner()
    unwound = False

    async def turn() -> Any:
        nonlocal unwound
        try:
            return await coro
        finally:
            unwound = True

    try:
        return runner.run(turn())
    except KeyboardInterrupt:
        if unwound:
            raise TurnCancelled from None
        raise
    finally:
        _cancel_leftover_tasks(runner.get_loop())


def _cancel_leftover_tasks(loop: "asyncio.AbstractEventLoop") -> None:
    pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
    if not pending:
        return
    for task in pending:
        task.cancel()
    try:
        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
    except BaseException:  # noqa: BLE001 - best-effort teardown, like asyncio.run's
        pass


# How long a cancelled turn's last saves may take before the store closes anyway.
_SAVE_GRACE_S = 5.0


async def _finish_saves() -> None:
    """Let a cancelled turn's checkpoint saves land before its store is closed (gh #229).

    LangGraph saves each step in background tasks and doesn't cancel them with the run.
    Closing the database under them lost the step, and with it the message the user had
    just stopped: the next turn's agent never saw it.
    """
    current = asyncio.current_task()
    tasks = [t for t in asyncio.all_tasks() if t is not current]
    if tasks:
        await asyncio.wait(tasks, timeout=_SAVE_GRACE_S)


async def _run_turn_persistent(
    graph: Any,
    sqlite_path: Path,
    message: Optional[str],
    thread_id: str,
    interactive: bool,
    verbose: bool,
    *,
    name: str,
    session_config: Any,
) -> tuple[float, bool]:
    """Run ONE turn with a durable per-workspace SQLite checkpointer (gh #102).

    The AG-UI streaming path is async-only, and langgraph's SYNC ``SqliteSaver`` raises
    ``NotImplementedError`` for the async checkpointer methods the graph invokes — so the
    durable saver here is the async-native ``AsyncSqliteSaver`` over the same SQLite file
    (see the PR notes). Its aiosqlite connection is bound to the event loop it is opened
    in and cannot cross loops, and the CLI runs each turn in its own ``asyncio.run``; so
    the saver is opened and closed WITHIN this turn's loop, and the AG-UI agent is rebuilt
    here so it wraps the graph with this turn's live checkpointer. Persistence is durable
    regardless — the SQLite FILE is the store, keyed by ``thread_id`` — so reopening per
    turn reads back every prior turn's state. The ``async with`` guarantees a clean
    open/close even on Ctrl-C, so state is never corrupted.
    """
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    from langstage_cli.agui_stream import build_session_agent

    async with AsyncSqliteSaver.from_conn_string(str(sqlite_path)) as saver:
        # Bind the durable saver to a COPY of the graph (never the caller's object — a
        # closed saver left on a cached module graph broke the next in-process run). A
        # wrong-type object (None / a dict) comes back untouched, so build_session_agent
        # -> build_agent raises its clean, actionable TypeError (gh #117).
        graph = _with_checkpointer(graph, saver)
        agent = build_session_agent(graph, name=name, config=session_config)
        try:
            return await run_single_turn_agui(agent, message, thread_id, interactive, verbose)
        except asyncio.CancelledError:
            await _finish_saves()
            raise


def _print_turn_cancelled() -> None:
    """Say the turn was stopped, and whether a sync call it started is still going."""
    print(f"\n{YELLOW}⏹ Turn cancelled{RESET}")
    pool = getattr(_turn_runners, "pool", None)
    if pool is not None and pool.busy:
        # Python can't stop a thread, so a plain `def` tool runs on (gh #192).
        print(
            f"{DIM}  A tool it started can't be interrupted and is still running in the "
            f"background; its result is ignored.{RESET}"
        )
    print()


# How long the second Ctrl-C at the prompt has to follow the first to exit (gh #229).
_EXIT_PRESS_WINDOW_S = 2.0


def run_conversation_loop(
    graph,
    config: Dict[str, Any],
    agent_name: str = "Agent",
    agent_description: Optional[str] = None,
    interactive: bool = True,
    verbose: bool = False,
    stream_mode: str = "updates",
    initial_message: Optional[str] = None,
    single_shot: bool = False,
    persist_sqlite_path: Optional[Path] = None,
    on_turn: Optional[Any] = None,
    resume_agent_flag: str = "",
):
    """
    Run a continuous conversation loop with the LangGraph agent.
    Styled after Claude Code / nanocode.

    If single_shot is True and initial_message is provided, exit after processing.
    """
    # Set up tab completion for slash commands
    setup_readline_completion()

    # Header + welcome are interactive chrome; a scriptable single-shot run omits
    # them so the pipe gets only the reply. (gh #53)
    if not _QUIET:
        # Print box-drawn header with agent name and description
        print_header_box(agent_name, os.getcwd(), agent_description)

        # Print welcome message with tips
        print_welcome()

    # Create command context (mutable dict that commands can modify)
    command_context = {
        "graph": graph,
        "config": config,
        "agent_name": agent_name,
        "interactive": interactive,
        "verbose": verbose,
        "stream_mode": stream_mode,
    }

    # Build the in-process AG-UI agent ONCE per session (checkpointer attached by
    # the core bridge) so multi-turn memory persists. Since langstage-core 1.0 the
    # AG-UI adapter is the only streaming path.
    configurable: Dict[str, Any] = {}
    if isinstance(config, dict):
        configurable = dict(config.get("configurable", {}))
    from langstage_cli.agui_stream import build_session_agent

    # Forward the resolved `[configurable]` table (minus thread_id, which the
    # adapter sets per-run) to the graph, so keys beyond thread_id — the documented
    # way to parameterize an agent — actually reach it instead of being silently
    # dropped while /config advertises them. (gh #57)
    configurable.pop("thread_id", None)
    session_config = {"configurable": configurable} if configurable else None

    # When persisting (gh #102) the durable AsyncSqliteSaver must be opened inside each
    # turn's own event loop (its aiosqlite connection can't cross loops), so the agent is
    # (re)built per turn there — skip the once-per-session build below. Otherwise build it
    # once, as before, so the in-memory checkpointer's within-session memory persists.
    agui_agent = None
    if persist_sqlite_path is None:
        try:
            agui_agent = build_session_agent(graph, name=agent_name, config=session_config)
        except RuntimeError as e:
            _status(f"{RED}⏺ {e}{RESET}")
            return

    def run_one(msg: Optional[str]) -> tuple:
        """Run one turn, persisting to the durable store when configured.

        ``msg=None`` sends no message: it only answers an approval the session was left
        paused at, and does nothing when there is none (gh #244).
        """
        # Read the thread id per turn, not once at startup: /clear and /reset mint a new
        # one in the config, and the next turn must run on it (gh #139).
        thread_id = ""
        if isinstance(config, dict):
            thread_id = config.get("configurable", {}).get("thread_id", "") or ""
        if on_turn is not None and msg is not None:
            # Index the session (created on its first turn, gh #150), bump its recency and
            # first-message snippet.
            on_turn(msg, thread_id)
        try:
            if persist_sqlite_path is not None:
                return _run_turn(
                    _run_turn_persistent(
                        graph,
                        persist_sqlite_path,
                        msg,
                        thread_id,
                        interactive,
                        verbose,
                        name=agent_name,
                        session_config=session_config,
                    )
                )
            return _run_turn(run_single_turn_agui(agui_agent, msg, thread_id, interactive, verbose))
        except SystemExit as e:
            # Leaving an approval ends the run paused (exit 2); say so and how to pick
            # it up, instead of exiting silently or with a bare `Goodbye!` (gh #234).
            if e.code == EXIT_PAUSED:
                _paused_hint(thread_id, persist_sqlite_path is not None, resume_agent_flag)
            raise

    # Process initial message if provided
    if initial_message is not None:
        if not _QUIET:
            print(f"\n{BOLD}{BRIGHT_BLUE}You{RESET}")
            print(f"{initial_message}")
            print()

        duration, had_error = run_one(initial_message)
        if _QUIET:
            # Only the reply reached stdout (streamed with end=""); cap it with a
            # single newline so the piped output ends cleanly. No timing line. (gh #53)
            print()
        else:
            print_timing(duration, verbose)
            print()

        # Exit after single-shot execution. Propagate the turn's error status so
        # main() can exit non-zero — a single-shot/piped caller must be able to tell
        # a failed run from a success (gh #47).
        if single_shot:
            return had_error

    # A resumed session left paused at an approval (`-c` / `--resume`, the command the
    # paused hint prints): ask it now, before the first prompt. Otherwise the prompt was
    # blank and the approval came back only with the next message, which then ran as
    # an extra turn (gh #244).
    if initial_message is None and interactive and not _QUIET:
        try:
            duration, _ = run_one(None)
        except TurnCancelled:
            _print_turn_cancelled()
            duration = 0.0
        except SystemExit as e:
            if e.code != EXIT_PAUSED:
                print_goodbye()
            raise
        if duration:
            print_timing(duration, verbose)
            print()

    # Main conversation loop.
    #
    # Piped stdin no longer reaches this loop: main() reads it whole as one single-shot
    # message (gh #127). When _QUIET is set (-q, or a non-TTY stdout) every decorative
    # element is still suppressed: the `····` separators, the `❯` prompt (input() with
    # no prompt, so no glyph and no bracketed-paste bytes), the `Nms` timing line, and
    # the `Goodbye!` (gh #93). A real TTY session has _QUIET == False, so all of it
    # renders unchanged.
    #
    # Ctrl-C stops a running turn and comes back here. At the prompt it takes two presses
    # to exit, so an impatient second press meant for the turn doesn't end the session
    # (gh #229). Quiet mode is for scripts: one press still ends it.
    exit_press = float("-inf")
    while True:
        try:
            if not _QUIET:
                print(separator("dots"))
            user_input, multiline = read_user_message("" if _QUIET else make_prompt())

            if not user_input:
                continue

            # Check if it's a slash command. A pasted or """ message is text, even
            # when a line in it starts with "/" or "!" (gh #232).
            if multiline:
                cmd_name, cmd_args = None, user_input
            else:
                cmd_name, cmd_args = command_registry.parse_input(user_input)

            if cmd_name is not None:
                # It's a slash command
                cmd = command_registry.get(cmd_name)
                if cmd:
                    result = cmd.execute(cmd_args, command_context)
                    # Update local vars from context (commands may modify these)
                    verbose = command_context.get("verbose", verbose)
                    if result == "exit":
                        break
                else:
                    # Show suggestions for unknown commands
                    suggestions = get_command_suggestions(cmd_name)
                    print(f"{YELLOW}Unknown command: /{cmd_name}{RESET}")
                    if suggestions:
                        suggestion_str = ", ".join([f"/{s}" for s in suggestions[:3]])
                        print(f"{DIM}Did you mean: {suggestion_str}?{RESET}")
                    else:
                        print(f"{DIM}Type /help to see available commands{RESET}")
                continue

            # Handle bang commands (!) - execute bash directly
            if not multiline and user_input.startswith("!"):
                bash_cmd = user_input[1:].strip()
                if bash_cmd:
                    print()
                    try:
                        result = subprocess.run(
                            bash_cmd,
                            shell=True,
                            capture_output=True,
                            text=True,
                        )
                        if result.stdout:
                            print(result.stdout, end="")
                        if result.stderr:
                            print(f"{RED}{result.stderr}{RESET}", end="")
                        if result.returncode != 0:
                            print(f"{DIM}Exit code: {result.returncode}{RESET}")
                    except Exception as e:
                        print(f"{RED}Error executing command: {e}{RESET}")
                continue

            # Handle "exit" as a special case (without slash)
            if not multiline and user_input.lower() == "exit":
                break

            if not _QUIET:
                print()  # Space before response

            # Run the agent (AG-UI is the only streaming path since langstage-core 1.0).
            # Leaving at the approval menu (Exit or Ctrl-C) raises SystemExit(2): the
            # session ends paused, and it ends with the same `Goodbye!` as /quit
            # instead of vanishing mid-menu (gh #174).
            try:
                duration, _ = run_one(user_input)
            except TurnCancelled:
                if _QUIET:
                    raise
                _print_turn_cancelled()
                continue
            except KeyboardInterrupt:  # a second press while the turn was stopping
                break
            except SystemExit as e:
                # Paused at an approval: the hint above replaces `Goodbye!` (gh #234).
                if not _QUIET and e.code != EXIT_PAUSED:
                    print_goodbye()
                raise
            if _QUIET:
                # Scriptable path (gh #93): cap the streamed reply with a single
                # newline and emit no `Nms` timing line — exactly what the quiet
                # MESSAGE-arg single-shot path does, so a piped one-liner produces
                # byte-identical output whether the message is an arg or on stdin.
                print()
            else:
                print_timing(duration, verbose)
                print()

        except EOFError:
            break
        except KeyboardInterrupt:
            now = time.monotonic()
            if _QUIET or now - exit_press < _EXIT_PRESS_WINDOW_S:
                break
            exit_press = now
            print(f"\n{DIM}Press Ctrl+C again to exit{RESET}")
        except Exception as err:
            print(f"\n{RED}✗ Error: {err}{RESET}\n")

    # Print goodbye message (interactive chrome — omitted on the scriptable/quiet
    # path so a piped consumer never sees a trailing `Goodbye!`, gh #93).
    if not _QUIET:
        print_goodbye()


# The README's stdlib StateGraph example — needs only langgraph (a base dependency),
# so `langstage-cli init` scaffolds a graph that runs keyless with zero extra installs.
# This is the BYO-graph analogue of --demo: a real, user-OWNED graph the adopter edits,
# not a bundled runner. (gh #104)
_INIT_AGENT_PY = """\
# my_agent.py — a minimal LangGraph agent, runnable keyless (needs only langgraph,
# a base dependency of langstage-cli). Edit `respond` to build your own agent, or
# swap the node for a model call (see the langstage-cli README).
from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import MessagesState
from langchain_core.messages import AIMessage


def respond(state):
    last = state["messages"][-1].content
    return {"messages": [AIMessage(content=f"You said: {last}")]}


g = StateGraph(MessagesState)
g.add_node("respond", respond)
g.add_edge(START, "respond")
g.add_edge("respond", END)
graph = g.compile()
"""

_INIT_TOML = """\
# Written by `langstage-cli init`. Points the CLI at your agent so a bare
# `langstage-cli "Hello!"` runs it — no -a needed.
[agent]
spec = "my_agent.py:graph"
"""


def _read_prompt_file(path: str) -> str:
    """Read a ``-f`` prompt file: UTF-8 (a BOM is dropped), else the locale's legacy
    encoding, else cp1252.

    Windows editors still save "ANSI" (cp1252) by default, and a hardcoded UTF-8 read
    failed the run on the first accented character (gh #144). Bytes the last fallback
    can't decode are replaced rather than fatal, as the CLI already does for its output.
    Line endings are normalized to ``\\n``, as a text-mode read would.
    """
    import codecs
    import locale

    data = Path(path).read_bytes()
    text: Optional[str] = None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        legacy = locale.getpreferredencoding(False) or ""
        try:
            if legacy and codecs.lookup(legacy).name not in ("utf-8", "cp1252"):
                text = data.decode(legacy)
        except (LookupError, UnicodeDecodeError):
            pass
    if text is None:
        text = data.decode("cp1252", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


_INIT_AGENT_FILENAME = "my_agent.py"
_INIT_TOML_FILENAME = "langstage.toml"


def scaffold_init(target_dir: Path, force: bool = False) -> int:
    """Scaffold a runnable starter agent + ``langstage.toml`` into ``target_dir`` (gh #104).

    Writes ``my_agent.py`` (the README's keyless stdlib example) and a ``langstage.toml``
    wired to it, so the very next ``langstage-cli "Hello!"`` runs the user's OWN graph
    with no ``-a`` and no hand-editing — the missing rung between ``--demo`` ("see it
    work") and "run my own graph". Refuses to clobber an existing file unless ``force``
    (never silently overwrites a user's agent), printing exactly what it did. Returns a
    process exit code: 0 on success, 1 if it refused because a file already exists.
    """
    agent_path = target_dir / _INIT_AGENT_FILENAME
    toml_path = target_dir / _INIT_TOML_FILENAME

    if not force:
        existing = [p.name for p in (agent_path, toml_path) if p.exists()]
        if existing:
            _status(f"{RED}⏺ Error: refusing to overwrite existing {', '.join(existing)}.{RESET}")
            _status(f"{DIM}Re-run with --force to overwrite.{RESET}")
            return 1

    target_dir.mkdir(parents=True, exist_ok=True)
    agent_path.write_text(_INIT_AGENT_PY, encoding="utf-8")
    toml_path.write_text(_INIT_TOML, encoding="utf-8")

    print(f"{GREEN}✓{RESET} Wrote {_INIT_AGENT_FILENAME} and {_INIT_TOML_FILENAME}")
    print(f'{DIM}Next:{RESET}  langstage-cli "Hello!"        # runs your new agent')
    print(f"{DIM}      langstage-cli --verify       # preflight it (one real turn){RESET}")
    return 0


def _recorded_resume_agent(
    workspace: Path, continue_session: bool, resume_id: Optional[str]
) -> Optional[str]:
    """The agent recorded for the session ``--resume <id>`` / ``-c`` targets, or ``None``.

    Used only when no agent is configured (gh #225). ``-c`` takes the workspace's most
    recent session; an ambiguous ``--resume`` prefix, or a session saved before agents
    were recorded (0.6.59, gh #215), gives ``None``.
    """
    if resume_id is not None:
        matches = sessions.match_threads(workspace, resume_id)
        thread = matches[0] if len(matches) == 1 else None
    elif continue_session:
        thread = sessions.most_recent_thread(workspace)
    else:
        thread = None
    if thread is None:
        return None
    agent = sessions.load_index(workspace).get(thread, {}).get("agent")
    return agent if isinstance(agent, str) and agent and agent != "-" else None


def _resolve_resume_thread(
    workspace: Path,
    continue_session: bool,
    resume_id: Optional[str],
    agent: Optional[str] = None,
) -> Optional[str]:
    """The thread ``--continue`` / ``--resume <id>`` targets, or ``None`` for a fresh one.

    ``--continue`` with nothing to continue notes it and starts fresh; an unknown
    ``--resume`` id is an error (exit 1).

    With ``agent`` (the loaded agent, gh #215), ``--continue`` takes the most recent
    session recorded for THIS agent (or one recorded before agents were), never another
    agent's. ``--resume`` of another agent's session says so; if that session is paused
    at an approval, it is an error (exit 1): this agent can't answer it, and a new
    message must not be stacked onto the paused turn.
    """
    thread: Optional[str] = None
    if continue_session:
        thread = sessions.most_recent_thread(workspace, agent=agent)
        if thread is None:
            if agent is not None and sessions.most_recent_thread(workspace) is not None:
                _status(
                    f"{DIM}⏺ No prior session for this agent in this workspace (only other "
                    f"agents' sessions, see --list-sessions) — starting a fresh one.{RESET}"
                )
            else:
                _status(
                    f"{DIM}⏺ No prior session for this workspace — starting a fresh one.{RESET}"
                )
            return None
    elif resume_id is not None:
        matches = sessions.match_threads(workspace, resume_id)
        if len(matches) > 1:
            # An ambiguous prefix is not "no match" (gh #124): say so and list them.
            # Each match in a form --resume accepts and that tells them apart (gh #188).
            shown = ", ".join(sessions.display_id(t, matches) for t in matches[:10])
            more = f", +{len(matches) - 10} more" if len(matches) > 10 else ""
            _status(
                f"{RED}⏺ Error: prefix '{resume_id}' is ambiguous — it matches "
                f"{len(matches)} sessions ({shown}{more}).{RESET}"
            )
            _status(f"{DIM}Use a longer prefix or the full id (see --list-sessions).{RESET}")
            sys.exit(1)
        if not matches:
            _status(f"{RED}⏺ Error: no session matching '{resume_id}' for this workspace.{RESET}")
            _status(f"{DIM}Run --list-sessions to see available sessions.{RESET}")
            sys.exit(1)
        thread = matches[0]
        recorded = sessions.load_index(workspace).get(thread, {}).get("agent")
        if agent is not None and recorded and recorded != agent:
            shown = sessions.display_id(thread)
            made_by, current = _shown_agent(recorded, workspace), _shown_agent(agent, workspace)
            if sessions.thread_is_paused(workspace, thread):
                _status(
                    f"{RED}⏺ Error: session {shown} is paused at an approval from {made_by}, "
                    f"which {current} can't answer.{RESET}"
                )
                _status(
                    f"{DIM}Resume it with its own agent (-a {made_by} --resume {shown}), "
                    f"or start a new session.{RESET}"
                )
                sys.exit(1)
            _status(
                f"{YELLOW}note: session {shown} was created by {made_by}; "
                f"resuming it with {current}.{RESET}"
            )
    if (
        thread is not None
        and sessions.load_index(workspace).get(thread, {}).get("checkpointer") == "agent"
    ):
        # The session's state lives in the agent's own checkpointer (gh #128): the CLI
        # holds no history for it, so the resume restores only what that checkpointer kept.
        _status(
            f"{YELLOW}note: session {sessions.display_id(thread)} ran on the agent's own checkpointer; "
            f"the CLI stored no history for it, so this resume restores only what that "
            f"checkpointer kept (nothing, if it is in-memory).{RESET}"
        )
    return thread


def _snapshot_session_store(workspace: Path) -> Optional[Path]:
    """Copy the workspace's durable store to a throwaway temp file for a read-only
    resume (``--no-persist`` + ``--continue`` / ``--resume``, gh #147).

    The turn runs against the COPY, so it sees the full prior checkpoint (including a
    pending interrupt) while the real store is never written. The copy is removed at
    exit. Returns ``None`` if there is no store to read (nothing to resume from).
    """
    import atexit
    import shutil
    import sqlite3
    import tempfile

    src = sessions.sessions_dir() / f"{sessions.workspace_key(workspace)}.sqlite"
    if not src.is_file():
        return None
    tmp_dir = Path(tempfile.mkdtemp(prefix="langstage-readonly-"))
    atexit.register(shutil.rmtree, tmp_dir, ignore_errors=True)
    dst = tmp_dir / "session.sqlite"
    # sqlite's online backup: a consistent copy even with a WAL sidecar present, and it
    # only READS the source.
    src_conn = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)
    try:
        dst_conn = sqlite3.connect(dst)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()
    return dst


def _read_piped_stdin() -> Optional[str]:
    """All of stdin, stripped, when it is piped or redirected; ``None`` on a terminal
    (including a mintty / Git Bash terminal on Windows).

    ``None`` means "run the interactive REPL". Tests replace this function to drive the
    REPL through CliRunner, whose stdin is never a terminal.
    """
    if sys.stdin is None:  # fd 0 closed: CPython sets sys.stdin to None (gh #169)
        return ""
    if _stdin_is_interactive():
        return None
    return _read_stdin()


def _read_stdin() -> str:
    """All of stdin, stripped; empty when there is none to read."""
    if sys.stdin is None:
        return ""
    try:
        return sys.stdin.read().strip()
    except (OSError, ValueError):  # closed or unreadable stdin: nothing to send
        return ""


def _pipe_has_data(fd: int) -> bool:
    """Whether bytes are waiting in the pipe ``fd``, without waiting or reading any.

    An open pipe nobody has written to and an empty closed one both have none.
    """
    if IS_WINDOWS:
        import ctypes
        from ctypes import wintypes

        waiting = wintypes.DWORD(0)
        peek = ctypes.windll.kernel32.PeekNamedPipe
        peek.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD] + [ctypes.c_void_p] * 3
        peek.restype = wintypes.BOOL
        ok = peek(msvcrt.get_osfhandle(fd), None, 0, None, ctypes.byref(waiting), None)
        return bool(ok) and waiting.value > 0
    import fcntl

    # Not select(): it also reports a closed, empty pipe as ready.
    waiting = fcntl.ioctl(fd, termios.FIONREAD, b"\0" * 4)
    return int.from_bytes(waiting, sys.byteorder) > 0


def _stdin_has_unused_input() -> bool:
    """Whether stdin is a file or pipe with input this run isn't going to read (gh #256).

    Never waits and never consumes any: a run can inherit an open stdin that nobody
    writes to or closes (gh #123). A terminal, ``/dev/null`` and an idle pipe have none.
    """
    try:
        if _stdin_is_interactive():
            return False
        fd = sys.stdin.fileno()
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode):
            return info.st_size > os.lseek(fd, 0, os.SEEK_CUR)
        if stat.S_ISFIFO(info.st_mode) or stat.S_ISSOCK(info.st_mode):
            return _pipe_has_data(fd)
    except Exception:  # noqa: BLE001 - only a note depends on it
        pass
    return False


def _resolve_persist(flag: Optional[bool], toml_config: dict) -> bool:
    """Resolve whether to persist this session: ``--persist/--no-persist`` flag >
    ``LANGSTAGE_PERSIST`` env > ``[session] persist`` TOML > default ON (gh #102).

    Default-on is what makes ``--continue`` useful: a fresh run leaves a session behind
    to resume. ``--continue`` / ``--resume`` force it on over the env/TOML layers, except
    against an explicit ``--no-persist``, which makes the resume read-only (gh #147) —
    both handled by the caller.
    """
    if flag is not None:
        return flag
    env = _env_persist(toml_config)
    if env is not None:
        return env
    toml_val = config_module.get(toml_config, "session.persist")
    if isinstance(toml_val, bool):
        return toml_val
    return True


def _env_persist(toml_config: dict) -> Optional[bool]:
    """``LANGSTAGE_PERSIST`` parsed with core's strict boolean rules, or ``None``.

    ``None`` means the env layer doesn't set it: unset, empty, or malformed. A malformed
    value (``enabled``) used to mean "off", so an attempt to turn persistence ON silently
    turned it off (gh #151). Now it gets the same one-line ``note:`` every other boolean
    env var gets, and the lower layers (``[session] persist``, then default ON) decide.
    """
    env = os.getenv("LANGSTAGE_PERSIST")
    if env is None or env == "":
        return None
    try:
        return _env_bool_strict(env)
    except ValueError as exc:
        toml_val = config_module.get(toml_config, "session.persist")
        if isinstance(toml_val, bool):
            kept, kept_src = toml_val, "toml (session.persist)"
        else:
            kept, kept_src = True, "default"
        _warn_malformed_env_value("LANGSTAGE_PERSIST", env, exc, kept, kept_src)
        return None


def _persist_source_label(flag: Optional[bool], toml_config: dict) -> str:
    """The ``[source]`` for the resolved persist value — mirrors ``_resolve_persist``'s
    chain (``--persist/--no-persist`` > ``LANGSTAGE_PERSIST`` > ``[session] persist`` >
    default) so ``--show-config`` attributes it just like every other key (gh #108)."""
    if flag is not None:
        return "override"
    if _env_persist(toml_config) is not None:
        return "env:LANGSTAGE_PERSIST"
    if isinstance(config_module.get(toml_config, "session.persist"), bool):
        return "toml (session.persist)"
    return "default"


def _sessions_store_source_label() -> str:
    """The ``[source]`` for the sessions store directory (gh #108)."""
    if os.getenv(sessions._SESSIONS_DIR_ENV):
        return f"env:{sessions._SESSIONS_DIR_ENV}"
    return sessions.config_home_source()


def _persist_diagnostic_block(
    flag: Optional[bool],
    toml_config: dict,
    workspace: Path,
    agent_checkpointer: Optional[Any] = None,
) -> str:
    """Render the session-persistence block appended to the config diagnostic (gh #108).

    Session persistence is a headline feature (``--continue``/``--resume``, on by
    default) with a full resolution chain, yet only interactive ``/status`` surfaced it —
    the scriptable ``--show-config`` never did, so #102's item 3 (surface it in BOTH) was
    half-done. ``persist`` isn't a ``CodeConfig`` field (it's resolved out-of-band by
    ``_resolve_persist``), so it can't flow through core's ``describe()``; this renders it
    in the SAME style right after it, and both ``--show-config`` and interactive
    ``/config`` append this one block so the two can't disagree. The store path is
    computed WITHOUT creating the directory (a read-only diagnostic must have no side
    effects).

    ``agent_checkpointer`` is the loaded agent's OWN checkpointer, when it has one. The
    CLI then never opens its store, so the block says the store is not used instead of
    printing a path that is never written (gh #128). ``--show-config`` doesn't import the
    agent, so it can't know; its store line says the store is unused in that case.
    """
    persist_val = _resolve_persist(flag, toml_config)
    source = _persist_source_label(flag, toml_config)
    lines = ["", "  Session persistence:"]
    lines.append(
        f"  {'persist':<16} = {str(persist_val):<26} [{source}]"
        "   (env: LANGSTAGE_PERSIST, toml: session.persist)"
    )
    if persist_val:
        # sessions_dir() reads env only (no mkdir); build the path by hand so the
        # diagnostic never touches the filesystem the way db_path() would.
        store = sessions.sessions_dir() / f"{sessions.workspace_key(workspace)}.sqlite"
        if agent_checkpointer is not None:
            lines.append(
                f"  {'sessions_store':<16} = not used: the agent has its own checkpointer "
                f"({type(agent_checkpointer).__name__}), which holds the session state"
            )
        else:
            lines.append(
                f"  {'sessions_store':<16} = {str(store):<26} [{_sessions_store_source_label()}]"
                "   (unused if the agent has its own checkpointer)"
            )
    return "\n".join(lines)


def _format_ts(ts: Any) -> str:
    """Format an epoch timestamp for the session list; ``?`` if unparseable."""
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError):
        return "?"


def _print_sessions(workspace: Path) -> None:
    """Print this workspace's persisted sessions, most-recent first (gh #102)."""
    rows = sessions.list_sessions(workspace)
    if not rows:
        print(f"{DIM}No sessions yet for this workspace.{RESET}")
        print(f'{DIM}Run a turn (e.g. langstage-cli "hi") to start one.{RESET}')
        return
    print(f"\n{BOLD}{BRIGHT_CYAN}Sessions{RESET} {DIM}({workspace}){RESET}")
    print(f"{DIM}{'─' * 40}{RESET}")
    all_ids = [tid for tid, _ in rows]
    shown = {tid: sessions.display_id(tid, all_ids) for tid in all_ids}
    width = max(len(s) for s in shown.values())
    # The agent each session was made by (gh #215); "-" for one recorded before that.
    agents = {tid: _shown_agent(entry.get("agent"), workspace) for tid, entry in rows}
    agent_width = max(len(a) for a in agents.values())
    for tid, entry in rows:
        when = _format_ts(entry.get("updated"))
        first = entry.get("first_message") or f"{DIM}(no message yet){RESET}"
        # A session kept by the agent's own checkpointer has no history in the CLI's
        # store, so it's marked rather than listed as an ordinary resumable one (gh #128).
        mark = (
            f"  {DIM}(agent's own checkpointer: no history stored by the CLI){RESET}"
            if entry.get("checkpointer") == "agent"
            else ""
        )
        # A pinned id is shown in full and a minted UUID by its shortest unique prefix, so
        # two sessions never look alike and each shown id works with --resume (gh #188).
        print(
            f"  {CYAN}{shown[tid]:<{width}}{RESET}  {DIM}{when}{RESET}  "
            f"{GRAY}{agents[tid]:<{agent_width}}{RESET}  {first}{mark}"
        )
    print(
        f"\n{DIM}Resume with:  langstage-cli --resume <id>  "
        f"(or -c for this agent's most recent){RESET}\n"
    )


@click.command(
    cls=Command,
    epilog="Exit codes: 0 ok, 1 failed, 2 paused on a human-in-the-loop interrupt, 64 usage error.",
)
@click.version_option(__version__, "--version", prog_name="langstage-cli")
@click.argument("message", required=False)
@click.option(
    "--agent",
    "-a",
    "agent_spec",
    help="Agent spec: path/to/file.py, path/to/file.py:graph, or module.path:graph",
)
@click.option(
    "--graph-name",
    "-g",
    help="Name of the graph variable (default: 'graph', overridden if spec includes :name)",
)
@click.option(
    "--file",
    "-f",
    "prompt_file",
    type=click.Path(exists=True, allow_dash=True),
    help="Read input message from a file (any extension), or from stdin with '-'. With "
    "'-f -' a MESSAGE can follow the piped input: git diff | langstage-cli -f - \"review "
    'this". Without it, MESSAGE is sent alone.',
)
@click.option(
    "--interactive/--no-interactive",
    default=True,
    help="Handle interrupts interactively (default: True)",
)
@click.option(
    "--async-mode/--sync-mode",
    "use_async",
    default=None,
    # DEPRECATED (gh #88): a no-op since ADR 0003 collapsed every turn onto the single
    # async AG-UI path — `--sync-mode` and `--async-mode` produce byte-identical output.
    # Kept hidden + accepted so existing invocations don't hard-error; a one-line notice
    # fires when either spelling is passed. Same posture as --stream-mode (gh #62).
    hidden=True,
    help="(deprecated: no effect — every turn streams through the one async path).",
)
@click.option(
    "--stream-mode",
    type=click.Choice(["auto", "updates", "messages"]),
    # DEPRECATED (gh #62): a no-op since the AG-UI streaming migration — all three
    # modes render identically. Kept hidden + accepted so existing `--stream-mode X`
    # invocations don't hard-error; a one-line notice fires when it is passed.
    hidden=True,
    help="(deprecated: no effect since the AG-UI streaming migration).",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=None,
    help="Show verbose output: node names, tool arguments in full, progress lines and tracebacks",
)
@click.option(
    "--demo",
    is_flag=True,
    default=False,
    help="Run with the built-in keyless demo agent (no API key needed)",
)
@click.option(
    "--agui",
    is_flag=True,
    default=False,
    # DEPRECATED (gh #88): never read. It once opted into the experimental in-process
    # AG-UI adapter "instead of the built-in event parser"; since langstage-core 1.0
    # that adapter is the ONLY streaming path, so there is nothing left to opt into
    # (and the [agui] extra is a redundant alias — CHANGELOG 0.6.1). Hidden + accepted
    # so existing invocations don't hard-error, with a one-line notice.
    hidden=True,
    help="(deprecated: no effect — the AG-UI adapter is the only streaming path).",
)
@click.option(
    "--show-config",
    "show_config",
    is_flag=True,
    default=False,
    help="Print the resolved configuration (defaults < langstage.toml < env < CLI) and exit",
)
@click.option(
    "--quiet",
    "-q",
    is_flag=True,
    default=False,
    help="Scriptable single-shot output: suppress the header, spinner, tool "
    "chatter, reasoning, timing, and color, and emit only the agent's reply. Auto-enabled "
    "when a single-shot run is piped (stdout is not a TTY).",
)
@click.option(
    "--verify",
    "verify_agent",
    is_flag=True,
    default=False,
    help="Preflight the configured agent: run ONE real turn and exit 0 if it "
    "completed cleanly, non-zero otherwise. Catches a missing key / broken tool "
    "/ bad graph before you rely on it (e.g. in CI).",
)
@click.option(
    "--continue",
    "-c",
    "continue_session",
    is_flag=True,
    default=False,
    help="Resume this agent's MOST RECENT session for this workspace and keep the "
    "conversation going (cross-invocation memory). Starts fresh if there is none.",
)
@click.option(
    "--resume",
    "resume_id",
    is_flag=False,
    flag_value=_RESUME_LIST_SENTINEL,
    default=None,
    help="Resume a specific session by id (as shown by --list-sessions). Bare "
    "--resume lists recent sessions for this workspace to pick from.",
)
@click.option(
    "--list-sessions",
    "list_sessions",
    is_flag=True,
    default=False,
    help="List recent persisted sessions for this workspace and exit.",
)
@click.option(
    "--persist/--no-persist",
    "persist",
    default=None,
    help="Persist this session to a durable store so it can be continued later "
    "(default: on; also LANGSTAGE_PERSIST / [session] persist in langstage.toml). "
    "With --continue/--resume, --no-persist resumes read-only (nothing is saved).",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="For `init`: overwrite existing my_agent.py / langstage.toml (default: refuse).",
)
def main(
    message: Optional[str],
    agent_spec: Optional[str],
    graph_name: Optional[str],
    prompt_file: Optional[str],
    interactive: bool,
    use_async: Optional[bool],
    stream_mode: Optional[str],
    verbose: Optional[bool],
    demo: bool,
    agui: bool,
    show_config: bool,
    quiet: bool,
    verify_agent: bool,
    continue_session: bool,
    resume_id: Optional[str],
    list_sessions: bool,
    persist: Optional[bool],
    force: bool,
):
    """
    Run a LangGraph agent from the command line.

    MESSAGE is an optional input to send to the agent immediately.

    Agent spec (-a/--agent) can be:

    \b
    - path/to/file.py           (uses default graph name 'graph')
    - path/to/file.py:agent     (specifies graph variable name)
    - package.module            (Python module path)
    - package.module:agent      (module with graph variable name)

    Supports environment variables for configuration (legacy DEEPAGENT_*
    names still work as deprecated aliases):

    \b
    - LANGSTAGE_AGENT_SPEC: Agent location (same formats as above).
    - LANGSTAGE_WORKSPACE_ROOT: Working directory for the agent

    Reads ~/.langstage/config.toml (global) and langstage.toml (project,
    walks up from cwd). Precedence: CLI args > env vars > project TOML >
    global TOML > built-in defaults. (A legacy project deepagents.toml is
    still read as a deprecated fallback.)

    \b
    Examples:
        langstage-cli "Hello, agent!"
        langstage-cli -a my_agent.py "What can you do?"
        langstage-cli -a my_agent.py:graph
        langstage-cli -f ./prompt.md
        git diff | langstage-cli -f - "write a commit message"
        langstage-cli --demo "try it with no API key"
        langstage-cli init                      # scaffold my_agent.py + langstage.toml
        langstage-cli --show-config
        langstage-cli --verify -a my_agent.py   # preflight one real turn; exit 0/1
        langstage-cli "remember: I'm Kedar"     # persisted session
        langstage-cli -c "what's my name?"      # continue the most recent session
    """
    # Windows consoles default to cp1252, where the spinner (Braille frames) and
    # status glyphs (✓ ⏺ —) raise UnicodeEncodeError — the documented
    # `langstage-cli --demo "hello"` one-liner crashed before any output. Force
    # UTF-8 with errors="replace" so a glyph can never crash the process.
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):  # non-reconfigurable stream
            pass

    # Scriptable output (gh #53, gh #93). Auto-enable quiet when stdout is not a TTY
    # AND the run is non-interactive input: an explicit single-shot (a MESSAGE arg,
    # -f/--file, or a --verify preflight) OR a message on piped stdin
    # (`echo "hi" | langstage-cli`). Piped stdin is non-interactive input — it is
    # scriptable too, so it must not leak the REPL's `····` rules, the `❯` prompt
    # (with bracketed-paste bytes), the `Nms` timing line or a trailing `Goodbye!`.
    # The gate is `stdin is not a tty`, so a LIVE terminal session (a human typing,
    # stdin IS a tty, no single-shot input) is never auto-quieted and its interactive
    # UX is unchanged; --quiet still forces quiet anywhere. Color is additionally
    # stripped whenever stdout is not a TTY, matching well-behaved CLIs, and whenever
    # NO_COLOR is set to a non-empty value (https://no-color.org), a live terminal
    # included. An empty NO_COLOR doesn't count, per the convention. (gh #172)
    # TERM=dumb also strips color, and the spinner and approval menu drop their
    # escape-driven redraws (gh #182).
    _is_tty = _is_a_tty(sys.stdout)
    _stdin_is_tty = _stdin_is_interactive()  # a mintty pty counts; NUL doesn't
    global _QUIET
    _QUIET = quiet or (
        (bool(message or prompt_file) or verify_agent or not _stdin_is_tty) and not _is_tty
    )
    global _DUMB_TERM
    _DUMB_TERM = _is_dumb_term()
    if _QUIET or not _is_tty or os.environ.get("NO_COLOR") or _DUMB_TERM:
        _disable_ansi()

    # `langstage-cli init` — scaffold a runnable starter agent + langstage.toml, then
    # exit. Handled here (before any agent/config resolution) because init needs
    # neither: it just writes files into the current directory. (gh #104)
    # An explicit agent (--demo / -a) makes "init" a message for it, not the scaffold
    # command (gh #121).
    if message == "init" and not demo and not agent_spec:
        sys.exit(scaffold_init(Path.cwd(), force=force))

    # --continue and --resume are mutually exclusive — they name two different threads
    # to resume, so passing both is a contradiction. (gh #102)
    if continue_session and resume_id is not None:
        _status(f"{RED}⏺ Error: --continue and --resume are mutually exclusive{RESET}")
        sys.exit(EXIT_USAGE)

    if demo:
        if agent_spec:
            _status(f"{RED}⏺ Error: --demo and -a/--agent are mutually exclusive{RESET}")
            sys.exit(EXIT_USAGE)
        # The keyless echo agent shipped with the shared core.
        agent_spec = "langstage_core.demo.stub:graph"

    # CLI flags are the highest-precedence config layer. Build the override dict
    # ONCE and use it for both --show-config and the real run, so the diagnostic
    # reflects exactly what a run resolves (CLI-set values then show as
    # `[override]`, not `[default]`). Resolving --show-config without these was
    # the bug in #20.
    cli_overrides = {
        "agent_spec": agent_spec,
        "graph_name": graph_name,
        "stream_mode": stream_mode,
        # bool flags only override when actually passed; otherwise fall back to
        # TOML/env/default.
        "verbose": True if verbose else None,
    }

    # --stream-mode is deprecated and inert since the AG-UI streaming migration
    # (gh #62): accepted so scripts don't break, but say so once when it's passed.
    if stream_mode is not None:
        _status(
            f"{DIM}⏺ Note: --stream-mode is deprecated and has no effect "
            f"(streaming is uniform since the AG-UI migration).{RESET}"
        )

    # --async-mode/--sync-mode and --agui are deprecated and inert too (gh #88): ADR
    # 0003 collapsed every turn onto the one async AG-UI path, so neither flag has a
    # branch left to take. Same posture as --stream-mode above — accepted so existing
    # invocations don't hard-error, with one notice each.
    if use_async is not None:
        _status(
            f"{DIM}⏺ Note: --async-mode/--sync-mode is deprecated and has no effect "
            f"(every turn streams through the one async path).{RESET}"
        )
    if agui:
        _status(
            f"{DIM}⏺ Note: --agui is deprecated and has no effect "
            f"(the AG-UI adapter is the only streaming path).{RESET}"
        )

    if show_config:
        # The COMPLETE diagnostic — fields (server/web keys this surface ignores omitted,
        # gh #36) + the honored [configurable] table (gh #57/#66) — comes from the one
        # describe() renderer, so --show-config and /config can't disagree by construction.
        _toml, _ = config_module.load_config()
        _configurable = config_module.get(_toml, "configurable")
        _cfg = config_module.CodeConfig.resolve(toml_start=Path.cwd(), overrides=cli_overrides)
        _diag = _describe(
            _cfg,
            omit_keys=_INERT_KEYS,
            configurable=_configurable if isinstance(_configurable, dict) else None,
        )
        # Session persistence isn't a CodeConfig field, so append it here (gh #108) — the
        # interactive /config appends the identical block, keeping the two in lock-step.
        _diag += "\n" + _persist_diagnostic_block(
            persist, _toml, Path(_cfg.workspace_root).expanduser().resolve()
        )
        safe_print(_diag)
        return

    try:
        # Handle -f/--file option: read message from file
        from_stdin = prompt_file == "-"
        if prompt_file and message is not None and not from_stdin:
            _status(f"{RED}⏺ Error: Cannot use both MESSAGE argument and -f/--file option{RESET}")
            sys.exit(EXIT_USAGE)

        if prompt_file and not from_stdin:
            try:
                message = _read_prompt_file(prompt_file).strip()
                if not message:
                    _status(f"{RED}⏺ Error: File '{prompt_file}' is empty{RESET}")
                    sys.exit(1)
            except Exception as e:
                _status(f"{RED}⏺ Error reading file '{prompt_file}': {e}{RESET}")
                sys.exit(1)
        elif message is not None:
            # An explicit MESSAGE, even "", means single-shot. `"$MSG"` expanding to
            # nothing used to be taken as "no message": the REPL started despite
            # --no-interactive and hung on an open stdin (gh #123). Reject it the way
            # an empty -f file is rejected.
            if not message.strip():
                _status(f"{RED}⏺ Error: MESSAGE is empty{RESET}")
                sys.exit(EXIT_USAGE)
            if not from_stdin and not verify_agent and _stdin_has_unused_input():
                # MESSAGE wins and stdin is left alone, but not without a word (gh #256).
                print(
                    "note: the input on stdin was not used because MESSAGE was given; "
                    "add -f - to send both",
                    file=sys.stderr,
                )
        if from_stdin:
            # Read only because it was asked for, so a run that merely inherits an open
            # stdin never waits on it (gh #123, gh #256).
            piped = _read_stdin()
            if not piped:
                _status(f"{RED}⏺ Error: no message on stdin (it was empty){RESET}")
                sys.exit(1)
            message = piped if message is None else f"{piped}\n\n{message}"

        # Load TOML configuration (global + project, merged)
        try:
            toml_config, toml_sources = config_module.load_config()
        except config_module.ConfigError as e:
            _status(f"{RED}⏺ {e}{RESET}")
            sys.exit(1)

        # Resolve all standard settings through the shared chain in one shot:
        # CLI overrides > DEEPAGENT_* env > deepagents.toml > defaults.
        # (DEEPAGENT_AGENT_SPEC is canonical; DEEPAGENT_SPEC is a deprecated alias.)
        cfg = config_module.CodeConfig.resolve(
            toml_start=Path.cwd(),
            overrides=cli_overrides,
        )
        # Snapshot the resolved-config diagnostic NOW, before apply_workspace() below
        # self-publishes LANGSTAGE_WORKSPACE_ROOT into os.environ (ADR 0005). The
        # interactive /config used to re-resolve at display time, see the tool's own
        # published var, and misreport workspace_root's source as [env:...] — diverging
        # from --show-config (which runs before apply_workspace). Reuse this snapshot so
        # /config shows the true provenance. (gh #64)
        _snap_configurable = config_module.get(toml_config, "configurable")
        resolved_config_report = _describe(
            cfg,
            omit_keys=_INERT_KEYS,
            configurable=_snap_configurable if isinstance(_snap_configurable, dict) else None,
        )
        final_spec = cfg.agent_spec
        final_graph_name_default = cfg.graph_name
        # stream_mode is deprecated and inert (gh #62) — it only ever comes from the
        # accepted-and-ignored flag now (env/TOML no longer resolve it), so there is
        # nothing to validate; it changes no rendering.
        final_stream_mode = cfg.stream_mode
        verbose = cfg.verbose
        # Whether a workspace root was explicitly configured (vs the default cwd);
        # cli chdirs into it only when it was, matching prior behavior.
        workspace_explicit = cfg.sources.get("workspace_root") != "default"

        # ---- Session persistence (gh #102) ----
        # The resolved workspace keys the per-workspace session store. Compute it from
        # the same workspace_root the run uses (before apply_workspace's chdir, which
        # fires only for an explicit root — so this is stable either way).
        workspace = Path(cfg.workspace_root).expanduser().resolve()

        # A bare --resume (or --list-sessions) just lists this workspace's sessions and
        # exits — no agent needed.
        if list_sessions or resume_id == _RESUME_LIST_SENTINEL:
            _print_sessions(workspace)
            return

        # No MESSAGE and no -f: piped stdin is ONE message, sent as a single-shot turn
        # like -f. It used to feed the REPL line by line, so a multi-line prompt became
        # several turns and a `/quit` line in it ran as a command (gh #127). A live
        # terminal still gets the REPL.
        if message is None and not verify_agent:
            message = _read_piped_stdin()
            if message == "":
                _status(f"{RED}⏺ Error: no message on stdin (it was empty){RESET}")
                sys.exit(1)

        # Persistence is on by default so a fresh run can be continued later; disable via
        # --no-persist / LANGSTAGE_PERSIST=0 / [session] persist=false. --continue and
        # --resume imply it over the env/TOML layers (a CLI arg outranks them) — but an
        # explicit --no-persist on the same command line wins (gh #147): the session is
        # resumed READ-ONLY (prior context is read, nothing is written back).
        persist_flag = persist  # raw --persist/--no-persist (None if unset), for the diagnostic
        persist = _resolve_persist(persist, toml_config)
        resuming = continue_session or resume_id is not None
        read_only_resume = resuming and persist_flag is False
        if resuming and not read_only_resume:
            persist = True

        # Resuming with no agent configured: use the agent the session was recorded
        # with, so the "Resume with:" hint and bare -c work as printed (gh #225). An
        # explicit -a / env / toml spec still wins (and gets the #215 note if it differs).
        if not final_spec and resuming:
            if resume_id is not None and len(sessions.match_threads(workspace, resume_id)) != 1:
                # No match or an ambiguous prefix: its own error (exit 1), not "No agent".
                _resolve_resume_thread(workspace, False, resume_id)
            recorded = _recorded_resume_agent(workspace, continue_session, resume_id)
            if recorded:
                final_spec = recorded
                _status(
                    f"{DIM}note: resuming with the session's recorded agent "
                    f"{_shown_agent(recorded, workspace)}{RESET}"
                )

        # If no spec provided, try the default agent
        if not final_spec:
            default_agent_path = _default_agent_path()
            if default_agent_path is not None:
                final_spec = f"{default_agent_path}:agent"
            else:
                _status(f"{RED}⏺ Error: No agent specified.{RESET}")
                # A toml was read but its spec sat under an ignored key: say so, instead
                # of only pointing at the env var (gh #148).
                for line in _no_agent_toml_hint(cfg, toml_sources):
                    _status(f"{YELLOW}{line}{RESET}")
                # The spec went in as the MESSAGE: name the command that works (gh #186).
                if _looks_like_agent_spec(message):
                    _status(
                        f"{YELLOW}The agent spec goes after -a: langstage-cli -a {message.strip()}{RESET}"
                    )
                _status(f"\n{DIM}Usage:{RESET}")
                _status("  langstage-cli -a path/to/agent.py:graph")
                _status("  langstage-cli -a mypackage.module:agent")
                _status(
                    f"\n{DIM}Or set LANGSTAGE_AGENT_SPEC, put the spec under [agent] spec in "
                    f"langstage.toml, or run `langstage-cli init` for a starter agent{RESET}"
                )
                sys.exit(1)

        # The BASE directory a relative spec resolves against depends on WHERE it came
        # from, and must be fixed BEFORE we chdir into the workspace root:
        #   - a spec from a discovered `langstage.toml` resolves against THAT toml's own
        #     directory (the project root the walk-up found), so the project runs
        #     identically from its root and any subdirectory (gh #116). Core rebases a
        #     `file.py:attr` spec itself (1.0.36); passing the toml dir as base_dir also
        #     covers a dotted project package (gh #141) and cli's bare `file.py` form;
        #   - a spec from `-a` / `LANGSTAGE_AGENT_SPEC` (or the built-in default) stays
        #     cwd-relative — "the file is where the user typed the command" (gh #30) —
        #     so a file spec is absolutized now and a dotted one gets the launch cwd.
        launch_cwd = Path.cwd()
        spec_base = cfg.toml_dir_for("agent_spec")
        if spec_base is None:
            spec_base = launch_cwd
            final_spec = _absolutize_file_spec(final_spec)

        # Apply the resolved workspace as the single source of truth (ADR 0005):
        # publish it (env + active) so the agent's tools can read workspace_root(),
        # and chdir into it (cli is single-process) when one was explicitly
        # configured. A relative `[workspace] root` from a toml is already resolved
        # against that toml's directory by core (gh #132).
        apply_workspace(Path(cfg.workspace_root).expanduser(), chdir=workspace_explicit)

        # Load the graph with a spinner (both are chrome; quiet mode stays silent
        # until the reply). (gh #53)
        loading = None if _QUIET else Spinner("Loading agent")
        if loading:
            loading.start()
        # Load WITHOUT the in-memory default so we can see whether the graph brought its
        # OWN checkpointer. A user-supplied checkpointer always wins (same rule as the
        # #38 in-memory default): we attach our durable per-workspace saver only when the
        # graph has none AND persistence is on. Otherwise restore the #38 behavior below.
        # On the scriptable path, an agent's import-time print()s go to stderr so the
        # captured reply is only the reply (gh #136).
        graph, final_graph_name = load_graph(
            final_spec,
            final_graph_name_default,
            attach_default_checkpointer=False,
            base_dir=spec_base,
            stdout_to_stderr=_QUIET,
        )
        had_user_checkpointer = getattr(graph, "checkpointer", None) is not None
        use_durable = (persist or read_only_resume) and not had_user_checkpointer
        if persist and had_user_checkpointer:
            _note_agent_checkpointer(graph.checkpointer)
        _note_dropped_graph_name(cfg, final_spec)
        if not use_durable:
            _ensure_checkpointer(graph)
        if loading:
            loading.stop()
            safe_print(f"{GREEN}✓{RESET} {DIM}Loaded {final_spec}{RESET}")

        # --verify: preflight the configured agent by running ONE real turn through
        # the shared core primitive (langstage-core >= 1.0.6), then exit on its
        # verdict. A green here means the agent actually completed a turn — not just
        # that it imported — so `langstage-cli --verify -a my_agent.py` is a real CI
        # gate. Delegates to core.verify so "healthy" means the same across surfaces.
        if verify_agent:
            from langstage_core.agui import verify as _core_verify

            # A checkpointer and a known thread let us read the graph's final state
            # when core reports an empty turn (gh #200, below). The in-memory one is
            # only for this probe: restore the graph after, since the module (and so
            # the graph object) stays cached in this process.
            own_checkpointer = getattr(graph, "checkpointer", None)
            _ensure_checkpointer(graph)
            verify_thread = f"verify-{uuid.uuid4().hex}"
            try:
                result = _core_verify(
                    _verify_target(graph, config_module.get(toml_config, "configurable")),
                    thread_id=verify_thread,
                )
                state_keys = (
                    [] if result.ok else _empty_turn_state_keys(graph, verify_thread, result)
                )
            finally:
                if own_checkpointer is None:
                    try:
                        graph.checkpointer = None
                    except Exception:  # noqa: BLE001 - best effort
                        pass
            if result.ok:
                print(f"{GREEN}✓{RESET} agent verified: {result.reason}")
                sys.exit(0)
            if state_keys:
                print(
                    'note: the agent produced no message (langstage-cli renders the "messages" '
                    "channel); its final state is what a run shows instead.",
                    file=sys.stderr,
                )
                print(
                    f"{GREEN}✓{RESET} agent verified: turn completed with final state "
                    f"({', '.join(state_keys)})"
                )
                sys.exit(0)
            _status(f"{RED}✗ agent verification failed: {result.reason}{RESET}")
            sys.exit(1)

        # Seed LangGraph RunnableConfig from TOML [configurable] table if present
        config_dict: Dict[str, Any] = {"configurable": {}}
        toml_configurable = config_module.get(toml_config, "configurable")
        if isinstance(toml_configurable, dict):
            config_dict["configurable"].update(toml_configurable)
        if "thread_id" not in config_dict["configurable"]:
            config_dict["configurable"]["thread_id"] = str(uuid.uuid4())

        # Expose TOML sources to slash commands via the config dict
        config_dict["_toml_sources"] = [str(p) for p in toml_sources]
        # The resolved-config diagnostic snapshotted before apply_workspace, so /config
        # reports the true source of workspace_root instead of the self-published env (gh #64).
        config_dict["_resolved_config_report"] = resolved_config_report
        # Also stash the resolved CodeConfig object itself (with its startup-frozen
        # provenance) and the snapshot [configurable] key set, so bare /config can
        # RE-RENDER the same describe() diagnostic from live state — reflecting runtime
        # mutations (/verbose, /config verbose on, /reset) instead of the frozen string,
        # while still never re-resolving (so #64's self-published-env fix holds). (gh #97)
        config_dict["_resolved_config"] = cfg
        config_dict["_snap_configurable"] = (
            _snap_configurable if isinstance(_snap_configurable, dict) else None
        )
        # The session-persistence block interactive /config appends to the diagnostic —
        # computed from the SAME (flag, toml, workspace) as --show-config so the two agree
        # byte-for-byte (gh #108). Uses the raw flag (pre-forcing) to match --show-config.
        config_dict["_persist_diagnostic"] = _persist_diagnostic_block(
            persist_flag,
            toml_config,
            workspace,
            agent_checkpointer=graph.checkpointer if had_user_checkpointer else None,
        )

        # ---- Resolve the session thread + wire up persistence (gh #102) ----
        # Each session records the agent that made it, so --continue stays with this
        # agent's sessions and --resume of another agent's says so (gh #215).
        session_agent = _session_agent_id(final_spec, spec_base, final_graph_name)
        persist_sqlite_path: Optional[Path] = None
        session_thread: Optional[str] = None
        on_turn = None
        if read_only_resume:
            session_thread = _resolve_resume_thread(
                workspace, continue_session, resume_id, agent=session_agent
            )
            persist_sqlite_path = None
            if session_thread is not None:
                config_dict["configurable"]["thread_id"] = session_thread
                if use_durable:
                    persist_sqlite_path = _snapshot_session_store(workspace)
                _status(
                    f"{DIM}⏺ --no-persist: resuming session {sessions.display_id(session_thread)} read-only — "
                    f"this run will not be saved.{RESET}"
                )
            if persist_sqlite_path is None and use_durable:
                # Nothing to read (no prior session / no store): a plain ephemeral run,
                # exactly like --no-persist without --continue.
                _ensure_checkpointer(graph)
            # No record_session / touch_session / on_turn: the index is never touched.
            config_dict["_session_info"] = {
                "persist": False,
                "read_only": True,
                "durable": persist_sqlite_path is not None,
                "store": str(persist_sqlite_path) if persist_sqlite_path else None,
                "thread": session_thread,
            }
        elif persist:
            session_thread = _resolve_resume_thread(
                workspace, continue_session, resume_id, agent=session_agent
            )
            if session_thread is None:
                # Fresh persisted session: honour a pinned [configurable] thread_id if the
                # user set one (now it actually persists across runs — closing the "I
                # pinned a thread and it still forgot" gap), else the fresh uuid above.
                session_thread = config_dict["configurable"]["thread_id"]
            config_dict["configurable"]["thread_id"] = session_thread
            # No index entry yet: a session is recorded by its first turn (on_turn), so
            # opening the REPL and quitting leaves no empty "(no message yet)" session
            # for the next -c to resume (gh #150). The turn is recorded before it runs,
            # so -c still finds it if the turn errors. The thread id comes from the
            # turn, since /clear and /reset start a new one (gh #139).
            if use_durable:
                persist_sqlite_path = sessions.db_path(workspace)

            def on_turn(msg: str, thread_id: str) -> None:
                try:
                    sessions.touch_session(
                        workspace,
                        thread_id,
                        first_message=msg,
                        agent_checkpointer=had_user_checkpointer,
                        agent=session_agent,
                    )
                except OSError as e:
                    # The list is for finding the session later; the turn doesn't need it.
                    click.echo(
                        f"Note: this session could not be added to the session list ({e}).",
                        err=True,
                    )

            config_dict["_session_info"] = {
                "persist": True,
                "durable": use_durable,
                "store": str(persist_sqlite_path) if persist_sqlite_path else None,
                "thread": session_thread,
            }

        # Extract agent name and description from graph object
        agent_name = get_agent_name(graph)
        agent_description = get_agent_description(graph)

        # Run the conversation loop
        # Single-shot mode: exit after processing if message was provided via CLI.
        # In single-shot mode it returns whether the agent turn errored, so a piped /
        # scripted caller can tell a failed run from a success (gh #47).
        turn_had_error = run_conversation_loop(
            graph=graph,
            config=config_dict,
            agent_name=agent_name,
            agent_description=agent_description,
            interactive=interactive,
            verbose=verbose,
            stream_mode=final_stream_mode,
            initial_message=message,
            single_shot=message is not None,
            persist_sqlite_path=persist_sqlite_path,
            on_turn=on_turn,
            resume_agent_flag=_resume_agent_flag(demo, agent_spec, cfg.sources.get("agent_spec")),
        )
        if turn_had_error:
            sys.exit(1)

    except BrokenPipeError:
        # An early-closing consumer on the scriptable path (`| head`, `| grep -m1`, …)
        # closes the pipe while we're still writing, raising BrokenPipeError. That is
        # idiomatic, expected usage — not an error — so swallow it and exit quietly
        # instead of surfacing the ⏺-decorated error line the generic handler below
        # would (which also leaks the ⏺ glyph quiet mode otherwise suppresses).
        # Redirect the remaining stdout to devnull so the interpreter's shutdown flush
        # doesn't raise a second BrokenPipeError — the standard Python SIGPIPE recipe.
        # (gh #74)
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except (OSError, ValueError):  # no real fd (e.g. under test capture) — nothing to redirect
            pass
        sys.exit(0)
    except FileNotFoundError as e:
        _status(f"{RED}⏺ Error: {_fmt_exc(e)}{RESET}")
        sys.exit(1)
    except AttributeError as e:
        _status(f"{RED}⏺ Error: {_fmt_exc(e)}{RESET}")
        sys.exit(1)
    except ModuleNotFoundError as e:
        _status(f"{RED}⏺ Error: {_fmt_exc(e)}{RESET}")
        _status(f"\n{DIM}Make sure your agent's dependencies are installed.{RESET}")
        sys.exit(1)
    except Exception as e:
        # Name the exception class (gh #109): an empty str(e) — a bare `assert`, a
        # `raise NotImplementedError`, `RuntimeError()` — otherwise collapsed this to a
        # blank, typeless `Error:`. Always point at -v for the traceback, like the
        # runtime turn-error path, so a stuck user gets something to act on.
        _status(f"{RED}⏺ Error: {_fmt_exc(e)}{RESET}")
        if verbose:
            import traceback

            _status(traceback.format_exc())
        else:
            _status(f"{DIM}Re-run with -v for the full traceback.{RESET}")
        sys.exit(1)


if __name__ == "__main__":
    main()
