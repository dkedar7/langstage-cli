# Changelog

## 0.6.76 - 2027-01-01

### Added
- **`-f -` sends piped input together with your message** (gh #256):
  `git diff | langstage-cli -f - "write a commit message"`. The agent gets the input, a blank
  line, then the message. `-f -` on its own reads the message from stdin.

### Fixed
- **Runs at the same time in one directory keep the session list intact** (gh #258). Two runs
  that started together could wipe the list, so `-c`, `--resume` and `--list-sessions` forgot
  every earlier session, or one of them failed with `FileNotFoundError` before it reached the
  agent, or was never listed. Updates now take turns, a list that can't be read is moved aside
  instead of saved over, and a problem with the list never stops a turn. A list that an older
  version left with a stray ending is read again.
- **Piped input is no longer dropped without a word** (gh #256). With a `MESSAGE` and no
  `-f -`, stdin is still not read, but a note on stderr now says that its input wasn't used.
- **Smaller fixes** (gh #240):
  - The time shown after a turn leaves out how long you took to answer an approval.
  - When a graph's own question can't be asked, the hint says `--no-interactive` continues with
    an empty answer. It used to offer to auto-approve.
  - A piped reply that pauses for an approval ends with a newline, and text after an
    auto-approved action starts on its own line.
  - `/help` lists the `!command` shell prefix, and `--help` no longer says that
    `~/.deepagents/config.toml` is read.
- **An answer with a `q` or a digit in it is sent as you typed it** (gh #252, thanks to
  [@llllixin](https://github.com/llllixin) for the fix in #253). A graph's own question, such as
  `interrupt("Which city?")`, opened a menu that took the first keys as shortcuts, so
  `Albuquerque` quit the CLI and the rest went to your shell. Now you type the answer at the
  question and press Enter. Ctrl+C still leaves the turn paused.

### Docs
- The README has a node that calls a model, and its deep agent example no longer turns off `-c`.
  It also covers `!command`, full tool arguments with `-v`, and filling a `context_schema` from
  `[configurable]` (gh #240).

## 0.6.75 - 2026-12-29

### Changed
- **Rejecting a plain `interrupt({"action": ...})` no longer runs the action** (gh langstage
  #276). The approval menu resumed the graph with `{"decisions": [{"type": "reject"}]}`,
  which is true in `if interrupt(...):`, LangGraph's documented pattern. Reject now resumes
  with `False` and approve with `True`, as in every other LangStage stage. If your graph
  reads `interrupt(...)["decisions"]`, add `"allowed_decisions": ["approve", "reject"]` to
  the payload to keep the list. `interrupt_on` / `HumanInTheLoopMiddleware` approvals are
  unchanged. Needs langstage-core 1.1.0.

## 0.6.74 - 2026-12-28

### Changed
- **Ctrl-C in the REPL stops the running turn, not the session** (gh #229). It prints
  `⏹ Turn cancelled`, keeps what was already shown and returns to the prompt with the
  conversation intact. A second press while the turn is still stopping exits. At the
  prompt, Ctrl-C now needs a second press within two seconds to exit, so a press meant
  for the turn doesn't end the session; Ctrl-D and `/quit` exit as before. A `def` tool
  that is already running can't be interrupted, so the CLI says it is still going.
  Single-shot, `-q` and piped runs, and Ctrl-C at an approval, are unchanged.

## 0.6.73 - 2026-12-28

### Added
- **Progress updates** (langstage-core#282). What a tool or node reports with LangGraph's
  `get_stream_writer()` or `dispatch_custom_event` takes the place of "Thinking" on the
  spinner's line: `⠧ checked 12/30 packages... 14s`. It also shows while a tool runs,
  where there was no spinner. With `-v` each update also gets a line of its own. Piped
  and `-q` output is unchanged. Needs langstage-core 1.0.83.

## 0.6.72 - 2026-12-28

### Fixed
- **Parallel approvals can be answered** (gh #248). When two parallel branches each
  paused for an approval, Approve and Reject looped back to the same menu and
  `--no-interactive` exited 1. Each approval is now asked in turn ("Approval 1 of 2") and
  all the answers are sent together once the last one is given; leaving a menu leaves
  them all pending. `--no-interactive` approves them all. Needs langstage-core 1.0.79.

## 0.6.71 - 2026-12-26

### Fixed
- **The approval card no longer hides the end of a long argument** (gh #245). Each value
  was cut at 80 characters, so a shell command ending in `&& rm -rf …` could be approved
  without its end ever being shown. Values now show whole up to 1,000 characters; a
  longer one ends with `… (N more characters)`, and the menu offers **Show full
  arguments**, which prints every value uncut (control characters still escaped) and
  then asks again.
- **Resuming a paused session shows its approval straight away** (gh #244). The
  `… -c` command the paused hint prints opened a blank prompt; the approval came back
  only with the next message, which then ran as an extra turn. Opening a paused session
  with no message (`-c` or `--resume`, in a terminal) now asks the pending approval
  before the first prompt, finishes the paused turn, and sends nothing new.

## 0.6.70 - 2026-12-24

### Fixed
- **Tab autocompletes commands on Linux Pythons built with libedit** (gh #242), which
  includes every Python that uv downloads. The Tab binding was chosen by operating
  system, so those Pythons got GNU readline's `tab: complete`, which libedit ignores,
  and Tab did nothing. It is now chosen by the readline library actually loaded.

## 0.6.69 - 2026-12-17

### Fixed
- **The "Resume with:" hint names the agent when you gave it on the command line**
  (gh #238). After a run with `-a other_agent.py:graph` paused at an approval, the hint
  said `langstage-cli -c`. In a project whose `langstage.toml` names a different agent,
  that continued the toml agent's session (exit 0) and left the approval stranded. The
  hint now reads `langstage-cli -a other_agent.py:graph -c   (or --resume <id>)`, and
  `langstage-cli --demo -c` after `--demo`. An agent from the environment or
  `langstage.toml` still gets the bare `langstage-cli -c`.

## 0.6.68 - 2026-12-14

### Fixed
- **A pasted snippet that starts with a `"""` docstring is sent as one message**
  (gh #236). The paste opened a typed `"""` block instead: the REPL waited silently,
  added what you typed next (even `/quit`) to the message, and dropped the opening
  quotes. The `"""` fence now applies only to a single typed line; inside a paste it
  is text, quotes kept.

## 0.6.67 - 2026-12-13

### Fixed
- **Leaving an approval says the turn is paused and how to resume it** (gh #234).
  Esc, Ctrl-C, Ctrl-D or **Exit** at the approval menu exited 2 with no message, and
  the REPL just said `Goodbye!`, so a paused approval looked like a finished session.
  It now prints one line to stderr: `⏸ Turn paused at an approval (exit 2). Resume
  with: langstage-cli -c (or --resume <id>)`. When the session isn't saved
  (`--no-persist`, or an agent with its own in-memory checkpointer), it says the
  turn can't be resumed instead. In the REPL this line replaces `Goodbye!`.

## 0.6.66 - 2026-12-10

### Fixed
- **A pasted multi-line prompt is one message** (gh #232). The REPL read one line per
  turn, so pasting a question and its traceback sent one turn per line (one model call
  each), trimmed each line's indentation, and ran a pasted line starting with `/` as a
  command: a pasted `/reset` cleared the conversation. A paste now reaches the agent as
  one message, with its line breaks and indentation, and no line inside it runs as a
  `/` or `!` command. To type several lines yourself, open a block with `"""` and close
  it with a line ending in `"""`.
- **`/history` shows the reply text and the tool calls** (gh #231). For content-block
  replies (`ChatAnthropic`, reasoning models, the OpenAI Responses API), `/history`
  printed the Python repr of the block list, including the thinking signature. It now
  shows the reply's text and leaves out thinking. A turn that only calls a tool used to
  be an empty `Agent:` entry; it now names each call with its arguments, as
  `→ demo_lookup({"query": "..."})`.

## 0.6.65 - 2026-12-08

### Fixed
- **Links keep their URL in the terminal** (gh #228). A markdown link in the agent's
  reply, `[the release page](https://...)`, rendered as only the underlined text, so you
  couldn't see where it pointed; under `NO_COLOR` or `TERM=dumb` nothing showed a link
  was there. It now renders as `the release page (https://...)`, with the text
  underlined where color is on. A link whose text is its URL shows the URL once.

## 0.6.64 - 2026-12-02

### Fixed
- **`--resume <id>` and `-c` work with no agent configured** (gh #225). The
  `--list-sessions` hint `Resume with:  langstage-cli --resume <id>` failed with
  "No agent specified" for a session made with `-a` or `--demo`, and so did bare `-c`,
  though the session index has recorded each session's agent since 0.6.59. With no
  agent from `-a`, `LANGSTAGE_AGENT_SPEC` or `langstage.toml`, a resume now uses the
  agent recorded for that session (`-c`: the workspace's most recent one) and says so:
  `note: resuming with the session's recorded agent <agent>`. An explicit agent still
  wins. An unknown or ambiguous `--resume` id now gets its own error instead of
  "No agent specified". Sessions saved before 0.6.59 still need an agent.

## 0.6.63 - 2026-11-30

### Fixed
- **Every REPL turn works with OpenAI-compatible models** (gh #223). With an agent on
  `ChatOpenAI` (OpenAI, OpenRouter, vLLM, Ollama), every other interactive turn failed
  with `RuntimeError: Event loop is closed`: each turn ran on a new event loop that was
  closed afterwards, and the OpenAI SDK's cached client keeps its connections bound to
  the loop that opened them. Every turn of a session now runs on one loop. Ctrl-C, the
  abandonable worker threads (gh #192) and the durable session store are unchanged.

## 0.6.62 - 2026-11-29

### Fixed
- **The approval card shows a tool request's `description` in full, with its line
  breaks** (gh #221). With LangChain's `HumanInTheLoopMiddleware` (and deepagents'
  `interrupt_on`), the description you configure for a tool, such as a warning to the
  approver, was listed as one more argument: cut off at 80 characters, even with `-v`,
  and with its newlines shown as `\n`. It is now printed as text under the tool name,
  before the arguments, every line indented. Control characters other than newlines
  and tabs are still escaped. The middleware's default description
  (`Tool execution requires approval` followed by `Tool:` and `Args:` lines) only
  repeated the tool name and the arguments, so it is no longer shown; with a custom
  `description_prefix`, only the prefix is. Arguments keep their escaped, capped
  `name=value` rows.

## 0.6.61 - 2026-11-26

### Fixed
- **Approvals can be answered in a Git Bash / mintty terminal on Windows** (gh #219).
  The REPL ran there, but the arrow-key approval menu reads keys with
  `msvcrt.getch()`, which can't read a mintty pty, so the first approval exited 2. It
  now shows the typed menu instead: a numbered list and `Choose 1-N [1]:`. Type the
  number, or a word that starts one option's name (`a`/`approve`, `r`/`reject`,
  `e`/`exit`); Enter picks the first option, and `q`, Ctrl-C or end of input leave
  with exit 2, as before. The typed menu (also used on dumb terminals) accepts the
  same words everywhere. `NUL` and pipes still exit 2 (gh #217), and a real console
  keeps the arrow-key menu.

## 0.6.60 - 2026-11-25

### Fixed
- **On Windows, a run that needs an approval exits 2 when stdin is `NUL`, instead of
  hanging** (gh #217). `NUL` passes `isatty()`, so `langstage-cli "…" <NUL` (and Task
  Scheduler, services, CI runners, `subprocess.run(..., stdin=DEVNULL)`) reached the
  arrow-key menu, whose `msvcrt.getch()` reads the console and waited forever. The
  guard now checks that stdin is a console that can drive the menu, so these runs print
  `Error: approval required but stdin is not a terminal.` and exit 2, as a pipe does.
  A real console is unchanged, and a mintty / Git Bash pty still gets the same clean
  exit 2 at an approval.

## 0.6.59 - 2026-11-22

### Fixed
- **`-c` no longer hands one agent another agent's conversation** (gh #215). The session
  index recorded no agent, so `-a b.py -c` resumed agent A's session (tool calls and
  all) and nothing said so. Each session now records the agent that made it:
  `--continue` takes this agent's most recent session (sessions saved before this
  release still count), `--list-sessions` shows each session's agent, and
  `--resume <id>` of another agent's session notes it on stderr. Resuming a session
  that is paused at another agent's approval is refused with exit 1, where it used to
  drop the approval and stack a second message, exit 0.

## 0.6.58 - 2026-11-21

### Fixed
- **`--show-config` and `/config` show a bare `[agent] spec = "my_agent.py"` the way the
  run loads it** (gh #213). The run resolves that form against the `langstage.toml`'s
  directory, but the diagnostics printed it raw, so from a subdirectory they named a
  file that wasn't there. They now print the resolved path, as they already did for
  `my_agent.py:graph`, and expand a leading `~`.

## 0.6.57 - 2026-11-20

### Fixed
- **The approval menu never approves on a key that doesn't mean "approve"** (gh #211).
  The arrow-key menu ignored every key but the arrows, Enter and Ctrl-C, and opens with
  **Approve all actions** highlighted, so typing `3` then Enter to pick **Exit** (the
  numbering the `TERM=dumb` menu uses) approved the tool call. A digit `1`-`N` now
  moves the highlight to that option, and Enter confirms it. The menu shows its keys
  under the question.
- **Ctrl-D, Esc and `q` leave the approval menu** the way Ctrl-C does: exit 2, with the
  turn still paused. Ctrl-D used to redraw the menu, and Esc waited for a second byte,
  which swallowed the next keypress, so the first Ctrl-C after an Esc did nothing.
- **Keys typed quickly in the approval menu aren't dropped.** Each keypress read put the
  terminal in raw mode with a flush, which threw away anything already typed, such as
  the Enter of a quick `3`⏎. The read now switches modes without flushing.

## 0.6.56 - 2026-11-19

### Fixed
- **The custom decision prompt shows shapes the approval accepts, and catches the ones
  it would refuse** (gh #209). On the keyless demo's approval (`ask me`), the prompt
  hinted a bare `{"type": "respond"}`. Typing it got past the CLI's check, core then
  refused it (`respond needs a text "message"`), and the refusal came back as a failed
  turn that dropped you at the main prompt with the approval still waiting. The CLI
  only treated approvals with `review_configs` (LangChain's HumanInTheLoopMiddleware)
  as ones core checks; core checks any approval whose value has `action_requests`. The
  CLI now reads the graph's own pending value and applies core's test to it, so the
  hint shows `{"type": "respond", "message": "reply"}` and a missing message is refused
  in place: `... Nothing was sent; try again.`
- **A decision core still refuses brings the approval menu back.** Core refuses an
  invalid decision before resuming, so nothing was sent. The CLI used to print it as a
  turn error with "Re-run with -v" and return to the main prompt. It now shows the
  reason and asks the approval again.

## 0.6.55 - 2026-11-17

### Fixed
- **A typed answer to a plain `interrupt("…")` reaches the graph as the text you typed**
  (gh #206). The answer was tried as JSON first, so what the agent received depended on
  what you happened to type: `94110` arrived as an int and crashed an agent that called
  `.strip()` on the ZIP code it asked for, `true` arrived as a bool, `1e3` as a float,
  and `02139` as a string. `null` arrived as `None`, which LangGraph reads as "no
  answer", so the same question was asked again and the word could not be given. The
  answer is now sent as text, the way `input()` returns it, with quotes and surrounding
  spaces kept.
- **A structured answer is still possible** (gh #99): an answer that is a complete JSON
  object or array, such as `{"a": 1}` or `["Alice", "B"]`, is sent as that dict or list.
  Nothing else is decoded, so `[sic] yes` and `"quoted"` stay as typed. An agent that
  wants a number converts it, as it would with `input()`.
- The response prompt now says how the answer is sent, so it no longer looks like the
  main prompt.

## 0.6.54 - 2026-11-16

### Fixed
- **A scriptable run prints the tool result a turn ends on, instead of nothing with
  exit 0** (gh #204). With a `@tool(return_direct=True)` agent the tool result is the
  answer and no assistant text follows it. Quiet output (piped stdout, or `-q`) dropped
  it as tool chatter while the empty-turn check counted it as output, so
  `answer=$(langstage-cli ...)` captured an empty string, got exit 0 and saw nothing on
  stderr. Quiet output now prints the result the turn ended on as the reply. If several
  tools ran in that last step, each result gets its own line. Results the model went on
  to read are still left out, and a turn that has assistant text prints only that text,
  as before.
- **A quiet run that would print nothing exits 1 and says so.** In quiet mode only reply
  text reaches stdout, so only reply text now counts as output there. A turn that ends
  on a tool call nobody ran, on an empty tool result, on an empty message the model
  wrote after reading the result, or on reasoning alone used to exit 0 with empty
  stdout. It now reports `the turn produced no output` on stderr and exits 1, or prints
  the graph's final state as it already did for a graph with no message (gh #120). A
  terminal renders and exits as before: there the tool card is visible output.

## 0.6.53 - 2026-11-12

### Fixed
- **`--verify` forwards the `[configurable]` table from `langstage.toml`, as a run
  does** (gh #202). A run passes those keys to the graph (gh #57), but the `--verify`
  probe ran the bare graph. An agent reading `config["configurable"][...]` ran fine and
  failed the CI gate with `KeyError` (exit 1). The probe now builds the agent with the
  same config a run uses, minus `thread_id`: it keeps its own fresh thread, so a pinned
  `thread_id` is ignored. `[configurable]` is the only TOML table that reaches the
  graph, so run and `--verify` now see the same config.

## 0.6.52 - 2026-11-10

### Fixed
- **`--verify` gives the same verdict as a single-shot run for a graph with no
  `messages` channel** (gh #200). Since 0.6.x (gh #120) a run of a `{"query", "answer"}`
  graph prints its final state and exits 0, but `--verify` still failed it with
  `turn completed but produced no content (0 chars)`. When core reports a clean but
  empty turn, `--verify` now reads the graph's final state from the probe's thread and
  passes if it has non-`messages` values, with the same note on stderr. A turn with no
  message and no state still fails (exit 1), as a run does. The in-memory checkpointer
  the probe needs is removed afterwards, so the loaded graph is left as it was.

## 0.6.51 - 2026-11-06

### Changed
- **Approvals are checked and recovered by langstage-core** (core gh #227). Requires
  `langstage-core>=1.0.58`. A custom decision for LangChain's HumanInTheLoopMiddleware
  is now checked with core's `decision_problems`, the same rules core's resume path
  enforces, so the menu re-prompts with core's message (for example
  `decision 1 (send_email): type 'aprove' is not allowed; allowed: approve, reject`).
  Other interrupts still get the verb check, and the 0.6.50 menu filtering is unchanged.
- **The cli's own recovery of a stuck session is gone; core does it.** A session stuck
  on a refused answer (left by 0.6.48 or older) still recovers on the next `-c`. The cli
  used to clear the stuck step before core read the pending approval, which made
  ag-ui-langgraph fall back to its old resume wire and print
  `forwardedProps.command.resume is deprecated; ...` into the conversation. That log
  no longer appears.

## 0.6.50 - 2026-11-06

### Fixed
- **The approval menu offers only decisions the interrupt allows** (gh #197). "Approve
  all actions" and "Reject all actions" were always shown, so on LangChain's
  `HumanInTheLoopMiddleware(allowed_decisions=["approve", "edit"])` "Reject all" sent a
  decision the middleware refuses and the turn errored. Each is now shown only when
  every pending action allows it; "Provide custom decision (JSON)" and "Exit" are
  always there.
- **`--no-interactive` no longer sends an approve the action doesn't allow.** It stops
  with exit `2` and says which decisions are allowed, with nothing sent, so the session
  can be answered interactively.

## 0.6.49 - 2026-11-05

### Fixed
- **A mistyped custom approval decision no longer wedges the session** (gh #195).
  "Provide custom decision (JSON)" sent any valid JSON. When the agent refused it (a typo
  like `{"type": "aprove"}`, or the whole `{"decisions": [...]}` envelope), LangGraph kept
  that answer on the thread and replayed it on every later resume, so "Approve all
  actions" failed with the same error forever, and `-c --no-interactive` exited 1. The
  decision is now checked against the interrupt before it is sent: its `type` must be
  one the pending tool allows, and for LangChain's HumanInTheLoopMiddleware an edit
  needs `edited_action` and a respond needs a `message`. A refused decision says what is
  allowed and asks again with nothing sent. A pasted envelope is unwrapped (one decision,
  or one per action), and the prompt shows the allowed shapes.
- **A session already holding a refused answer recovers.** Before a resume, a thread
  whose interrupted step failed on its last answer gets a checkpoint with no new values,
  which drops the stale answer: the step runs again and takes the new one. A session
  wedged by an older version is answered normally on the next `-c`.

## 0.6.48 - 2026-10-26

### Fixed
- **A message sent to a session paused at an approval is answered, not dropped** (gh #191).
  `-c "msg"` or `--resume <id> "msg"` on a session left paused (exit 2) re-raised the old
  interrupt in the message's place: the message never reached the agent, and
  `--no-interactive` approved the old action and exited 0 without a word. The CLI now
  says the session is paused at an approval from its previous turn, resolves it the way
  this run resolves approvals (the prompt in a terminal, auto-approve under
  `--no-interactive`), then sends your message. Without a terminal it exits 2 and says
  the message was not sent. The same applies to the first message typed in a resumed REPL.
- **Ctrl-C stops a turn while a sync tool or node is running** (gh #192). LangGraph runs
  `def` tools on the event loop's thread pool, which was joined on the way out, so after
  Ctrl-C the CLI printed `Goodbye!` (or `Aborted!` only later) and then waited for the
  tool to return, however long that took. Turns now run on a pool of daemon threads that
  nothing waits for, so the process exits right away.
- **A mistyped option no longer suggests a hidden, deprecated flag** (gh #193). `--agnet`
  offered `--agui` and `--model` offered `--async-mode`/`--sync-mode`, flags kept only so
  old command lines still parse. Suggestions now come only from options in `--help`.

## 0.6.47 - 2026-10-24

### Fixed
- **Session ids are shown in a form you can tell apart and pass to `--resume`** (gh #188).
  `--list-sessions` and the ambiguous-prefix error cut every id to 8 characters, so pinned
  `[configurable] thread_id`s that share a prefix (`project-alpha`, `project-beta`) both
  showed as `project-`, and the full id was printed nowhere. A pinned id is now shown in
  full; an id the CLI minted (a UUID) is shown by its shortest unique prefix, 8
  characters or more. `/status` and the resume notes use the same form.
- **One Ctrl-C at a typed approval prompt exits 2** (gh #189). At the `TERM=dumb`
  numbered menu, the free-text reply prompt and the custom-JSON prompt, the first Ctrl-C
  was swallowed by `asyncio.run`'s SIGINT handler and only a second press exited. The
  prompts now read with Python's default handler in place, so the first press exits 2
  (paused), like the arrow-key menu and Ctrl-D.

## 0.6.46 - 2026-10-21

### Fixed
- **The "No agent specified" hint shows commands that work** (gh #186). Its usage lines
  left out `-a`, so `langstage-cli path/to/agent.py:graph` (as printed) sent the spec as
  the message and failed with the same error. They now read `langstage-cli -a ...`, and
  the hint also names `[agent] spec` in `langstage.toml` and `langstage-cli init`. When
  the message itself looks like an agent spec, the error says so and prints the command
  with `-a`.

## 0.6.45 - 2026-10-19

### Fixed
- **The tool-call card shows every argument** (gh #184). It showed only the first
  argument's value, so `add(a=17, b=25)` rendered as `add └─ 17` and other arguments
  were dropped, with `-v` too. A tool with several arguments now shows them all by name
  (`└─ to=alice, amount=1000000, currency=USD`), each value capped at 50 characters.
  `-v` shows the values in full. A tool with one argument still shows its bare value
  (`read_file └─ docs/a.md`). Names and values are escaped as before (gh #180).

## 0.6.44 - 2026-10-15

### Fixed
- **`TERM=dumb` gets plain text** (gh #182). A dumb terminal (Emacs `M-x shell` or
  `compile`, `vim :!`, serial consoles) shows escape sequences as literal text, but the
  CLI only checked `NO_COLOR`, so it still sent colors, the redrawn spinner, line clears
  and cursor hide/show. With `TERM=dumb` it now sends no escape sequences at all: no
  color, a spinner that prints `Thinking...` once instead of animating, and an approval
  menu that lists numbered options and takes a typed number (Enter picks the first;
  Ctrl-C or end of input exits 2, paused, as before). Other terminals are unchanged.

## 0.6.43 - 2026-10-14

### Security
- **Tool calls and tool results can no longer drive the terminal** (gh #180). The tool
  name (`● name`), the argument preview (`└─`) and the result preview (`↳`) were
  printed raw, so escape, carriage-return or OSC bytes in a tool argument or a tool
  result (a fetched page, a file, an MCP response) reached the terminal live: they could
  clear the screen, erase a line and print a forged `✓ Approved by policy` in its
  place, or set the window title. These lines now show control characters escaped
  (`\x1b`, `\r`), as the approval preview and the reasoning block already do,
  in the default and `-v` views. Text is escaped before it is truncated, so cutting a
  long argument can no longer leave half an escape sequence open. A turn error (and its
  `-v` traceback) and the `/history` view, which can quote tool output, are escaped
  the same way; their line breaks are kept. Ordinary text, including non-ASCII, is
  unchanged. Quiet and piped output still print only the reply.

## 0.6.42 - 2026-10-12

### Fixed
- **Reasoning is shown in the terminal** (gh #178). langstage-core sends a reasoning
  model's chain of thought (DeepSeek / Qwen / xAI `reasoning_content`, and the keyless
  demo's `think` turn) as its own `reasoning` frame, but the CLI had nothing that printed
  it, so only the final answer appeared, with or without `-v`. A terminal turn now shows
  the reasoning as it streams, dimmed under a `✻ Thinking` label, ahead of the answer.
  `-v` shows it with a `[node:reasoning]` prefix, next to the `[node]` reply lines. A
  new stretch of reasoning after text or a tool call gets a label of its own. Control
  characters in it are escaped, as in the approval preview, so it can't overwrite or
  forge a line. Quiet and piped output (`-q`, or stdout not a terminal) still print
  only the reply: reasoning is left out there, like tool calls.

## 0.6.41 - 2026-10-11

### Changed
- **Requires langstage-core 1.0.47**, so upgrading langstage-cli picks up two core fixes:
  - A turn resumed after an approval no longer re-sends what it said before it paused
    (1.0.46), so that part isn't shown twice.
  - The agent's own recursion limit is honored (1.0.47). Every agent, deepagents ones
    included, used to stop with `GraphRecursionError` after 25 steps.

## 0.6.40 - 2026-10-11

### Fixed
- **Agents using LangChain's standard approval middleware get the approval menu.**
  LangChain 1.x's `HumanInTheLoopMiddleware`, which deepagents' `interrupt_on` is built
  on, keys each request's tool `name`, next to `args`. The CLI only recognized `action`
  or `tool`. So it showed the generic "Provide a response" menu instead of Approve /
  Reject / custom decision, and labelled the request with its description, listing
  `name=<tool>` as if it were an argument. A request with `name` and `args` is now a
  tool review, labelled by its tool. `interrupt({"name": "Ada"})`, with no `args`, is
  still a generic question.

## 0.6.39 - 2026-10-11

### Fixed
- **Ctrl-C at the approval menu exits 2, not 0** (gh #174). Ctrl-C at
  "How would you like to proceed?" exited 0, "the turn completed", though nothing was
  approved and the run was left paused, so `langstage-cli ... && next-step` ran the next
  step on an aborted approval. It now exits `2` (paused), the same as choosing **Exit**.
  Ctrl-C or end of input at the line prompt after the menu does the same. In the REPL,
  leaving the menu either way now ends with `Goodbye!` instead of vanishing.
- **A JSON typo at "Provide custom decision (JSON)" no longer sends a reject** (gh #174).
  Invalid JSON printed the parse error and then sent a reject for every pending action.
  It now says nothing was sent and asks again. An empty line goes back to the menu.

## 0.6.38 - 2026-10-10

### Fixed
- **`NO_COLOR` turns color off in a terminal too** (gh #172). Color was only stripped on
  the quiet / piped path, so with [`NO_COLOR`](https://no-color.org) set a terminal session
  still got the colored header box, spinner and prompt. Any non-empty `NO_COLOR` now
  disables color on every path; an empty one is ignored, per the convention. The layout
  and spinner stay, and with color off the spinner clears its line with spaces instead of
  an erase-line escape.

## 0.6.37 - 2026-09-30

### Fixed
- **A closed stdin is the clean empty-stdin error** (gh #169). With fd 0 closed (`0<&-`, or a
  runner that spawns the CLI without an stdin) CPython sets `sys.stdin` to `None`, so the
  single-shot read raised `AttributeError` and printed
  `Error: AttributeError: 'NoneType' object has no attribute 'read'`. It now reads as empty,
  like `</dev/null`: `Error: no message on stdin (it was empty)`, exit 1.

## 0.6.36 - 2026-09-25

### Changed
- **Family exit codes (langstage-core ADR 0007): 0 ok, 1 failed, 2 paused on a HITL
  interrupt, 64 usage error.** Breaking for scripts that matched the old codes:
  - click usage errors (unknown option, bad `--stream-mode` choice, a missing `-f` file):
    `2` -> `64`. `2` now means only "paused".
  - `--demo` with `-a`, `--continue` with `--resume`, `MESSAGE` with `-f`, and an empty
    `MESSAGE`: `1` -> `64`.
  - An approval needed with stdin not a terminal: `1` -> `2`. Choosing **Exit** at the
    approval prompt: `0` -> `2`. The run is paused on input, not failed or finished.
  - Unchanged: `0` on success, `1` for no agent, a load error, a turn error or empty turn,
    a failed `--verify`, an unknown `--resume` id, and a refused `init`.
- The constants and click command class live in `langstage_cli.exit_codes`; `--help`
  lists the codes. No new langstage-core requirement.

## 0.6.35 - 2026-09-25

Deferred-backlog pass. Each fix has a regression test (`tests/test_deferred_pass.py`).

### Fixed
- **Streamed markdown is styled across token boundaries (gh #160).** The default render
  ran `render_markdown` on each streamed chunk, so a span split over tokens
  (`**very` / `important stuff**`) was never styled and the raw `**`, `*`, `` ` `` and
  `[](...)` showed. Rendering is now per line, the same unit `render_markdown` uses: plain
  prose still streams token by token, and from the first markdown character on a line
  the rest of that line is held until the line (or message) ends. The output matches
  rendering the whole reply at once.
- **`--help` no longer leaks a backspace byte (gh #158).** The `-a/--agent` spec-format
  list lacked the blank line Click needs before its `\b` no-rewrap marker, so the list
  was reflowed and a literal `^H` was printed.
- **`init` is a message when an agent is named (gh #121).** `langstage-cli --demo "init"`
  and `-a agent.py "init"` ran the scaffolder instead of sending `init` to the agent.
  Bare `langstage-cli init` still scaffolds.
- **`-f` reads non-UTF-8 prompt files (gh #144).** A file saved as Windows "ANSI"
  (cp1252) failed with a decode error. The file is read as UTF-8 (a BOM is dropped),
  then the locale's legacy encoding, then cp1252.
- **`-v` node labels are right with the durable session store (gh #152).** Requires
  langstage-core 1.0.37, whose node attribution no longer depends on async-checkpoint
  timing; with 1.0.36 the text before a tool call could be labeled with the tool's node.

### Docs
- README shows the keyless rich demo, `-a langstage_core.demo.tools:graph`, for seeing
  tool calls, reasoning and HITL without an API key (gh #143).

## 0.6.34 - 2026-09-25

Advertised-not-honored: each diagnostic now matches what the run does. Each fix has a
regression test (`tests/test_advertised_wave4.py`).

### Fixed
- **A graph with no `messages` channel no longer gives a silent empty turn (gh #120).**
  The README says the CLI runs any `CompiledGraph`, but a graph whose state is, say,
  `{"query", "answer"}` printed nothing and exited 0, while `--verify` failed the same
  turn. Such a turn now prints the graph's final state (minus `messages`) as JSON, with a
  note on stderr saying why. A turn with no message and no state to show is an error:
  `the turn produced no output (0 chars)`, exit 1 in single-shot, the same verdict as
  `--verify`.
- **An ambiguous `--resume` prefix says it is ambiguous (gh #124).** A prefix matching
  two or more sessions reported `no session matching`. It now reports
  `prefix '<p>' is ambiguous — it matches N sessions (...)` and lists the short ids.
  `sessions.match_threads()` returns every candidate.
- **Persistence diagnostics are honest when the agent has its own checkpointer
  (gh #128).** The CLI's store is never opened for such an agent, yet `--show-config`
  and `/config` printed its `.sqlite` path and `--list-sessions` listed the run as an
  ordinary session. Now `/config` reports `sessions_store = not used: the agent has its
  own checkpointer (<class>)`, `/status` says the same, `--show-config` (which doesn't
  import the agent) notes the store is unused in that case, `--list-sessions` marks the
  session, and resuming it prints a note that the CLI stored no history. An in-memory
  checkpointer (`MemorySaver`) gets a stderr note on each run, since nothing survives it.
- **`--show-config` reports the graph that runs when the spec names it inline
  (gh #129).** With `app.py:prod` and `-g staging` (or `[agent] graph_name`),
  `--show-config` printed `graph_name = staging` while `prod` ran. It now shows
  `graph_name = prod [spec :prod]` and marks the configured name as ignored; a run
  prints a one-line note when an explicit `graph_name` is dropped.
- **A misplaced spec key in `langstage.toml` is named in "No agent specified"
  (gh #148).** A top-level `spec`, an `[agents]` table or a typo'd `[agent] spce` was
  ignored, and the run and `--verify` failed with a bare error that pointed at the env
  var. The error now names the toml it read, lists the unknown keys (core's
  `config_issues()`), and shows where the spec goes.

## 0.6.33 - 2026-09-24

Surface-local correctness: single-shot input, the thread a turn runs on, the session
lifecycle, and the terminal markdown render. Each fix has a regression test.

### Fixed
- **Piped stdin is one single-shot message (gh #127).** With no `MESSAGE` and no `-f`,
  `cat prompt.txt | langstage-cli` fed stdin to the REPL one line at a time. A multi-line
  prompt became several turns, and a line such as `/quit` or `/clear` ran as a command.
  Now all of stdin is read and sent as one turn, the same as `-f`. A live terminal still
  gets the REPL. Empty stdin is an error (`no message on stdin`), not a silent no-op.
  On Windows, a mintty / Git Bash terminal counts as a terminal: its stdin is a pipe
  (`isatty()` is False), so the CLI checks the pipe's name for an MSYS / Cygwin pty.
  A real pipe (`echo hi | langstage-cli`) is still single-shot. `<NUL` / `</dev/null`
  is now treated as empty stdin, not a terminal. `isatty()` is True for `NUL`, so the
  CLI checks for a real console.
- **An explicit empty `MESSAGE` is an error, not "no message" (gh #123).**
  `langstage-cli -a agent.py "$MSG"` with an empty `$MSG` started the REPL even with
  `--no-interactive`, then hung on an open stdin or exited 0 without running a turn. It
  now exits 1 with `MESSAGE is empty`, the same as an empty `-f` file. A whitespace-only
  message is empty too.
- **`/clear` and `/reset` start a fresh thread for the next turn (gh #139).** They set a
  new thread id, and `/status` showed it, but the loop had read the id once at startup,
  so every later turn ran on the old thread with its full history. The thread id is now
  read on each turn. With persistence on, the post-clear thread is its own session, so
  `-c` resumes it.
- **Opening the CLI and quitting leaves no empty session behind (gh #150).** A session was
  recorded when the REPL started, so open-and-quit left a `(no message yet)` session. It
  was the newest, so the next `-c` resumed it instead of the real conversation. A session
  is now recorded by its first turn. The turn is recorded before it runs, so `-c` still
  finds a session whose first turn failed.
- **`LANGSTAGE_PERSIST` with an unrecognized value no longer turns persistence off
  (gh #151).** Any value outside `1/true/yes/on` meant "off", so `LANGSTAGE_PERSIST=enabled`
  disabled persistence, and `--show-config` credited `[env:LANGSTAGE_PERSIST]`. It now uses
  core's strict boolean rules: an unrecognized value prints the standard
  `note: ignoring malformed LANGSTAGE_PERSIST=...` line, and `[session] persist` or the
  default (on) decides.
- **The terminal markdown render is a small tokenizer instead of four layered regexes
  (gh #155, #156, #157, #161).** Fixes:
  - A `* item` bullet and `5 * 3` are no longer taken as italics. The bullet markers and
    `*` signs used to be deleted. Emphasis needs a non-space inside each delimiter, and it
    never spans lines.
  - Code spans are literal. `` `**kwargs` `` and `` `[a](b)` `` used to be styled, and the
    link case printed a broken escape (a literal `36m`).
  - Fenced code blocks (```` ``` ```` and `~~~`) render as blocks. The fence lines are
    dimmed, and the body is shown verbatim in the code color. Before, the fence was split
    into stray backticks and one colored inline span.
  - Nested emphasis keeps the outer style. In `**Important: *do not* delete**`, ` delete`
    is bold again. Also, `\*` is a literal `*`, and a link URL with parentheses
    (`.../Merge_sort_(algorithm)`) no longer leaves a stray `)`.

### Changed
- The REPL is no longer reachable through piped stdin (see gh #127 above). Tests that
  drive REPL commands through CliRunner use the new `repl_via_stdin` fixture.

## 0.6.32 - 2026-09-24

Adopts langstage-core 1.0.36 (floor raised from 1.0.28). Most of these fixes come from core,
so every LangStage surface gets them. The CLI deletes its local copies of that logic, and each
fix below has a regression test that exercises the CLI path.

### Fixed
- **A file-path agent can import its sibling modules (gh #145).** `-a agent.py:graph` with
  `from tools import ...` failed `ModuleNotFoundError: No module named 'tools'`, even when run
  from the agent's own directory. Core now puts the agent file's directory on `sys.path`, the
  same as `python agent.py`.
- **A `package.module:graph` spec finds a package in the project directory (gh #141).** It only
  worked for installed packages. The fallback resolves from the directory you ran the command
  in (for `-a` / `LANGSTAGE_AGENT_SPEC`) or from the `langstage.toml`'s directory (for
  `[agent] spec`). An explicit workspace `chdir` does not change that.
- **An agent attribute that holds a `str` is a clean error (gh #149).** Before, the string's
  *value* was loaded as a second spec, so `graph = "openai:gpt-4o-mini"` reported
  `Module 'openai' has no attribute ...`. Now the error is
  `TypeError: Agent spec '.../my_agent.py:graph' resolved to a str (...), not an agent.`
- **Import-time `print`s no longer leak into a captured reply (gh #136).** On the piped / `-q` /
  `-f` path, anything the agent module prints while it is imported goes to stderr, so
  `answer=$(langstage-cli ...)` captures only the reply.
- **A relative `[workspace] root` in `langstage.toml` resolves against the toml's directory
  (gh #132).** It used the cwd. From a subdirectory the agent ran in `sub/<root>`, and the CLI
  created that stray directory. A relative `[agent] spec` already worked this way (gh #116).
  Both now come from core.
- **`--show-config` and `/config` report a malformed `langstage.toml` as MALFORMED (gh #140).**
  They name the file and the parse error. Before, the output said "no langstage.toml found".
- **Turn-time agent errors honor `-v` (gh #153).** An exception inside a node or tool printed a
  one-line `Error: KeyError: ...`, with or without `-v`. Now `-v` prints the full traceback,
  including the user's file and line. Without `-v`, the error line says
  `Re-run with -v for the full traceback.`, the same as a load error. `-v` sets
  `LANGSTAGE_DEBUG` for the turn only. A value you set yourself is left alone.
- **HITL resumes no longer log `forwardedProps.command.resume is deprecated` or
  `failed to parse [legacy] resume_input as JSON` (gh #126, #137).** Core resumes over
  ag-ui-langgraph's standard `RunAgentInput.resume[]`, so neither warning is emitted. The CLI's
  substring log filter from gh #103 is deleted. It had stopped matching when upstream reworded
  the message.
- **A legacy `DEEPAGENTS_CONFIG_HOME` gets its one deprecation note (gh #154).** It moved the
  session store without any notice. The store location now resolves through core, so the
  legacy variable prints the same one-time note as every other `DEEPAGENT*` alias.
- **A message's text renders before its tool call, and each message starts its own block
  (gh #119).** Core emits a finished message's text before its tool calls. The CLI starts a
  new block when a content frame's `message_id` changes, so two messages from one node no
  longer run together (`First.Second.`). A tool result is never appended to an open text line.
- Output of agent- and config-supplied text (replies, tool previews, HITL labels, error lines,
  the config diagnostic) goes through `langstage_core.console.safe_print` / `safe_write`.
  A character the console can't encode is escaped instead of crashing the process.
- An in-process second run no longer fails with `ValueError: no active connection`. The
  per-turn durable saver is now bound to a copy of the graph. Before, it was set on the graph
  object, and a module-level graph cached in `sys.modules` (`--demo`, any `pkg.mod:attr` spec)
  kept the closed saver.

### Changed
- A relative path in the **global** `~/.langstage/config.toml` resolves against
  `~/.langstage/`. This is the same rule as for every TOML file (gh #133, resolved by design).
  Use `~/...` or an absolute path there. The README documents this.

### Removed
- `langstage_cli.config.toml_dir_for` and `cli._rebase_toml_file_spec`. Core's
  `HostConfig.toml_dir_for()` and its TOML-relative path resolution replace them.
- `cli._DropResumeJSONWarning` / `_quiet_agui_resume_json_warning` / `_AGUI_RESUME_JSON_WARNING`
  (the gh #103 log filter). Core no longer emits the warning.

## 0.6.31 - 2026-09-23

### Security
- **The HITL approval prompt now shows EVERY argument of the action being approved, not
  just the first value (gh #146).** `format_interrupt_request` previewed a tool-review
  `ActionRequest` with `get_tool_arg_preview` — the compact streaming preview, which returns
  only the first arg *value* — so approving `transfer_funds(to, amount, confirm)` showed
  `└─ alice` and hid `amount=1000000` / `confirm=True` (and every arg name). The approval
  path now renders all args as `name=value` (each value capped at 80 chars, never dropped;
  one field per line when the row would be long). Non-printable characters in a value
  (newlines, ANSI escapes) are shown escaped, so a tool arg can't break out of its line and
  forge prompt text above the Approve/Reject menu. The compact one-value preview on the
  streaming tool-call render is unchanged.
- **An `action` / `tool` label on a generic `interrupt({...})` no longer hides the rest of
  the payload (gh #159).** The label routed the dict to the ActionRequest branch, which read
  only `args` — so `interrupt({"action": "delete_file", "path": "/etc/passwd"})` asked the
  user to approve a bare `delete_file`, while the same dict *without* the label rendered in
  full. Every sibling field is now shown alongside the label (and alongside `args` when
  both are present). The same rule now applies to a `description` / `question` /
  `message` / `prompt` headline (its sibling fields are listed under it), and a label-less
  dict too long for the one-line JSON repr lists every field instead of being cut off
  mid-payload. Resume semantics (#99) are unchanged.
- **Agent-supplied labels in the HITL prompt are escaped too.** The tool name, the
  `question` / `description` / `message` / `prompt` headline, a bare-string
  `interrupt("...")`, and every field name now go through the same escaping as argument
  values, so a label carrying a newline + a fake `Approve? [y/N]` line or an ANSI escape
  (e.g. `\x1b[2K` to erase a line) can no longer forge prompt text. A multi-line question
  now renders on one line with a visible `\n`.

### Fixed
- **`--no-persist` is honored with `--continue` / `--resume`: the session resumes
  read-only (gh #147).** `--continue` / `--resume` forced persistence on unconditionally,
  so an explicit `--no-persist` on the same command line was silently dropped — the
  "don't save this" turn was written to the durable store, indexed, and resumable later
  (and on a fresh workspace, the store was created). Now the explicit flag wins: the run
  reads the prior session from a throwaway snapshot of the store (so it sees the full
  checkpoint, including a pending interrupt), prints `resuming session <id> read-only —
  this run will not be saved`, and writes nothing back — no appended turns, no index
  update, no store created. With nothing to resume it's a plain ephemeral run. Only the
  explicit CLI flag has this effect: `LANGSTAGE_PERSIST=0` / `[session] persist = false`
  are lower-precedence than the `--continue` / `--resume` CLI flags, which still imply
  persistence over them. Documented in the README and `--help`; `/status` reports
  `Persist: off (--no-persist: read-only resume, nothing saved)`.

## 0.6.30 - 2026-08-08

### Fixed
- **A relative `agent.spec` in `langstage.toml` now resolves against the toml's own
  directory, so an `init`-scaffolded project runs from any subdirectory (gh #116).**
  Config discovery walks UP ancestor dirs to find `langstage.toml` (a project-root
  concept, so you can run the CLI from anywhere in your project), but a relative
  `agent.spec` in it — exactly what `init` scaffolds (`spec = "my_agent.py:graph"`) —
  was resolved against the process **cwd**. So the moment you ran from a subdirectory the
  spec was looked up under that subdir and crashed `Agent file not found`, even though
  `--show-config` (walking up correctly) reported the spec resolved. A relative spec that
  came from a discovered `langstage.toml` now rebases onto **that toml's directory** (the
  project root) before loading — the same way a path in `pyproject.toml` / `tsconfig.json`
  resolves relative to the config file — so the project runs identically from its root and
  any subdirectory. A spec from `-a` / `LANGSTAGE_AGENT_SPEC` keeps its cwd-relative base
  ("the file is where the user typed the command", gh #30); only toml-sourced relative
  specs change base. The `path:attr` split stays Windows drive-letter safe (`C:\x.py:graph`).
- **A wrong-type agent object now shows `build_agent`'s clean `TypeError` on the default
  persist-on run path, not a cryptic `AttributeError: 'X' object has no attribute
  'checkpointer'` (gh #117).** When the resolved agent isn't a compiled graph (`graph =
  None`, a dict, an int — a placeholder, a construction that fell through, or `-a` pointed
  at the wrong attribute), the default path attaches the durable `AsyncSqliteSaver` (#102)
  by setting `graph.checkpointer` **before** `build_agent` validates the graph — so the
  attribute-set raised first and leaked an internal `AttributeError`. `--verify` and
  `--no-persist` already reached `build_agent`'s actionable `TypeError: build_agent expected
  a compiled LangGraph graph (CompiledStateGraph) ... but got NoneType.`; the default config
  (which every user hits) now does too. The durable saver assignment is guarded exactly like
  the non-durable `_ensure_checkpointer`, so a valid graph is unaffected and the wrong-type
  object falls through to the one clean validator message.

## 0.6.29 - 2026-08-06

### Fixed
- **`--show-config` no longer flags the documented `[session] persist` key as an "unknown
  TOML key" (gh #112).** `langstage-core` 1.0.32 added unknown-TOML-key detection
  (`HostConfig.unknown_toml_keys()`, surfaced in `--show-config`), which flags any TOML key
  that maps to no config field. `persist` is resolved out-of-band by `_resolve_persist`
  (flag > `LANGSTAGE_PERSIST` > `[session] persist` > default-on), so it isn't a `CodeConfig`
  dataclass field — and the detector wrongly listed the documented, honored `session.persist`
  under "unknown TOML keys (ignored - a typo or wrong table?)", in the very same output that
  attributed `persist = ... [toml (session.persist)]` to it. `CodeConfig._TOML` now registers
  `session.persist` in the known-key set so it stops being false-flagged. It's a map entry,
  not a field, so `persist` stays resolved out-of-band and rendered by its own block (no
  double-render). A genuine typo like `[session] perssist` (or any unknown table) is still
  flagged — the detector isn't disabled, only the false positive is removed.

## 0.6.28 - 2026-08-03

### Fixed
- **`/history` no longer errors in the default persist-on config (gh #106).** Since
  persistence went on by default (#102), the durable checkpointer is the async-only
  `AsyncSqliteSaver`, opened inside each turn's own event loop and closed when the turn
  ends. `/history` still read state via the **sync** `graph.get_state`, which against that
  async, already-closed saver scheduled `aget_tuple` as a never-awaited coroutine and
  surfaced `Could not retrieve history: Event loop is closed` plus a `RuntimeWarning` —
  every user hit it on a normal run (it only worked under `--no-persist`). `/history` now
  reads through the async API on a freshly-opened saver over the same SQLite file (mirroring
  the run loop), so it renders the conversation on a persist-on run; the sync path still
  serves the in-memory (`--no-persist`) case.
- **`--show-config` names the env var you actually set for `DEEPAGENT_SPEC` (gh #107).** A
  value supplied through the oldest legacy alias `DEEPAGENT_SPEC` was labelled
  `[env:DEEPAGENT_AGENT_SPEC]` — the canonical-legacy key the resolver copies it onto, a
  var absent from the environment — contradicting the command's own stderr deprecation note.
  The `[source]` column now reports `[env:DEEPAGENT_SPEC]`, matching the note and the
  source-accuracy fixes already done for TOML files (#101) and CLI flags (#20).
- **A load/top-level exception with an empty message is no longer a blank, typeless
  `Error:` (gh #109).** A bare `assert`, `raise NotImplementedError`, or `RuntimeError()`
  has an empty `str(e)`, so the top-level handlers printed just `Error:` — no class, no
  hint. They now name the exception class (`Error: NotImplementedError`) and point at `-v`
  for the traceback, matching the runtime turn-error path.

### Added
- **`--show-config` surfaces the session/persistence config (gh #108, finishes #102 item
  3).** Persistence — a headline feature, on by default with a full
  `--persist/--no-persist` > `LANGSTAGE_PERSIST` > `[session] persist` > default chain —
  was visible only in interactive `/status`, never in the scriptable `--show-config`.
  `--show-config` now shows the resolved `persist` value with its `[source]`, the
  `(env: LANGSTAGE_PERSIST, toml: session.persist)` hint, and the store path when on (in
  both on and off states, so the off-switch is verifiable). Interactive `/config` appends
  the identical block, so the two diagnostics can't disagree.

## 0.6.27 - 2026-07-31

### Added
- **First-class cross-invocation session persistence — `--continue` / `--resume` (gh #102).**
  Every `langstage-cli` run used to be amnesiac: memory lived only for one process (an
  in-memory checkpointer), so the second command in a workflow couldn't see the first.
  The CLI now attaches a durable, per-workspace checkpointer **itself** — no user-supplied
  saver, no graph edits — so a fresh run is persisted and a later run can resume it:
  `--continue`/`-c` resumes the most recent session for the workspace (and starts fresh,
  with a note, if there is none); `--resume <id>` resumes a specific thread (exact id or an
  unambiguous prefix; a bare `--resume`, like `--list-sessions`, lists them); a plain run
  starts a new-but-persisted session. `--continue` and `--resume` are mutually exclusive.
  State lives at `~/.langstage/sessions/<workspace-hash>.sqlite` (honoring
  `LANGSTAGE_CONFIG_HOME`; override the whole location with `LANGSTAGE_CLI_SESSIONS_DIR`),
  with a small JSON index (thread id, timestamps, first-message snippet) driving `--continue`
  and `--list-sessions`. Persistence is on by default (disable via `--no-persist`,
  `LANGSTAGE_PERSIST=0`, or `[session] persist = false`); a graph that brings its own
  checkpointer keeps it (yours always wins), and a pinned `[configurable] thread_id` now
  genuinely persists across runs. Because the AG-UI streaming path is async-only — langgraph's
  sync `SqliteSaver` raises `NotImplementedError` for the async checkpointer methods the graph
  invokes — the durable saver is the async-native `AsyncSqliteSaver` over the same SQLite file,
  opened and closed within each turn's own event loop (its aiosqlite connection can't cross
  loops); `/status` surfaces persistence state and the store path. Adds a
  `langgraph-checkpoint-sqlite` dependency.
- **`langstage-cli init` scaffolds a runnable starter agent + `langstage.toml` (gh #104).**
  Bridges the gap between `--demo` ("see the CLI work") and "run *my* graph": `init` writes a
  minimal, immediately-runnable `my_agent.py` (the README's keyless stdlib `StateGraph`
  example — needs only `langgraph`, a base dependency) plus a `langstage.toml` wired to it, so
  the very next `langstage-cli "..."` runs the user's own graph with no `-a` and no
  hand-editing. It refuses to overwrite an existing `my_agent.py` / `langstage.toml` unless
  `--force` is passed, and prints exactly what it wrote plus the next step.

### Fixed
- **`--show-config` now attributes each merged TOML value to the file it ACTUALLY came from
  (gh #101).** When a global `~/.langstage/config.toml` and a project `langstage.toml` were both
  present and merged, the resolver stamped **every** TOML-sourced value with the last file it read
  (the project file), so a value set only in the global config was mislabelled
  `[toml (langstage.toml)]` — sending a user debugging "where did `workspace_root` come from?" to
  the wrong file. Merge/precedence were always correct; only the displayed source filename lied.
  The CLI now post-processes the resolved provenance, walking the same files in merge order
  (project wins on conflicts) and relabelling each value with the highest-precedence file that
  actually defines its key. A cli-local fix — it corrects the source map the shared resolver
  produced without touching core.
- **A free-text `interrupt()` resume no longer leaks an `ag_ui_langgraph` WARNING to the console
  (gh #103).** On the interactive HITL path, answering a plain-string `interrupt(...)` with free
  text made the bundled `ag_ui_langgraph` dependency log `failed to parse resume_input as JSON,
  treating as string (...)` at WARNING on **every** response — an error-looking line printed right
  above the (correct) answer, in default interactive mode, on the CLI's headline HITL feature. The
  resumed value was always right; it was pure confusing noise. The CLI now installs a surgical
  `logging.Filter` that drops **only** that one benign record on the emitting `ag_ui_langgraph`
  logger during the interactive resume, so no other warning is ever hidden. cli-local by design —
  the CLI owns its console UX, so no global logging filter lands in core.

## 0.6.26 - 2026-07-26

### Fixed
- **A generic `interrupt(value)` now resumes with the RAW value the user provides, so
  `name = interrupt("What is your name?")` gets the answer back instead of an approval
  envelope it never asked for (gh #99).** #82 / #95 fixed DISPLAYING a generic
  `interrupt(...)`; this closes the matching RESUME gap. The CLI built the resume payload
  unconditionally as `{"decisions": [...]}` — the deepagents tool-REVIEW protocol — and forwarded
  it verbatim as `command.resume`, which becomes the return value of `interrupt()`. So the
  canonical LangGraph "collect input from a human" pattern received
  `{"decisions": [{"type": "approve"}]}` and produced the visibly wrong
  `Hello, {'decisions': [{'type': 'approve'}]}!`; even "Provide custom decision (JSON)" wrapped the
  typed value inside the envelope, leaving no workaround. The resume now branches on the same signal
  #82/#95 use to render: a deepagents tool-review interrupt (an `action_request` dict keyed `action`,
  or the legacy `tool`) keeps the `{"decisions": [...]}` envelope unchanged, while a generic / scalar
  `interrupt(value)` — a bare string (the `"What is your name?"` form) or a plain dict without an
  action key — resumes with the raw value the user enters, UNWRAPPED (JSON is parsed when it parses, so
  a number / list / dict survives; otherwise the text is used verbatim as a string). Under
  `--no-interactive`, where nobody can supply the requested value, a generic interrupt resumes with an
  empty value rather than injecting a fake approval — keeping the "run to completion" contract without
  handing the agent a decision it never mentioned.

## 0.6.25 - 2026-07-25

### Fixed
- **Bare `/config` now renders the LIVE configuration, so after a runtime change it agrees with
  `/status`, the single-key `/config <key>` read, and its own `✓ Set` line instead of
  contradicting all three (gh #97).** The full-table `/config` view printed
  `_resolved_config_report` — a string snapshotted at startup and never updated — while every
  other reader and setter uses the live `context`: `/config verbose on` sets `context["verbose"]`,
  `/config verbose` and `/status` read it back, and `/reset` mutates
  `context["config"]["configurable"]["thread_id"]`. So after `/verbose on` the table still showed
  `verbose = False [default]` even as `/status` said `on` and `/config verbose` said `True`, and
  after `/reset` it kept printing the pre-reset `thread_id`. Worse, the frozen string carried a
  wrong **source** label — `[default]` for a value the user had actually overridden — so a user
  who set a value and re-ran `/config` to confirm saw it reported as unset and could reasonably
  conclude the set had silently failed. Bare `/config` now RE-RENDERS the one `describe()`
  diagnostic (the same renderer `--show-config` uses) from the `CodeConfig` resolved at startup,
  overlaid with live state: `verbose` from `context["verbose"]` (relabelled `[override]`, never
  `[default]`, when it differs from the resolved value) and the live `[configurable]` values (so a
  `/reset` thread_id shows through). Crucially this RE-RENDERS the startup-resolved cfg — whose
  per-field provenance is frozen — rather than RE-RESOLVING, so it still can't pick up the
  `LANGSTAGE_WORKSPACE_ROOT` that `apply_workspace()` self-publishes: the #64 fix holds and the
  no-mutation startup table stays byte-for-byte identical to `--show-config`. Same
  "two provenance views disagree" family as #64 / #66 / #79, now closed for the full `/config`
  table. `--show-config` (the non-interactive flag) is unaffected.

## 0.6.24 - 2026-07-25

### Fixed
- **A plain-string `interrupt("Approve deleting X?")` — the canonical LangGraph HITL form — now
  shows the human what they're approving, instead of "(no action details provided)" (gh #95).**
  The approval menu dropped the payload of a bare-string/scalar interrupt (dict payloads rendered
  fine), so a confirmation like `interrupt("Approve deleting ALL files in /home?")` asked the user
  to Approve/Reject blind — defeating the point of HITL. The renderer already handled a scalar
  (`format_interrupt_request` returns `str(action)`); the payload was dropped upstream in
  `langstage-core`'s `on_interrupt` handler, which `json.loads()`'d the string, failed on a
  non-JSON question, and fell back to an empty request. Fixed in **langstage-core 1.0.28** on the
  chunk wire the CLI consumes; this raises the floor to `>= 1.0.28` so a fresh install gets it.

## 0.6.23 - 2026-07-23

### Fixed
- **`-q/--quiet` and the non-TTY auto-quiet now apply when the message arrives on piped
  stdin (gh #93).** `-q` is documented to suppress the header, spinner, tool chatter,
  timing, and color and emit only the agent's reply, and #53 wired the same auto-quiet
  for a non-TTY stdout so a piped run is clean without any flag. That contract held for a
  single-shot run — a `MESSAGE` arg or `-f/--file` — but not for the most idiomatic pipe
  form, `echo "hi" | langstage-cli --demo -q`: a stdin message is read by the interactive
  loop, which honored neither `-q` nor the `stdout.isatty()==False` gating, so it still
  emitted the `····` separator rules, the `❯` prompt row (with `\x01\x02` bracketed-paste
  bytes), the `Nms` timing line, and a trailing `Goodbye!` — ~380 bytes of chrome around a
  25-byte reply. Two root causes: (1) the auto-quiet formula keyed only off a `MESSAGE`/
  `-f`/`--verify` single-shot, so a stdin-fed run never triggered it; and (2) the
  interactive loop applied no quiet gating at all. Both are fixed. The auto-quiet gate is
  now "stdout is not a TTY **and** the input is non-interactive" — a single-shot arg/file/
  verify **or** piped (non-TTY) stdin — and the conversation loop suppresses its
  separators, prompt, timing line and `Goodbye!` under `_QUIET`, so a piped message
  produces byte-identical output to the `-q "msg"` arg path (only the reply). The
  interactive-loop path is kept (not rerouted to single-shot) deliberately: piped stdin
  can still carry multiple lines and slash commands — `printf 'hi\nbye\n' | langstage-cli`
  runs two clean turns, and `echo /config | langstage-cli` still drives the command — each
  turn now just renders on the scriptable path. A live terminal session (stdin **is** a
  tty, no `-q`) is unchanged: it keeps its header, separators, prompt, timing and farewell.

## 0.6.22 - 2026-07-23

### Fixed
- **Tool calls and tool results now render for a non-token-streaming agent (gh #91).** An agent
  whose messages are produced without token streaming — a custom node calling `model.invoke()`, a
  non-streaming provider, a rule-based node (the "Creating Your Own Agent" shape) — delivers its
  turn via the AG-UI snapshot path, and `langstage-core`'s snapshot handler yielded text only: the
  `● tool_name` / `↳ result` the CLI renderer already knows how to draw never arrived, and a
  tool-call-only turn rendered nothing while `--verify`/the exit code reported success. The root
  cause and fix are in `langstage-core`; this release raises the floor to **>= 1.0.24**, which
  emits `tool_calls`/`tool_result` on the snapshot wire, so `print_chunk` renders them. (Tool
  frames remain intentionally suppressed in the quiet/scriptable single-shot path, where stdout
  carries only the reply text — that "tool chatter" contract from 0.6.20 is unchanged.)
- **README: `/status` no longer documents a "sync/async mode" field (gh #90).** 0.6.21 removed that
  line from the runtime (#88) and updated the CLI Options table and the `[ui] async_mode` example,
  but missed the `/status` entry in the Commands list — so the docs still advertised a field the
  command hasn't shown since 0.6.21. Corrected to `agent, thread, verbose, cwd`.

## 0.6.21 - 2026-07-19

### Changed
- **`--async-mode`/`--sync-mode` and `--agui` are deprecated — they were no-ops advertised as
  features (gh #88).** CHANGELOG 0.6.0 (ADR 0003) said the `--agui`/`--async`/`--stream-mode` flags
  were accepted-and-ignored *"for one release"*. `--stream-mode` was duly retired in #62;
  `--async-mode`/`--sync-mode` and `--agui` were still shipping **20 patch releases later**, still
  inert, and still presented as working controls. Root cause is that ADR 0003 collapsed every turn
  onto the single async AG-UI path (`run_single_turn_agui` → `agui_stream.agui_stream_updates` →
  `core.agui.iter_chunk_frames`), leaving no second behavior for either flag to select: `use_async`
  was resolved, stored in the session context, and read in exactly three places — `/status`,
  `/config`, and `--show-config` — **all display-only**, with no `if use_async:` branch anywhere in
  `run()`, so `--sync-mode` and `--async-mode` produced byte-identical output; `use_agui` was passed
  into `run()` and never read at all. `--agui`'s help text was additionally describing a mechanism
  that no longer exists ("instead of the built-in event parser" — since langstage-core 1.0 the AG-UI
  adapter *is* the only path, and the `[agui]` extra has been a redundant alias since 0.6.1). Rather
  than wire a dead knob up to something invented, both are now retired with the same posture
  `--stream-mode` got: hidden from `--help`, dropped from the README (the CLI Options row and the
  `langstage.toml` `[ui] async_mode` example), omitted from `--show-config`, removed from `/status`
  (the "Mode: async/sync" line, which reported a distinction the runtime does not have) and from the
  `/config` key map, no longer resolved from `[ui] async_mode`, and accepted-and-ignored on the CLI
  (so an existing `--async-mode` / `--agui` invocation doesn't hard-error) with a one-line
  deprecation notice. An existing `langstage.toml` that still sets `[ui] async_mode` keeps loading
  untouched — the key is simply ignored, never an error, since a config file that suddenly failed to
  resolve would be a worse regression than the dead knob it retires. No streaming behavior changes.
  New tests assert the flags are gone from `--help`/`--show-config`/`/status`/`/config`, that each is
  still accepted with a notice, and that a TOML carrying the retired key still loads.

## 0.6.20 - 2026-07-18

### Fixed
- **The interactive conversation loop erased every agent reply on a real terminal (gh #84).** The
  headline documented workflow — `langstage-cli --demo` / `-a my_agent.py:graph` — showed the user
  their own prompt and the timing line with the agent's answer *missing*. `run_single_turn_agui()`
  stops the spinner twice per turn: once on the first chunk (correct — that clears the "Thinking…"
  animation) and again in a `finally`, which exists so a turn that streams no chunks at all still
  clears the line instead of leaving a dangling "Thinking…". But `Spinner.stop()` ends with
  `print("\r\033[2K")` — CR plus "erase entire line" — and the reply is streamed with `end=""` and
  never terminated by a newline, so by the time the `finally` ran the cursor was parked on the
  *reply's* last line and the second clear wiped it; `print_timing()` then wrote over where the reply
  had been. A one-line reply — the common case — vanished entirely, and a multi-line reply lost its
  last line, confirming a single current-line `CSI 2K`. This never reproduced in single-shot, piped,
  or `--quiet` runs because those have no spinner (`spinner = None if _QUIET else …`), which is
  exactly why the existing suite and the README one-liner looked healthy while the primary
  interactive feature was unusable. `Spinner.stop()` is now idempotent — it emits its line-clear at
  most once per run, reset on `start()` — so the useful first clear and the no-chunk safety net both
  survive while the redundant second call becomes a no-op. Regression tests replay the emitted byte
  stream through a minimal VT model (CR / `CSI 2K` / newline) and assert the reply is still on the
  rendered screen, since `pty.fork()` is Unix-only and a stopped-twice assertion would only couple to
  the implementation.
- **Human-in-the-loop approval crashed with a cryptic `Error: (25, 'Inappropriate ioctl for device')`
  on a non-TTY, after leaking the approval menu to stdout (gh #86).** In default interactive mode, an
  agent raising a LangGraph `interrupt(...)` under a piped / CI / cron run — the scriptable context
  the README actively promotes (`answer=$(langstage-cli -a my_agent.py:graph "do X")`) — hit
  `get_key()`, whose Unix branch calls `termios.tcgetattr(fd)` with no `sys.stdin.isatty()` guard;
  `tcgetattr` raises on a non-terminal, surfacing as a raw errno with no hint that `--no-interactive`
  exists. Compounding it, `select_option()` printed the prompt, the `\033[?25l` cursor-hide escape,
  and all four menu options to **stdout** *before* ever reading a key — corrupting the very stream a
  piped single-shot run is contractually supposed to fill with only the agent's reply. The CLI
  already detected a non-TTY for the quiet/scriptable decision; that detection simply was not applied
  to the approval path. `handle_interrupt_input()` now checks stdin **before anything is printed** and
  exits `1` with an actionable message on stderr (`Error: approval required but stdin is not a
  terminal. / Re-run with --no-interactive to auto-approve pending actions.`), leaving stdout
  untouched. It deliberately does *not* silently auto-approve: `interrupt()` is a request for human
  review, so approving an action nobody saw is a worse failure than stopping — `--no-interactive`
  remains the documented, explicit opt-in and its behavior is unchanged. Both call sites now share one
  `_is_a_tty()` helper that never raises on a closed or replaced stream.

## 0.6.19 - 2026-07-16

### Fixed
- **The HITL approval prompt rendered nothing useful for a *generic* LangGraph `interrupt(...)`
  (gh #82).** #69 wired the deepagents `ActionRequest` shape (tool name under `action`), but the
  renderer still assumed *every* interrupt was that shape, so an arbitrary `interrupt(...)` value —
  the canonical HITL primitive from the LangGraph docs — was dropped: a plain dict such as
  `interrupt({"question": "..."})` rendered `1. unknown` (silently discarding the `question` and
  every other non-`action`/`tool`/`args` key), and a bare-string interrupt reaching the renderer as
  a string `action_request` raised `'str' object has no attribute 'get'`. Either way the operator was
  asked to approve or reject an action they could not see — and because approval can gate destructive
  work, approving blind is a real hazard, not a cosmetic gap. `print_chunk()`'s interrupt branch now
  renders **any** payload actionably via a new `format_interrupt_request()` helper: a bare string /
  scalar shows the value itself; a dict without a recognized tool key surfaces its first
  human-readable field (`description`/`question`/`message`/`prompt`) or, failing that, a compact JSON
  repr of the whole payload instead of `unknown`; and the structured `action`/`tool` + args path is
  unchanged. When `action_requests` is empty (a bare-string interrupt's payload is JSON-decoded to
  `{}` and dropped upstream by `langstage-core`'s AG-UI adapter), the CLI now renders a surviving raw
  interrupt `value` if present, else notes `(no action details provided)` so the banner is never
  silently contentless. The invariant: the approval prompt must never ask the user to approve an
  action whose description it silently threw away.

## 0.6.18 - 2026-07-15

### Documentation
- **README `## Commands` section was stale — it listed only 6 of the 9 interactive slash
  commands.** Missing entirely were `/status`, `/version`, and `/verbose`; `/reset` omitted its
  `/restart` alias; and `/config` was described as show-only when it also sets a runtime key
  (`/config [key] [value]`). The section now lists every registered command with its aliases and
  accurate description, matching what `/help` prints in the loop. Docs-only; no code change.

## 0.6.17 - 2026-07-15

### Fixed
- **Bare `/verbose` never toggled despite being advertised as "Toggle verbose output mode"
  (gh #79).** The interactive `/verbose` command is registered — and shown in `/help` — as
  "Toggle verbose output mode", but the shipped bare form (`/verbose` with no argument) only
  *printed* the current state and told the user to run `/verbose on|off`; it flipped nothing.
  A one-word command named "Toggle" that no-ops is the same "advertised != honoured" class as
  #62/#66/#36, on the interactive command surface. `cmd_verbose` now flips the value on a bare
  call and reports the new state (`✓ Verbose mode enabled`/`disabled`), matching the `/help`
  description and the one-word command name. The explicit `/verbose on|off` (and the `true/1`,
  `false/0` synonyms) form is unchanged — it still *sets* the value rather than toggling — and
  an unrecognised argument now prints `Usage: /verbose [on|off]` instead of silently emitting a
  misleading confirmation.

## 0.6.16 - 2026-07-14

### Fixed
- **Quiet/scriptable mode leaked the `⚠ Action Required` HITL banner onto stdout (gh #77).**
  The interrupt branch of `print_chunk()` never got the `_QUIET` gate its sibling
  tool-call/tool-result branches have, so when an agent raised an `interrupt()` on the
  documented `--no-interactive` auto-approve + piped/quiet path, the `⚠ Action Required`
  banner, a leading blank line, and the pending-action list were printed to **stdout** — ahead
  of the real reply — corrupting the machine-readable output that a scripting consumer captures
  (and the run still exited `0`, so nothing signalled the corruption). Unlike #76 (stderr only),
  this landed on the very stream a script reads. The interrupt branch now returns early in quiet
  mode, so stdout carries only the agent's reply; the `Auto-approving …` diagnostic still goes to
  stderr, so a log/human still sees what was approved.
- **Quiet/scriptable error output still leaked the `⏺` glyph on every error path except
  `BrokenPipeError` (gh #76).** Errors already route to stderr with color stripped, but the
  `⏺` in `_status(f"{RED}⏺ Error: {e}{RESET}")` is a literal glyph, not an ANSI code, so
  `_disable_ansi()` (which blanks `RED`/`RESET`) left it in place — the #74 fix only routed
  around it for `BrokenPipeError`, so every other path (bad/missing agent spec, load failure,
  a node exception, the generic top-level handlers) still printed `⏺ Error: …`, and on a
  Windows cp1252 console the glyph became a `?`/replacement char via the `errors="replace"`
  reconfigure. `_status()` now drops a leading `⏺ ` marker in quiet mode, in one place, so
  every error/diagnostic path matches the bare `Error: …` that `print_chunk` already emits on
  its own quiet error branch — completing the #74 suppression instead of special-casing one
  exception type.

### Fixed
- **Setting the documented `DEEPAGENT_SPEC` alias emitted a deprecation notice naming
  `DEEPAGENT_AGENT_SPEC` — a variable the user never set (gh #73).** `CodeConfig.resolve()`
  reconciles the oldest alias by copying `DEEPAGENT_SPEC` onto `DEEPAGENT_AGENT_SPEC` before
  delegating to the shared resolver, so the resolver then emitted its **visible stderr
  `note:`** for the synthesized `DEEPAGENT_AGENT_SPEC` — pointing the user at a var absent
  from their environment and defeating the whole point of the nudge. The one correct signal
  (`DEEPAGENT_SPEC`) was only a `DeprecationWarning`, which the default filter swallows. The
  CLI now raises the deprecation through the shared resolver's own `_warn_legacy_env` helper
  for `DEEPAGENT_SPEC` (so the message, dedupe, `LANGSTAGE_SUPPRESS_LEGACY_NOTICE` opt-out and
  pytest suppression all match every other legacy-env notice) and marks the synthesized
  `DEEPAGENT_AGENT_SPEC` already-warned so the resolver stays silent about it. The notice now
  names the var the user actually set.
- **Scriptable/quiet output concatenated a turn's separate messages with no separator (gh
  #74).** The gh #43 node-change break — re-emitting the marker and inserting a newline when
  the streaming node changes mid-turn — landed in the verbose and non-verbose branches of
  `print_chunk()` but never covered the `_QUIET` / scriptable branch, so two `AIMessage`s from
  two nodes in one turn (a common ReAct / plan→execute shape) were emitted back-to-back
  (`…up.The capital…`) on the one output mode explicitly meant to be machine-parseable. The
  quiet branch now tracks `_streaming_node` too and emits a bare `\n` (no marker, no color)
  on a mid-turn node change; single-message token streaming still joins unbroken. Also, a
  `BrokenPipeError` from an early-closing consumer (`| head`, `| grep -m1`) on the scriptable
  path is now swallowed (the standard Python SIGPIPE recipe) and exits cleanly, instead of
  surfacing a `⏺`-decorated error line to stderr.

## 0.6.14 - 2026-07-10

### Fixed
- **The header box collapsed to a bare `╭╮`/`╰╯` under a pty that reports 0 columns (gh
  #71).** `get_terminal_width()` guarded `OSError` but not the case where
  `os.get_terminal_size()` succeeds and reports `columns == 0` — which a pty forked without
  an initialized window size (pexpect/expect automation, some CI pseudo-ttys, editor
  terminals, process supervisors) really does. `min(0, 100) == 0` made the box borders
  (`"─" * (width - 2)`) vanish while content rows overflowed. Width is now floored at 40
  (`min(max(cols, 40), 100)`), so the banner always renders.

## 0.6.13 - 2026-07-09

### Fixed
- **The HITL approval prompt always showed `1. unknown` instead of the tool name (gh #69).**
  The interrupt renderer read `action.get("tool")`, but a HumanInterrupt `action_request`
  keys the tool name under `action` (the deepagents/langchain convention), so the lookup
  always missed. That's safety-relevant — the operator couldn't see what they were about to
  approve. Now reads `action.get("action")`, falling back to `"tool"` (for agents on the
  older key) then `"unknown"`. Mirrors the langstage-vscode #44 fix.

## 0.6.12 - 2026-07-08

### Changed
- **`--show-config` and interactive `/config` now render the identical diagnostic, and a
  parity test locks it (config-diagnostic consolidation).** Both views were assembled from
  pieces (`describe()` + a separately-rendered `[configurable]` table) that could drift —
  the seam behind #64 and #66. Both now go through the single `describe(configurable=…)`
  renderer in **langstage-core 1.0.14** (now the minimum pin); the per-surface
  `_print_configurable` bolt-on is gone, and a test asserts the two views can't diverge.

### Fixed
- **`--show-config` now shows the `[configurable]` table, matching interactive `/config`
  (gh #66).** The `[configurable]` TOML table is honored at runtime (it reaches the graph's
  `config["configurable"]`, gh #57) and `/config` displays it, but `--show-config` omitted
  the section entirely — so a user parameterizing their agent via `[configurable]` (model
  name, temperature, feature flags) and running `--show-config` to confirm it took effect
  saw nothing. Both views now render the table through a shared helper, so they stay in sync.

## 0.6.10 - 2026-07-07

### Fixed
- **The interactive `/config` command now reports the true source of `workspace_root`,
  matching `--show-config` (gh #64).** `/config` re-resolved the config at display time —
  but by then startup had already called `apply_workspace()`, which self-publishes
  `LANGSTAGE_WORKSPACE_ROOT` into the process environment (ADR 0005). So `/config` saw the
  tool's own published var and reported `workspace_root`'s source as
  `[env:LANGSTAGE_WORKSPACE_ROOT]` (and swapped the value for an absolute path) even when the
  user never set it — the exact opposite of the provenance the command exists to show.
  `/config` now reuses the config diagnostic snapshotted at startup (before the self-publish),
  so it agrees with `--show-config`.

## 0.6.9 - 2026-07-06

### Changed
- **`--stream-mode` is deprecated — it was a no-op advertised as a feature (gh #62).**
  `--stream-mode {auto,updates,messages}`, `LANGSTAGE_STREAM_MODE`, and `[ui] stream_mode`
  claimed three streaming behaviors, but since the AG-UI streaming migration all three
  render identically — the setting had zero effect (the `_resolve_stream_mode` mapper was
  never called). Rather than keep advertising a dead knob, it is now: hidden from `--help`,
  omitted from `--show-config`, no longer resolved from the env var / TOML key, and
  accepted-and-ignored on the CLI (so an existing `--stream-mode X` invocation doesn't
  hard-error) with a one-line deprecation notice. No rendering behavior changes.

## 0.6.8 - 2026-07-05

### Fixed
- **The interactive prompt no longer leaks an ANSI color escape in `--quiet` / piped
  mode (gh #60).** `make_prompt`'s `color` argument defaulted to the `BRIGHT_BLUE`
  module global, bound once at function-definition time — so `_disable_ansi()`
  (which rebinds the color globals to empty strings for non-TTY / `--quiet` output)
  never reached it, and the prompt still emitted a stray `\033[94m`. The default is
  now resolved at call time, so a disabled-ANSI prompt is clean. (Thanks @JSap0914.)

## 0.6.7 - 2026-07-04

### Fixed
- **The `langstage.toml` `[configurable]` table now reaches the graph (gh #57).**
  `/config` and `--show-config` advertise that `[configurable]` seeds LangGraph's
  `RunnableConfig.configurable`, but the AG-UI streaming path forwarded only
  `thread_id` — every other key (model name, feature flags, API config, …) was
  silently dropped, so a node's `config["configurable"]` saw `None`. The session
  agent is now built with the resolved configurable (`build_session_agent(config=…)`
  → `build_agent(config=…)`), so those keys reach the graph on every turn.

## 0.6.6 - 2026-07-03

### Changed
- **Workspace root is now applied through the shared `core.apply_workspace()`
  (ADR 0005).** Replaces the local `os.chdir` block with the one source of truth:
  the resolved workspace is published (env + active) so the agent's tools can read
  `core.workspace_root()`, and cli still `chdir`s into it (it's single-process) when
  one was explicitly configured. Same observable behavior, minus the drift — plus a
  configured workspace that doesn't exist yet is now **created** (via
  `apply_workspace`'s `ensure()`) instead of silently ignored. Requires
  `langstage-core>=1.0.7`.

## 0.6.5 - 2026-07-03

### Added
- **`--verify`: preflight the configured agent with one real turn (ADR 0004).**
  `langstage-cli --verify` (with `-a`/`--demo`/`LANGSTAGE_AGENT_SPEC`) loads the
  agent, runs ONE real turn through the shared `langstage-core` primitive
  `core.verify()`, and exits **0** if it completed cleanly, **non-zero** otherwise —
  a real CI gate that catches a missing key / broken tool / bad graph *before* you
  rely on it, versus a static "it imports" check. The verdict is a single line
  (pass on stdout, failure on stderr), and a piped `--verify` auto-quiets (no
  spinner or "Loaded" line), so `langstage-cli --verify -a my_agent.py` scripts
  cleanly. First surface adoption of the consolidated preflight; "healthy" now
  means the same thing here as in the other surfaces. Requires `langstage-core>=1.0.6`.

## 0.6.4 - 2026-07-03

### Added
- **Scriptable single-shot output (gh #53).** A single-shot run (a `MESSAGE` arg
  or `-f/--file`) now emits **only the agent's reply** — no header box, welcome
  text, "Loaded" line, spinner, tool-call chatter, timing, or ANSI color — as soon
  as it's piped (stdout is not a TTY). A new `-q/--quiet` flag forces the same
  clean output in a terminal. Errors and diagnostics are routed to **stderr** so
  they never pollute the captured reply, and the existing non-zero exit on a failed
  turn (gh #47) makes `answer=$(langstage-cli --demo "hi")` safe to script. Color is
  additionally stripped whenever stdout is not a TTY, matching well-behaved CLIs.

## 0.6.3 - 2026-07-02

### Changed
- **Scrubbed the leftover `deepagent-code` branding and disambiguated from
  LangChain's `dcode` (gh #42).** The default agent display name (used when a graph
  exposes no name) is now `Agent` instead of the old product name `AgentCode`, the
  `examples/agent.py` header no longer says "deepagent-code", and the README makes
  clear `langstage-cli` is **not** LangChain's `deepagents-code` (`dcode`). The
  deprecated `deepagent-code` package + console script still work as a back-compat
  alias.

## 0.6.2 - 2026-07-02

### Fixed
- **A single-shot / `--no-interactive` run now exits non-zero when the agent errors
  (gh #47).** A framed error (e.g. a `RunErrorEvent` like a recursion-limit failure)
  was displayed but the turn still "completed", so the CLI exited 0 and a piped /
  scripted caller couldn't tell a failed run from a success. `run_single_turn_agui`
  now reports whether the turn errored and `main()` exits 1 on it. (A raised
  exception already exited 1 via `main`'s handler; this covers the framed case.)
- **Multi-node graphs no longer render as an unreadable run-on (gh #43).** Non-verbose
  streaming printed one `⏺` marker per turn and appended every chunk, so two nodes'
  messages ran together on one line. It now starts a fresh marker when the langgraph
  node changes. Requires `langstage-core >= 1.0.4`, which carries the real node name
  on each frame (it previously hardcoded `"agent"`).

## 0.6.1 - 2026-07-02

### Fixed
- **Bare `pip install langstage-cli` couldn't run a turn.** 0.6.0 made AG-UI the
  only streaming path but left the AG-UI runtime (`ag-ui-langgraph[fastapi]`) in
  the optional `[agui]` extra, so a default install hit an ImportError on the first
  message. The runtime is now a base dependency (via `langstage-core[agui]`); the
  `[agui]` extra is a redundant no-op alias.

## 0.6.0 - 2026-07-02

### Changed
- **AG-UI is now the CLI's only streaming path (ADR 0003).** Every turn streams
  through `langstage-core`'s in-process AG-UI adapter; removed the
  `stream_graph_updates` turn functions. The `--agui`/`--async`/`--stream-mode`
  flags are accepted-and-ignored for one release.
- **Repointed to `langstage-core` 1.0** (the rename of `langgraph-stream-parser`).

## 0.5.12 - 2026-06-27

### Fixed
- **Token streaming jammed the `⏺` marker before every token.** A token-streaming
  model emits one chunk per token, and `print_chunk` prefixed the cyan bullet on
  *every* streaming chunk — so a real LLM reply rendered as
  `⏺ alpha⏺  ⏺ beta⏺  ⏺ gamma` instead of `⏺ alpha beta gamma`. This hit the
  default `auto` mode (and `messages`); only `updates` (one whole-message chunk)
  escaped it. The marker is now printed once at the start of a streamed AI turn,
  reset on any non-text event (tool call, interrupt, complete) and at each turn
  start. (Found by the dogfood routine, gh #34.)

## 0.5.11 - 2026-06-26

### Fixed
- **`--no-interactive` silently abandoned interrupts instead of auto-approving.**
  The README documents `--no-interactive` as "auto-approve tool calls", but when
  an agent hit a LangGraph `interrupt()` the resume loop only resolved it in
  interactive mode — otherwise it `break`ed, dropping the interrupt and exiting 0
  with the agent's post-interrupt work never run (a silent failure for the
  automation/CI audience the flag exists for). It now auto-approves every pending
  action and resumes the graph, so the agent runs to completion. (Found by the
  dogfood routine, gh #32.)

## 0.5.10 - 2026-06-25

### Fixed
- **A relative `-a` / `LANGSTAGE_AGENT_SPEC` broke the moment `LANGSTAGE_WORKSPACE_ROOT`
  was set.** The CLI `os.chdir()`s into the workspace root *before* loading the
  agent, so a relative `my_agent.py:graph` was resolved against the workspace
  root instead of the invocation cwd — failing with `Agent file not found` for a
  file sitting right there in the current directory (both vars are documented
  side-by-side, so setting both is expected usage). The file part of a relative
  spec is now resolved to an absolute path *before* the chdir; module specs
  (`pkg.mod:attr`) and absolute paths are unaffected. (Found by the dogfood
  routine, gh #30.)

## 0.5.9 - 2026-06-22

### Fixed
- **`--stream-mode messages` rendered an empty turn for a finished `AIMessage`.**
  Single `messages` mode only carries LLM *token* streams, so an agent whose node
  returns a complete (non-token-streamed) `AIMessage` — the exact shape the
  README's "Creating Your Own Agent" example produces — rendered nothing (no
  content, no error, exit 0). The default stream mode is now **`auto`** (dual
  `updates`+`messages`): tokens stream live when the agent emits them, and the
  finished-message content renders otherwise. `updates` and `messages` remain as
  explicit single-mode choices (with `messages` documented as token-only). This
  aligns the CLI with the web/JupyterLab/VS Code surfaces, which already stream
  dual-mode. (Found by the dogfood routine.)

## 0.5.8 - 2026-06-22

### Fixed
- **`/help` leaked a literal `36m` and bled ANSI color.** The Commands block built
  each command's alias list with `f", {CYAN}/{RESET}, {CYAN}/".join([""] + aliases)[4:]`,
  whose `[4:]` slice cut into the leading `\x1b[36m` escape — printing stray `36m`
  text and leaving color unterminated. Each alias is now rendered as its own clean
  cyan `/token`. (gh #-dogfood)

## 0.5.7 - 2026-06-21

### Docs
- README no longer advertises a "default agent" command — there is no bundled
  default; `langstage-cli` with no spec errors. Quick Start / Usage now lead with
  `--demo` and `-a my_agent.py:graph`.
- "Creating Your Own Agent" gained a stdlib-only `StateGraph` example (the prior
  snippet needed `deepagents`, which isn't a base dep) and notes the deepagents
  install for the full-agent variant.
- CLI Options now list `--demo`, `--show-config`, `--version`; the interactive
  Commands list matches the in-app `/help` (`/config`, `/history`, `/reset`, Tab).

## 0.5.6 - 2026-06-21

### Fixed
- **`--stream-mode values` crashed with a fatal Python error** instead of working
  or erroring cleanly. `values` was advertised (README / `--help` / `--show-config`)
  but the render path only supports `updates`/`messages`; the resulting `ValueError`
  surfaced while the spinner **daemon thread** held stdout, producing
  `Fatal Python error: _enter_buffered_busy ... at interpreter shutdown` (exit 127).
  Now: `--stream-mode` is a `Choice {updates, messages}` (clean rejection of the
  flag), the resolved value (incl. `LANGSTAGE_STREAM_MODE`, which bypasses the flag)
  is validated up front with a readable error, and the stream loop always stops the
  spinner via `try/finally` so no streaming error can crash the interpreter. README /
  `--help` / docstring no longer list `values`.
- **Dict-form messages now render** — a `CompiledGraph` returning
  `{"role": "assistant", "content": ...}` produced no output. Fixed upstream in
  `langgraph-stream-parser` 0.6.6; the core pin is modernized from the stale
  `<0.5` to `>=0.6.6,<0.7` (base + `[agui]`) to deliver it.

## 0.5.5 - 2026-06-20

### Fixed
- **Headline `langstage-cli --demo "hello"` crashed on a default Windows console
  (cp1252) with `UnicodeEncodeError`** — the spinner's Braille frames and the
  `✓`/`⏺` status glyphs couldn't encode. `main()` now reconfigures stdio to UTF-8
  (`errors="replace"`) at entry, and the spinner thread can no longer crash the
  process on a print error.
- **`--help` showed a mojibake character** where an em-dash was in the `--demo`
  option text; replaced with plain ASCII so help renders on any console.
- **README `langstage.toml` example documented `[agent] workspace_root`**, which
  is silently ignored — the real key is `[workspace] root`. Corrected.

## 0.5.4 - 2026-06-19

### Fixed
- `langstage_cli.__version__` was a hard-coded `"0.4.0"` and had drifted (the
  package was at 0.5.3). It now derives from the installed distribution metadata
  (`importlib.metadata.version`), so it always matches `pyproject.toml` and can't
  drift again. (The `--version` flag already read metadata; this aligns the
  exported module attribute.)

## 0.5.3 - 2026-06-17

### Fixed
- `--help` and runtime hints now lead with the canonical `LANGSTAGE_*` env vars and
  `langstage.toml` (the legacy `DEEPAGENT_*` / `deepagents.toml` are noted only as
  deprecated aliases), matching the README and `--show-config` output. Previously the
  CLI's own help advertised the deprecated names as canonical and never mentioned
  `LANGSTAGE_*` (#22).

### Added
- `--version` flag (reads the version from package metadata) — was missing (#22).


## 0.5.2 - 2026-06-17

### Fixed
- `--show-config` now reflects CLI flags (#20). It resolved config WITHOUT the CLI
  overrides, so `-a/--agent`, `-v/--verbose`, `--stream-mode`, etc. showed as
  `[default]` and the reported `[source]` could contradict the real run (e.g. a
  CLI flag set alongside an env var was reported as won by the env, but the run
  used the flag). The same override dict now feeds both `--show-config` and the
  actual run, so the diagnostic matches reality — CLI-set values show as `[override]`.


## 0.5.1 - 2026-06-16

### Changed
- Moved `deepagents` from runtime dependencies to the `[dev]` extra. Only the
  bundled `examples/agent.py` (a dev sample, not shipped) imports it; the CLI never
  does. A plain `pip install langstage-cli` no longer pulls deepagents/langchain/langgraph.


All notable changes to this project will be documented in this file.

## [0.5.0] - 2026-06-14

Adopt AG-UI: widen the langgraph-stream-parser ceiling to <0.5 and add an [agui] extra so this surface's agent can be served over AG-UI via langstage-agui. Additive; no runtime changes.

## [0.4.0] - 2026-06-10

**deepagent-code is now `langstage-cli`** — the terminal stage of the LangStage family ("every stage for your LangGraph agent"). Repositioned as the generic terminal runner for *any* LangGraph `CompiledGraph` (LangChain's `dcode` owns the batteries-included coding-agent niche; this tool runs *your* agent).

### Changed
- Distribution `deepagent-code` → **`langstage-cli`**; module `deepagent_code` → **`langstage_cli`**. A deprecated alias package keeps `import deepagent_code` (and its submodules) working with a `DeprecationWarning`; the `deepagent-code` command remains as an alias of the new `langstage-cli` command.
- Canonical config vocabulary via langgraph-stream-parser 0.3: `LANGSTAGE_*` env vars, project `langstage.toml`, global `~/.langstage/config.toml`. The full legacy vocabulary (`DEEPAGENT_*`, `deepagents.toml`, `~/.deepagents/`) still resolves as a deprecated fallback — and exiting `~/.deepagents/` ends the config-schema collision with LangChain's dcode.
- Parser pinned `>=0.3,<0.4`.

## [0.3.0] - 2026-06-10

### Added
- **`--demo`** — run the CLI against the shared keyless echo stub (`langgraph_stream_parser.demo.stub:graph`): a real compiled LangGraph graph streaming through the normal parser path, with no API key and no network. Mutually exclusive with `-a/--agent`.
- **`--show-config`** — print the resolved configuration (defaults < `deepagents.toml` < `DEEPAGENT_*` env < CLI), each value with its source and the key that sets it, then exit.
- README: *One agent, every surface* family table; env-var docs now show canonical `DEEPAGENT_AGENT_SPEC` (legacy `DEEPAGENT_SPEC` remains a deprecated alias).

### Changed
- `langgraph-stream-parser` pinned `>=0.2.2,<0.3` (the release that ships the stub).

## [0.2.0] - 2026-06-02

Adopts the shared `langgraph-stream-parser` runtime and config layer.

### Changed
- Routes streaming through `langgraph-stream-parser` (`compat.stream_graph_updates` / `astream_graph_updates`) — the in-tree 654-line `utils.py` reimplementation of the stream parser is **deleted**. CLI rendering is unchanged.
- `load_graph` now delegates to `host.load_agent_spec`; the bespoke file/module loaders are gone.
- Config resolves via the new `CodeConfig(HostConfig)`: `defaults < deepagents.toml < DEEPAGENT_* env < CLI overrides`. The TOML loader is shared with the rest of the family (`host.load_toml_config`).
- **`DEEPAGENT_AGENT_SPEC` is canonical again** (reverting the 0.1.4 rename to `DEEPAGENT_SPEC`); `DEEPAGENT_SPEC` is now a deprecated alias that warns once.
- The workspace TOML key moves from `agent.workspace_root` to the shared `workspace.root`.
- `verbose` / `async_mode` flags now fall back to TOML/env when the flag isn't passed (previously the absent flag's `False` always won).

### Added
- `langgraph-stream-parser>=0.2,<0.3` dependency.
- `/config` now prints the resolved config with each value's source + env var / TOML key.

### Fixed
- `load_graph` no longer mistakes a Windows drive-letter colon (`C:\...\agent.py`) for a `:graph_name` suffix.

## [0.1.6] - 2026-04-18

### Added
- TOML configuration support:
  - Global config at `~/.deepagents/config.toml` (shared with upstream deepagents CLI)
  - Project config at `deepagents.toml` (walks up from cwd)
  - Project overrides global; CLI args and env vars override both
- `[ui]` table: `verbose`, `async_mode`, `stream_mode`
- `[agent]` table: `spec`, `graph_name`, `workspace_root`
- `[configurable]` table seeds LangGraph `RunnableConfig.configurable`
- `/config` slash command now shows resolved values and TOML source files

### Removed
- `--config` / `-c` CLI flag (use TOML files instead)
- `DEEPAGENT_CONFIG` environment variable (use TOML files instead)

### Breaking
- JSON config via `--config` / `DEEPAGENT_CONFIG` is removed. Migrate inline
  JSON into `~/.deepagents/config.toml` or a project `deepagents.toml`.

## [0.1.5] - 2026-02-02

### Added
- `-f/--file` option to read prompt from any file
- Single-shot mode: auto-exit after processing CLI message

### Changed
- MESSAGE is now positional argument (previously `-m/--message`)
- Agent spec moved to `-a/--agent` option (previously positional)

## [0.1.4] - 2026-01-17

### Added
- ASCII art rendering for agent names in header display
- Agent description display below agent name (if available)
- Bang command (`!`) prefix to execute bash commands directly, bypassing agent
- `cwd:` label before current working directory display

### Changed
- Renamed `DEEPAGENT_AGENT_SPEC` to `DEEPAGENT_SPEC` (backwards compatible)
- Improved M character in ASCII font for better distinction from N

### Fixed
- ASCII art alignment issues for characters with trailing spaces (T, P, etc.)

## [0.1.3] - 2026-01-15

### Fixed
- Line wrapping issues on Windows terminals when entering long user messages
- Proper readline escape sequences for ANSI codes in input prompts

## [0.1.2] - 2026-01-13

### Added
- Slash command system with registry for extensible commands
- Tab completion for slash commands using readline
- Command suggestions for unknown commands ("Did you mean: /help?")
- New commands: /status, /config, /version, /history, /reset, /verbose
- Cross-platform keyboard input support (Windows msvcrt, Unix termios)

### Changed
- Refactored command handling to use centralized registry
- Improved help display to dynamically list all registered commands
- Removed emoji tool icons for cleaner, more professional output

## [0.1.1] - 2026-01-12

### Added
- Elapsed time display in spinner while model is thinking
- Response time tracking and display after each response
- Verbose mode shows detailed timing information

### Changed
- Updated copyright and license information for deepagent-code
- Added cover image to README

### Fixed
- License format updated to SPDX expression for PyPI compatibility
- Removed deprecated license classifier

## [0.1.0] - 2026-01-12

### Added
- Initial release of deepagent-code
- Claude Code-style CLI for running LangGraph agents
- Interactive conversation loop with agent
- Support for loading agents from file paths or module paths
- Spinner animation while waiting for responses
- Tool call visualization with previews
- Interrupt handling with interactive approval
- Environment variable configuration support
- Support for async and sync streaming modes
- Default agent with bash tool integration
- uvx tool support for running without installation
