# langstage-cli

**The terminal stage for your LangGraph agent.** A Claude Code-style CLI that runs *any* LangGraph `CompiledGraph` — yours, not a bundled one — with streaming, tool-call rendering, and human-in-the-loop approval.

> Renamed from **deepagent-code** (the old package name now just installs this one, and the `deepagent-code` command still works). Not to be confused with LangChain's **`deepagents-code`** (`dcode`) — that's a separate project; `langstage-cli` is the terminal stage of the [LangStage family](#every-stage-for-your-langgraph-agent).

<p align="center">
  <img src="assets/header.svg" alt="langstage-cli — the terminal stage for your LangGraph agent" width="100%" />
</p>

<p align="center">
  <img src="https://dkedar7.github.io/langstage-docs/assets/demos/cli.gif" alt="Animated demo: langstage-cli streams a tool call and a reasoning reply, then shows the approval menu and resumes" width="800" />
</p>

<p align="center"><sub>The keyless demo agent (<code>langstage-cli -a langstage_core.demo.tools:graph</code>), recorded by CI against the latest release. <a href="https://dkedar7.github.io/langstage-docs/stages/cli/">Docs for the terminal stage</a></sub></p>

## Every stage for your LangGraph agent

langstage-cli is the terminal stage of the **LangStage family**: write your agent once — any LangGraph `CompiledGraph` — and run it on every stage with the same spec string (`module:attr` or `path/to/file.py:attr`), the same `langstage.toml` config file, and the same `LANGSTAGE_*` environment variables.

| Stage | Package | Try it |
|---|---|---|
| Web app | [langstage](https://github.com/dkedar7/langstage) | `langstage run --agent my_agent.py:graph` |
| JupyterLab | [langstage-jupyter](https://github.com/dkedar7/langstage-jupyter) | `pip install langstage-jupyter`, then the chat sidebar in `jupyter lab` |
| Terminal | langstage-cli | **you are here** |
| VS Code | [langstage-vscode](https://github.com/dkedar7/langstage-vscode) | chat participant + stdio sidecar |
| Reference agent | [langstage-hermes](https://github.com/dkedar7/langstage-hermes) | `LANGSTAGE_AGENT_SPEC=langstage_hermes.agent:graph` on any stage |
| Shared core | [langstage-core](https://github.com/dkedar7/langstage-core) | AG-UI streaming bridge + config resolver behind every stage |

📖 **Full documentation:** <https://dkedar7.github.io/langstage-docs/>

### Serve over AG-UI

This surface's agent — any LangGraph `CompiledGraph` — can also be served over the [AG-UI protocol](https://github.com/dkedar7/langstage-core) as a standalone HTTP endpoint:

```bash
pip install "langstage-core[agui]"
langstage-agui --agent my_agent.py:graph
```

## Installation

```bash
pip install langstage-cli
```

Or install directly from GitHub:
```bash
pip install git+https://github.com/dkedar7/langstage-cli.git
```

## Quick Start

No agent or API key yet? See the CLI working in one command:
```bash
langstage-cli --demo "hello"
```

Point it at your own agent (any LangGraph `CompiledGraph`):
```bash
export ANTHROPIC_API_KEY="your_api_key"   # if your agent calls Anthropic
langstage-cli -a path/to/your_agent.py:graph
```

This launches an interactive conversation loop with your agent.

While the agent works, the spinner shows what it last reported with LangGraph's
`get_stream_writer()` (`⠧ checked 12/30 packages... 14s`), so a long tool doesn't look stuck.

## Usage

```bash
# Keyless demo agent — no API key, no agent of your own
langstage-cli --demo "Hello"

# Keyless demo of tool calls, reasoning and HITL: say "use a tool", "think" or "ask me"
# ("think" streams its chain of thought, dimmed under "✻ Thinking", before the answer)
langstage-cli -a langstage_core.demo.tools:graph "use a tool"

# Scaffold a runnable starter agent + langstage.toml (then just run it)
langstage-cli init

# Send a message directly to your agent
langstage-cli -a my_agent.py:graph "Hello, agent!"

# Specify a custom agent file
langstage-cli -a my_agent.py:graph

# Use a module path
langstage-cli -a mypackage.agents:chatbot

# Read message from a file
langstage-cli -f ./prompt.md

# Send piped input together with an instruction
git diff | langstage-cli -f - "Write a one-line commit message for this diff."

# Non-interactive mode (auto-approve tool calls)
langstage-cli --no-interactive

# Verbose output (node labels, tool arguments in full, a line per progress update; full
# traceback when a load or a turn errors)
langstage-cli -v

# Keyless demo agent (no API key needed)
langstage-cli --demo

# Print the resolved configuration: each value, its source, and the
# env var / langstage.toml key that sets it
langstage-cli --show-config

# Resume a previous conversation across separate invocations
langstage-cli "remember: my name is Kedar"   # a fresh, PERSISTED session
langstage-cli -c "what's my name?"            # continue this agent's most recent session
langstage-cli --list-sessions                 # list resumable sessions, with their agents
langstage-cli --resume <id>                   # resume a specific one
```

## Getting started with your own agent

```bash
langstage-cli --demo "hi"     # see the CLI work, keyless
langstage-cli init            # scaffold my_agent.py + langstage.toml (your own graph)
langstage-cli "hi"            # runs MY agent — no -a, no hand-editing
```

`init` writes a minimal, immediately-runnable starter agent (the stdlib `StateGraph`
example below — needs only `langgraph`, a base dependency) plus a `langstage.toml`
pointing at it, so the next `langstage-cli "..."` runs *your* graph. It refuses to
overwrite an existing `my_agent.py` / `langstage.toml` unless you pass `--force`.

## Resuming a session

Every invocation persists its conversation to a durable, per-workspace store so a later
run can pick it up — the terminal-agent continuity of Claude Code / Codex / Aider,
without you baking a checkpointer into your own graph:

- `--continue` / `-c` — resume the **most recent** session this agent made in this
  workspace and keep going. If there's no prior session, it just starts a fresh one.
  Another agent's sessions are skipped, so trying `--demo` and then your own graph in the
  same directory doesn't hand your graph the demo's conversation.
- `--resume <id>` — resume a **specific** session (ids come from `--list-sessions`; a
  bare `--resume` also lists them). A short prefix works if it's unambiguous; an
  ambiguous one is an error that lists the sessions it matches. Resuming another agent's
  session works but says so; one paused at another agent's approval is refused (exit `1`),
  since this agent can't answer it.
- `--list-sessions` shows which agent made each session (`-` for sessions saved before
  0.6.59, which `-c` still picks up).
- A plain run with no flag starts a **new** session that is still persisted, so it can be
  continued later.
- A session left paused at an approval (exit `2`) is resolved before a new message: the
  CLI says so, asks you (or auto-approves under `--no-interactive`), then sends your
  message. Without a terminal it exits `2` again and says the message was not sent.
- Opening a paused session with no message (`-c` or `--resume`, as the paused hint
  prints) asks the pending approval before the first prompt; the paused turn finishes
  and nothing new is sent.
- When parallel branches (two sub-agents, say) each pause for an approval, you are asked
  one at a time ("Approval 1 of 2") and the answers are sent together after the last.
  Leaving a menu leaves them all pending. `--no-interactive` approves them all.
- The approval card shows each value whole up to 1,000 characters. A longer one ends with
  `… (N more characters)`, and **Show full arguments** in the menu prints every value
  uncut (control characters still escaped).
- **Provide custom decision (JSON)** at the approval menu takes one decision for every
  pending action, such as `{"type": "approve"}` or `{"type": "reject", "message": "why"}`
  (a pasted `{"decisions": [...]}` list also works). The prompt shows the shapes the
  pending tool allows, and a decision it would refuse is caught before anything is sent.
- Approving your own `interrupt({"action": "send", ...})` returns `True` to the graph, and
  rejecting returns `False`, so `if interrupt(...):` works. Add
  `"allowed_decisions": ["approve", "reject"]` to the payload to get the decision list
  (`{"decisions": [{"type": "reject", "message": "why"}]}`) instead.
- For a plain `interrupt("What is your ZIP code?")`, type your answer and press **Enter**.
  Even `q` and `2` are text here. **Ctrl+C** or end of input leaves the turn paused.
  Only a shortened preview gets a menu so you can **Show full arguments** before answering.
  Values like `94110`, `true` and `null` reach the agent as strings. A complete JSON object
  or array (`{"a": 1}`, `["Alice", "B"]`) arrives as a dict or list.

State lives in `~/.langstage/sessions/<workspace-hash>.sqlite` (honoring
`LANGSTAGE_CONFIG_HOME`; override the whole location with `LANGSTAGE_CLI_SESSIONS_DIR`).
Persistence is on by default — disable it with `--no-persist`, `LANGSTAGE_PERSIST=0`, or
`[session] persist = false` in `langstage.toml`. A graph that compiles in its **own**
checkpointer keeps it (yours always wins); the CLI only supplies a durable one when your
graph has none. Then the CLI's store is not used: `/config` says so, `--list-sessions`
marks those sessions, and an in-memory checkpointer (`MemorySaver`) gets a note on stderr,
because nothing it holds survives the run. A pinned `[configurable] thread_id` now genuinely persists across runs.

`--continue` / `--resume` imply persistence over `LANGSTAGE_PERSIST` / `[session] persist`
(a CLI flag outranks them), but an explicit `--no-persist` on the same command line wins:
`langstage-cli --no-persist -c "..."` resumes the session **read-only** — the run sees the
prior conversation, but nothing is written back (no new turns, no index update, and no
store is created if none exists).

## Commands

In the interactive loop:
- `/help` (`/h`, `/?`) - Show this help message, or `/help <command>` for one command
- `/status` (`/s`) - Show session status (agent, thread, verbose, cwd)
- `/version` (`/v`) - Show version and the current agent
- `/config` (`/cfg`) - Show the resolved configuration, or set a runtime key: `/config [key] [value]`
- `/verbose` - Toggle verbose output, or set it explicitly: `/verbose [on|off]`
- `/history` (`/hist`) - Show recent conversation messages, optionally `/history [N]`
- `/clear` (`/c`) - Clear conversation history
- `/reset` (`/restart`) - Reset the session (clear history and start a new thread)
- `/quit` (`/q`, `/exit`) - Exit
- `!command` runs the rest of the line in your shell and prints the output. The agent doesn't see it
- **Tab** autocompletes commands
- **Ctrl+C** stops the running turn and keeps the conversation. At the prompt, press it twice to exit. A plain (`def`) tool that is already running can't be interrupted: it finishes in the background and its result is ignored
- At an approval menu, **↑/↓** or a number moves the highlight and **Enter** confirms; **Esc**, **q**, **Ctrl+D** or **Ctrl+C** leave it with the turn still paused (exit 2)

**Multi-line messages.** Paste a question with a traceback or a code snippet and it is
sent as one message, with its line breaks and indentation. Lines inside a paste are
never run as commands, so a pasted `/reset` or `!rm` is just text, and a snippet that
starts with a `"""` docstring is sent with its quotes. To type several lines
yourself, open a block with `"""`, write the lines, and close it with a line ending in
`"""`:

```
❯ """
… Explain this function:
…     def f(x): return x * 2
… """
```

A paste is recognized because its lines arrive together. If you type ahead while a turn
is still running, the lines you entered are sent together too.

## Environment Variables

```bash
# Agent location (path/to/file.py:variable_name or module:variable)
# (DEEPAGENT_AGENT_SPEC / DEEPAGENT_SPEC still accepted as deprecated aliases)
export LANGSTAGE_AGENT_SPEC="my_agent.py:graph"
langstage-cli

# Working directory
export LANGSTAGE_WORKSPACE_ROOT="/path/to/workspace"
```

## Configuration Files

`langstage-cli` reads TOML config from two locations and merges them
(project overrides global):

- **Global**: `~/.langstage/config.toml`
- **Project**: `langstage.toml` in the current directory or any ancestor

A legacy project `deepagents.toml` is still read as a fallback. The old global
`~/.deepagents/config.toml` is not (since langstage-core 1.0.80): it is the live config
of LangChain's `dcode`, so copy any LangStage settings out of it.

Precedence: CLI args > env vars > project TOML > global TOML > defaults.

**Relative paths in a TOML file resolve against that file's directory**, like a path in
`pyproject.toml`. A relative `[agent] spec` or `[workspace] root` in a project
`langstage.toml` means "relative to the project root", so the project runs the same from
any subdirectory. The same rule applies to the global file: a relative path there
resolves against `~/.langstage/`. So in the global config, use `~/...` or an absolute
path (or a `package.module:graph` spec), e.g. `spec = "~/agents/my_agent.py:graph"`.
A path from `-a` or an env var resolves against the directory you run the command from.
`--show-config` prints the resolved path. A file-path agent can import modules that sit
next to it, and a `package.module:graph` spec also finds a package in the project directory.

Example `langstage.toml`:

```toml
[agent]
spec = "my_agent.py:graph"

[workspace]
root = "."

[ui]
verbose = true

[configurable]
# seeds LangGraph RunnableConfig.configurable; keys your graph's context_schema
# declares also reach its nodes as runtime.context
thread_id = "my-thread"
```

## CLI Options

```
Usage: langstage-cli [OPTIONS] [MESSAGE]

Arguments:
  MESSAGE  Optional input to send to the agent immediately

Options:
  -a, --agent TEXT                Agent spec (path/to/file.py:graph or module:graph)
  -g, --graph-name TEXT           Graph variable name (default: "graph")
  -f, --file PATH                 Read message from a file (any extension), or from stdin
                                  with `-` (a MESSAGE can follow it)
  --interactive/--no-interactive  Handle interrupts (default: interactive)
  -v, --verbose                   Verbose output, with tool arguments in full
  --demo                          Run with the built-in keyless demo agent
  --show-config                   Print the resolved configuration and exit
  -q, --quiet                     Scriptable single-shot output: only the reply
  --verify                        Preflight the agent (one real turn); exit 0/1
  -c, --continue                  Resume this agent's most recent session for this
                                  workspace
  --resume [ID]                   Resume a specific session (bare: list them)
  --list-sessions                 List resumable sessions for this workspace
  --persist/--no-persist          Persist this session so it can be continued (default: on)
  --force                         For `init`: overwrite existing files
  --version                       Show the version and exit

Subcommand:
  init                            Scaffold my_agent.py + langstage.toml in the current dir
```

### Verifying an agent (CI gate)

`--verify` loads the configured agent and runs **one real turn**, exiting `0` if it
completed cleanly and non-zero otherwise — so you can gate on it in CI before
trusting an agent. It catches a missing key, a broken tool, or a non-runnable graph
that a static "it imports" check would wave through (it runs the same
`langstage-core` preflight every LangStage surface uses):

```bash
langstage-cli --verify -a my_agent.py:graph || { echo "agent broken" >&2; exit 1; }
```

### Scriptable output

A single-shot run (a `MESSAGE` argument or `-f/--file`) prints only the agent's
reply — no header, spinner, tool chatter, reasoning, timing, or color — as soon as its
output is **piped** (stdout isn't a TTY). Errors and diagnostics go to stderr, and so does
anything your agent module `print`s while it is being imported. When a turn ends on a
tool result with no assistant text after it (a `return_direct` tool), that result is the
reply. The process exits non-zero if the turn failed or left nothing to print, so a run
is safe to capture:

```bash
answer=$(langstage-cli --demo "say hi") || echo "run failed" >&2
echo "$answer"        # -> (demo agent) You said: say hi
```

Piped stdin works the same way. With no `MESSAGE` or `-f`, everything on stdin is sent
as **one** message, like `-f`. Lines starting with `/` are part of the message, not
commands. An empty `MESSAGE` or empty stdin is an error, not a silent no-op. A terminal
still gets the interactive REPL. On Windows that includes mintty / Git Bash, where stdin
is an MSYS pty pipe rather than a console. `<NUL` counts as empty stdin, not a terminal:

```bash
cat prompt.txt | langstage-cli --demo
```

To send piped input **and** a `MESSAGE`, add `-f -`. The agent gets the input, a blank line,
then your message:

```bash
git diff | langstage-cli -f - "Write a one-line commit message for this diff."
```

Without `-f -`, `MESSAGE` is sent alone and stdin is never read, so a run that inherits an open
stdin doesn't hang. If input was waiting there, a note on stderr says it wasn't used. A slow
command may not have written anything yet, and then there is no note.

Pass `-q/--quiet` to force the same clean output in a terminal. Set
[`NO_COLOR`](https://no-color.org) to any non-empty value to turn color off in a terminal
too; the layout and spinner stay, uncolored. With `TERM=dumb` (Emacs shell, `vim :!`)
the CLI sends no escape sequences at all: no color, a spinner that prints once, and an
approval menu you answer by typing a number.

### Exit codes

`langstage-cli` uses the exit codes every LangStage command line shares
([langstage-core ADR 0007](https://github.com/dkedar7/langstage-core/blob/main/docs/adr/0007-family-exit-codes.md)):

| Code | Meaning |
|---|---|
| `0` | success: the turn completed, `--verify` passed, `init` wrote its files |
| `1` | failure: no agent configured, the agent failed to load, the turn errored or produced nothing, `--verify` failed, `--resume` found no session, `init` refused to overwrite |
| `2` | paused on a human-in-the-loop interrupt: an approval is needed but stdin is not a terminal, or you left the approval prompt with **Exit** or Ctrl-C. `--no-interactive` auto-approves instead, unless the pending action doesn't allow approve, which also exits `2` |
| `64` | usage error: an unknown option or bad value, `--demo` with `-a`, `--continue` with `--resume`, `MESSAGE` with `-f FILE` (`-f -` is fine), an empty `MESSAGE` |

## Creating Your Own Agent

Your agent file just needs to export a compiled LangGraph graph — `langstage-cli`
runs **any** `CompiledGraph`. Your message goes in as the graph's `messages` input, and
the reply it renders is the graph's `messages` channel. A graph whose state has no
`messages` (say `{"query", "answer"}`) doesn't receive your text: a node that reads
`state["query"]` fails with `KeyError`, and one that tolerates the missing key runs and
the CLI prints its final state as JSON, with a note on stderr. To drive such a graph from
the CLI, give it a `messages` channel, or a first node that copies the last message into
`query`. `--verify` gives the same verdict as a run: it passes a turn that ends with
final state to show, and fails a turn with no message and no state (exit 1). Its probe
turn gets the same `[configurable]` keys from `langstage.toml` a run does, on a fresh
thread (a pinned `thread_id` is ignored).

A spec's inline `:name` (`app.py:prod`) wins over `-g` / `[agent] graph_name`;
`--show-config` reports the graph that runs, and a run notes the ignored name.

A minimal stdlib example (no extra deps):

```python
# my_agent.py — needs only langgraph (a base dependency)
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
```

To answer with a model, replace `respond` (this one needs `pip install langchain-anthropic`
and `ANTHROPIC_API_KEY`):

```python
from langchain.chat_models import init_chat_model

llm = init_chat_model("anthropic:claude-sonnet-4-6")

def respond(state):
    return {"messages": [llm.invoke(state["messages"])]}
```

Or a full deep agent (requires `pip install deepagents`):

```python
# my_agent.py
from deepagents import create_deep_agent

agent = create_deep_agent(
    name="My Agent",
    model="anthropic:claude-sonnet-4-6",
)
```

Leave out a `checkpointer`: the CLI adds a durable one, so `-c` and `--resume` can continue
the conversation.

Then run it:
```bash
langstage-cli -a my_agent.py:graph    # or :agent for the deepagents example
```

## Programmatic Use

Since 1.0, streaming runs through the shared core's in-process AG-UI adapter
(`pip install "langstage-core[agui]"`):

```python
import asyncio
from langstage_core import load_agent_spec
from langstage_core.agui import build_agent, iter_chunk_frames

agent = build_agent(load_agent_spec("my_agent.py:graph"))

async def main():
    async for chunk in iter_chunk_frames(agent, "Hello!", thread_id="s1"):
        if chunk.get("chunk"):
            print(chunk["chunk"], end="")

asyncio.run(main())
```

## License

MIT License - see LICENSE file for details.
