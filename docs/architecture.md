# Architecture

How the pieces fit, and how the helper works out what each pane is doing.
The wire format itself is in [protocol.md](protocol.md).

## Overview

```
Android app ──SSH──▶ tdroid-agent serve        (python3 stdlib, one per connection)
  Kotlin/Compose      JSON lines                │ tmux list-panes / capture-pane / display-message
  sshj                stdin/stdout              │ tmux load-buffer / paste-buffer / send-keys
                                                │ tmux new-session / new-window / split-window / rename-window / kill-pane
                                                │ tmux resize-pane -Z / select-pane (zoom while viewed)
                                                │ /proc (process tree)
                                                │ ~/.claude/sessions/<pid>.json
                                                │ ~/.claude/clatter/registry/*.json
                                                │ ~/.claude/projects/*/<session>.jsonl
                                                │ ~/.cache/tdroid/state/<session>.json (optional)
```

- The app opens one SSH connection per enabled server and runs `exec "$HOME/.local/bin/tdroid-agent" serve` on it.
- The helper is not a daemon and opens no port. It lives as long as that SSH channel.
- The helper never attaches a tmux client, and window sizes are never touched. Besides a split you ask for, it changes the layout only by zooming the open pane (`resize-pane -Z`) and putting the window back afterwards: see [helper.md → What it touches](helper.md#what-it-touches).
- The helper talks to the default tmux server of the SSH user, or the one named by `TDROID_TMUX_SOCKET`.

## The helper

A single file, `agent/tdroid_agent.py`, Python standard library only. Installed on each server as `~/.local/bin/tdroid-agent`.
Reference: [helper.md](helper.md).

### Threads

- **Request thread** (main): reads stdin line by line and dispatches ops.
- **Poll thread**: one loop that does all the periodic work (below). It sleeps the screen interval while a pane is open, otherwise 1 s.
- **Idle watchdog**: exits the process if no request arrives for `TDROID_IDLE_TIMEOUT` seconds (default 300).
  It is a separate thread so it still fires when the poll thread is stuck writing to a dead pipe.
- **Search and history threads**: each `search` and `history` request runs on its own thread and always replies.
- Stdout writes are serialized by one lock. A second lock guards the open-pane state, so a poll never emits one pane's screen tagged with another pane's id.

### Poll loop

| work | cadence | mode |
|---|---|---|
| Open pane's screen (`capture-pane`, hash, emit `screen` on change) | 100 ms – 1 s, adaptive | foreground |
| Open pane's transcript (read appended lines, emit `messages`) | every loop pass, same cadence as the screen | foreground |
| Pane list refresh (`list-panes`, emit `panes` on change; a failed listing skips the cycle and keeps the last list, never sends `panes: []`) | 5 s (1 s for 4 s after Codex's rewind mode closes, until its new segment file is found) | both |
| Activity sweep over all panes (emit `activity`) | 3 s | foreground |
| Claude transcript activity (emit `activity`) | 5 s | both |
| Claude state check for every Claude pane (emit `state`), from the states the pane list refresh in the same pass just read | 5 s | both |

Each step runs guarded. An exception is logged to stderr with its traceback and reported as an `error` event naming the step (at most one per step every 30 s), and the loop goes on with the next step and the next pass. Within the activity step each transcript is guarded on its own, so one bad file doesn't stop the others. Intervals (cadences, idle timeout, back-offs) use the monotonic clock; times sent to the app are wall-clock.
Before this, one exception killed the poll thread while the request thread kept answering pings, so the app looked connected with nothing updating.

### Exit conditions

- stdin closes (the SSH channel ended).
- No request for `TDROID_IDLE_TIMEOUT` seconds (default 300). The app pings every 30 s in the foreground and every 90 s in the background, so a live app never hits it.
  This stops helpers piling up when the phone's side of a connection dies half-open.
- A write to stdout fails (broken pipe).

## Finding a pane's Claude session

A pane counts as a Claude pane when its `pane_current_command` is `claude`, or its process (`pane_pid`) or any descendant is named `claude` in `/proc/<pid>/comm`.
The process tree is read once per pane-list refresh.

For each Claude pane:

1. **Claude's own record.** `<config dir>/sessions/<pid>.json` for the pane's `claude` process (Claude Code 2.1.332; the config dir is the process's `$CLAUDE_CONFIG_DIR`, else `$HOME/.claude`, read from its environment). It counts only when its `procStart` equals the process's start time in clock ticks (`/proc/<pid>/stat` field 22), so a dead process's leftover file for a reused pid doesn't.
   - Its `sessionId` is the session the process is in now: it changes at once on `/clear`, and `--resume <id>` starts with that id, so a resumed session shows its old file right away.
   - The transcript is `<config dir>/projects/<cwd with non-alphanumerics as ->/<sessionId>.jsonl`, else any `projects/*/<sessionId>.jsonl` (Claude shortens a very long folder name). Until it exists, `transcript` is `false`.
   - The match is exact. State comes from the hook file or the screen as usual; a screen the parser can't classify (a dialog it doesn't know) takes the record's `status` (`busy` → working, `idle` → idle, `waiting` → waiting).
   - Older Claude versions write no record. A Claude in a pid-namespaced sandbox (sbx) files itself under its own, inner pid: for a process in another pid namespace with no `<pid>.json`, the helper takes the one record in its config dir whose `procStart` matches the process.
2. **Clatter registry.** Read `$TDROID_CLAUDE_DIR/clatter/registry/*.json` (fields `sessionId`, `pid`, `started`).
   - Entries with `"harness": "pi"` are skipped.
   - An entry matches when its `pid` is the pane's `pane_pid`, or its parent is. (Usually Claude runs under the pane's shell; when tmux started `claude` directly, it is the pane process itself.)
     The parent relation was checked on a real server on 2026-10-30: 8 of 8 sessions.
   - If several entries match one pane (for example after `/clear`), the newest `started` wins.
   - Its transcript is `$TDROID_CLAUDE_DIR/projects/*/<sessionId>.jsonl`, found by glob. The project directory name's encoding is not re-derived.
3. **The process's own config dir** (see [Claude in a sandbox](#claude-in-a-sandbox)).
4. **Fallback** when nothing above matches (Clatter not installed, or another harness):
   take the most recently modified `projects/*/*.jsonl` whose first line carrying a `cwd` has the pane's cwd. The session id is the file name.
   Each file's first `cwd` is read once and cached (re-read only if the file is replaced, or grows while it has none yet), so the scan every 5 s costs one `stat` per transcript.
5. Nothing found: `claude` is `{"sessionId": null, "name": null, "transcript": false, "state": …}`, with the state read from the screen (a fresh Claude at its trust prompt is `waiting`).

The session name comes from the transcript's title lines, unless Claude's own record of the running session holds a name the user gave (a branched session's file can end with the original's title). The first lookup scans the whole file; later lookups read only complete lines appended since. What was found is kept in `names.json` (next to `STATE_DIR`), so a restarted helper reads only what is new.

### One pane per session file

The fallbacks (the cwd scan above, and the "newest file since the process started" lookups for a sandboxed Claude, pi and Codex) can give two agents in the same directory the same file. After every pane is matched, each file (by device and inode) is kept for one pane only:
- An exact match (Claude's sessions record, the Clatter registry, the rollout or thread lock a Codex holds open, a daemon-held Codex thread that is the only one in its folder or that its footer names, the lock an agy holds) is authoritative: it keeps the file, and every guessed pane on it loses.
- Otherwise the pane whose agent process started most recently at or before the file was begun (its first `timestamp` in the first lines, else its mtime; 1 s slack) keeps it. An agent writes its file after it starts, and one that started earlier would already have been writing its own. If all started after the file, the earliest; unknown start times come last; ties go to the lower pane id.
- The others get `sessionId`, `name` null and `transcript: false` (the screen view), with their state read from the screen.

## Claude in a sandbox

sbx starts Claude by its versioned path (`~/.local/share/claude/versions/2.1.346`), so the process's name is the version, not `claude`: a process whose name is a version number and whose binary is under `claude/versions/` counts as `claude`.

If neither Claude's sessions record nor the registry names the pane's `claude` process, the helper reads that process's `CLAUDE_CONFIG_DIR` and `HOME` (only those variables) and its cwd, and takes the newest transcript in `<config dir>/projects/<cwd with non-alphanumerics as ->/` written since the process started. This finds Claude in an sbx sandbox, whose HOME is `<instance>/.sbx/home` at the same path inside and outside. Only then does it fall back to the cwd scan of `~/.claude/projects` described above.

## Finding a pane's Codex session

A pane runs Codex when its agent process (the pane process or its nearest descendant named `claude`, `pi`, `codex` or `antigravity`) is `codex`. The nearest one decides, so an agent's own tools (agy running `claude -p`, pi running Codex) don't change what the pane runs. Codex writes `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl` (default `$HOME/.codex`), read from the process's environment. Its session is the thread on screen: Codex 0.172 holds `$CODEX_HOME/thread-writer-locks/<thread id>.lock` open for each thread it has open, from the thread's start (before it has a file). `/clear` takes a new lock but keeps the old thread's lock and rollout open, so the newest lock (by mtime) names the thread on screen, and only that thread's rollout counts. The rollout is the one the process holds open (`/proc/<pid>/fd`): Codex keeps it open from the first message, and from the start when it resumes or forks a session, and moves to the new file after a rewind. That match is exact, so when another pane's search guesses the same file (two Codex in one folder), the pane holding it keeps it. With none open (a fresh Codex, a thread with no message yet, or a Codex version that doesn't keep it open), the helper searches: it looks in the date folders for today and the two days before, keeps files written since the process started whose first line (`session_meta`, cached per file and mtime) has the locked thread's id (with no lock, the process's cwd), and takes the newest. If none matches, it searches the 11 date folders before those the same way: Codex files a rollout by the date its session began, so a session resumed or kept open for days is in an older folder. Codex writes the file at its first message, so a fresh Codex, and one just after `/clear`, has `sessionId` null and `transcript` false, and shows its intro, until then. Checked live on codex-cli 0.172.

Codex 0.177's TUI holds neither: it is a client of a shared app-server daemon (`codex app-server --remote-control --listen unix://… --managed-daemon`, started on demand), which holds the rollout and thread-writer lock of every thread its clients have open. (A TUI started with `--no-daemon`, or with `-c` overrides, still runs its threads itself, as above.) So for a Codex holding nothing, the helper collects what the user's app-server processes (`codex` processes with an `app-server` argument) hold under the same `$CODEX_HOME`, once per pane listing: rollouts (by their `session_meta` id; after a rewind, the newest segment) and locks (by mtime: when the thread was started, resumed or loaded). The pane's thread is one whose `session_meta` cwd is the Codex process's cwd; sub-agents' threads (a `source` object or `thread_source` "subagent") don't count.
- Exactly one such thread, started by a TUI (`originator` "codex-tui"), and no lock without a rollout taken since it (or since the TUI started): exact.
- Otherwise the pane's footer decides. 0.177 draws a rule under its input box and under that `<Model> <effort> · <folder> · <title>`, wrapped onto more rows (on some screens there is no rule: then the footer is the rows just above the `← for agents` hints row). More items can follow the title (` · Main [default]`, the agent); they are ignored when matching. The one thread loaded here or since the TUI started whose `session_index.jsonl` name is that title (whitespace ignored, so any wrap matches; a title cut with `…` matches a name it begins) is exact. No title means the thread has no name: the newest fresh thread (a lock with no rollout: the intro), else the newest unnamed one in this folder. During the first turn the title is your first message, cut with `…`, and the thread isn't named yet: the newest unnamed thread here.
- While the footer is hidden (a menu or `/status` is up), the pane keeps the thread it last matched exactly, as long as the daemon still holds it.
- Without the footer and no earlier exact match, or with no match: the newest TUI-started thread here (else any thread here) whose lock was taken between this TUI's start and the next Codex TUI started in the same folder, else the newest. Not exact.

This covers two Codex in one folder, another client's thread there (seen: a thread whose originator is Claude Code, its Codex plugin, served by the same daemon, in the legacy format below), and `/clear`, which starts a new thread and leaves the old one loaded for a few minutes. With no app-server holding any thread, the folder search above applies. Not covered: a thread resumed in a TUI started in another folder (its cwd isn't the TUI's) is found only by its title. Checked live on codex-cli 0.177.4: a fresh TUI, a message, `/clear`, a second TUI in the same folder, `codex resume <id>`.

The pane's name is the thread's name in `$CODEX_HOME/session_index.jsonl` (the title Codex gives it, or `/rename`'s).

A rollout is in one of two formats, by its `session_meta` `history_mode`. One source per kind is read, so nothing shows twice: the model-level `response_item` messages repeat your text and the replies, and carry developer and system text, and are never shown.

`paginated` (Codex's default; files from before 0.172 have no `history_mode` and are read the same way): the reader uses the `event_msg` / `item_completed` records, which are what Codex's own interface shows, and translates them into Claude records: `UserMessage` → your text (with its `local_image`s as images), `AgentMessage` → a reply, `Reasoning` summaries → thinking (empty ones are skipped), `CommandExecution` → a Bash card with the output and exit code, `FileChange` → an Edit card, `McpToolCall` and `WebSearch` → their cards, `ContextCompaction` → a notice, "Conversation compacted". A pasted image's data is read from the user message just before its item: the item holds only the image's path, which the helper never reads. A running command gets its card early: Codex writes a `CommandExecution` only when the command completes, and hides the command on screen while it runs, but the script that runs it (a `custom_tool_call` named `exec`) is written when it starts. Each `tools.exec_command({cmd: …})` in that script (a double- or single-quoted string) becomes a running Bash card at once, and the `CommandExecution` with the same command fills it in (no second card). A script that fails (its output a plain string, such as `aborted by user after 7.8s`, or `Script failed` / `Script terminated`) marks its cards still running as errors, and a command that completes later still fills its card. Commands the sandbox blocked or you declined get no `CommandExecution` item, so they have no finished card.

`legacy` (written by 0.177 for a thread whose client asked for it with the app-server's `historyMode`; seen: a thread Claude Code's Codex plugin started): there are no `item_completed` items, and the `event_msg` records are read instead: `user_message` → your text (its `local_images` and `images` are the images, whose data is in the model-level message just before it), `agent_message` → a reply, `agent_reasoning` → thinking, `mcp_tool_call_end` → a `server.tool` card with the result's text, `web_search_end` → a WebSearch card (its query or queries; an opened page: WebFetch with the url), `patch_apply_end` → an Edit card (Write when every change adds a file) with the paths, `context_compacted` → "Conversation compacted". Commands have no records of their own: an exec script that runs commands is one Bash card (its commands, one per line), filled by the script's `custom_tool_call_output`: the header (`Script completed`, `Script failed`…) dropped, each exec_command result chunk (`{"chunk_id", "output", "exit_code"}`) as its output with `(exit N)` when it failed, other text as is. It is an error when the script didn't complete or a command failed. Scripts that run no command (MCP calls, web searches, patches: those have their own records) get no card. A tool the model calls directly (a `function_call`, such as `clock.sleep`) is a card named `<namespace>.<name>`, filled by its `function_call_output`. These records have no ids, so a message's id is derived from its line (a SHA-1 prefix; the file only grows, so it never changes).

In both formats, `Script running with cell ID <cell>` is no result: the script yielded (a steer came in, or its wait ran out) and goes on running, so its cards stay running, and the output of a `wait` call on that cell is the script's result. `turn_aborted` is a notice, "Interrupted". `turn_context` (each turn's `model` and `effort`) and `thread_settings_applied` (`/model` mid-session) give the model and effort. Checked against codex-cli 0.172 and 0.177.4.

A rewind (Esc Esc, pick a message, Enter) or a fork (`codex fork`) starts a new segment file, `rollout-<time>-<thread>_<segment>.jsonl` or the fork's own thread file. Its `session_meta` has `history_base`: the thread or segment id it continues (`thread_id`) and how many of that file's bytes (`end_byte_offset`); that one may continue another. The chat view reads through this chain, so it shows the conversation up to the rewind point, then the new messages; the abandoned turns stay out. Earlier messages (`more`) come from the chain too.

Codex panes are `waiting` while a menu is up, `working` while its busy line (`• Working (3s • esc to interrupt)`: only `(<n>s … esc to interrupt)` in parentheses counts) shows or its rollout's last turn record is `task_started` rather than `task_complete` / `turn_aborted` or the turn's final answer (an `AgentMessage` with `phase` `final_answer`: codex-cli 0.179 writes `task_complete` about 0.2 s after it, while the chat already shows the reply) (read incrementally, so megabytes written within a turn don't hide it) and the file changed in the last 120 s, else `idle`. Codex hides its busy line while it streams a reply, so the screen alone would read `idle` then. The hook state file isn't used for Codex.

## Finding a pane's agy session

A pane runs the Antigravity CLI when its agent process (see Codex above) is `antigravity`: its `agy` command is a wrapper that execs that binary. agy keeps each conversation under `~/.gemini/antigravity-cli/brain/<id>/`, its transcript in `.system_generated/logs/transcript_full.jsonl`, and holds `presence/<id>.lock` open from the first message on (also after `-c` or `--conversation`): the lock the process has open names its conversation exactly. An agy holding no lock has no conversation yet and shows its screen (the intro) until its first message; `cache/last_conversations.json` is no substitute, since an entry written after this agy started is another agy's conversation in the same folder. The name is the `title` in `annotations/<id>.pbtxt`.

The transcript has one record per step (`step_index`), written when the step completes. A step's message id is `s<step index>.<its created_at, digits only>`: after `/rewind` agy reuses step indexes, so the index alone isn't unique.
- `USER_INPUT`: your message, the text inside `<USER_REQUEST>`. Its `media` are pasted images (ids `<step id>:<k>`): copies in the conversation's `.user_uploaded/` folder, served from there by file name only. A `<USER_SETTINGS_CHANGE>` for `Model Selection` ("… to Gemini 3.8 Flash (Low)") gives the model and effort, until the open pane's screen footer (`mode · model · effort`) has been seen; from then on the footer wins, since the file records a change only with the next message. The footer also gives them while agy has no transcript (a fresh agy, the pane after `/clear`).
- `PLANNER_RESPONSE`: a reply, with `thinking`, `content` and `tool_calls`. The calls have no ids (each gets `<step id>:call<n>`); the steps after the reply (`GENERIC` and the like, empty or not) are their results, in order, with agy's `Created At:` / `Completed At:` lines dropped. `run_command` becomes a Bash card (its `CommandLine` argument renamed `command`; an error when the output says `Command exited with code N.` with N ≠ 0, since agy marks no error for it), and `read_file`, `write_file` and `edit_file` become Read, Write and Edit cards (`Path` renamed `file_path`, so the summary is the path). Other tools keep their names.
  - A result step with status `RUNNING` is a background task (`running as a background task with task id: <conversation>/task-<n>`): its card stays running until the `SYSTEM_MESSAGE` from that task (`[Message] … sender=<task id>`) fills it with the rows under that header.
  - Calls still waiting for a result when your next message arrives (an approval closed with Esc: agy writes nothing for it) get an error result, "Cancelled (no result before your next message)".
- Other `SYSTEM_MESSAGE` steps (agy's own notes) are skipped.

agy runs inline (tmux keeps its scrollback). Its menus and busy row are parsed only for agy panes (another pane showing agy's text, such as a shell printing a capture, gets no menu card). It is `waiting` while a menu is up, `working` while its busy row shows (a braille spinner, two spaces, then `Generating...`, `Running command...` or its thought summary), else `idle`. agy's hooks have no event for "waiting on you", so the screen is used alone. Checked against agy 1.5.8.

## Finding a pane's pi session

A pane runs pi when the pane process or a descendant is named `pi` (and no Claude was found). pi stores sessions at `<agent dir>/sessions/--<cwd with / as ->--/<time>_<id>.jsonl`, where the agent dir is `$PI_CODING_AGENT_DIR` (pi-local uses its own) or `~/.pi/agent`.

1. **Clatter registry:** an entry with `"harness": "pi"`, the pi process's pid and a `sessionFile` (written by Clatter's pi extension) names the file exactly.
2. **Session directory:** otherwise the helper reads only `PI_CODING_AGENT_DIR`, `PI_CODING_AGENT_SESSION_DIR` and `HOME` from the process's environment, the `sessionDir` setting in `<agent dir>/settings.json` (a flat directory, relative to the cwd), and its cwd, and takes the newest `.jsonl` there written since the process started. A pi that hasn't saved a message yet has none, and the pane shows the screen view until it does. A resumed pi (`-c`, `--session`) counts as that too: pi hides its arguments, so its old file is picked up at the first new entry.
   - Two pi processes in the same directory with the same agent dir can resolve to the same file; it goes to one of them (see [One pane per session file](#one-pane-per-session-file)).
   - pi in a sandbox (another mount namespace) sees its own files at those paths: the helper reads them through `/proc/<pid>/root/…`. The same applies to the registry's `sessionFile`, Codex's home and a sandboxed Claude's config dir.
3. The session id (the file name after `_`) is remembered so `find_transcript` finds the file.

The file's header line (`"type": "session"`) selects the pi reader. Each pi entry is translated into the Claude record it corresponds to, then normalized the same way:
- `user` and displayed `custom` messages: user text. `assistant`: text, thinking and `toolCall` blocks (pi tool names map to Claude's for summaries: `bash` → `Bash`, `read` → `Read`, …), plus `⚠ <error>` when a turn ended with an error. `toolResult`: fills in its tool card. `bashExecution` (a `!command`): a Bash card with the output and exit code.
- `session_info` names the session. System prompts, model changes, usage, labels and compaction bookkeeping are skipped.
- Entries are shown in file order, current branch only: after `/tree`, the abandoned branch is hidden (see Branches below).

## State detection

Each Claude pane is `working`, `idle`, `waiting` or `unknown`. A pi pane is classified from its screen only: a pi selector → `waiting`, pi's busy line → `working`, its input box → `idle`, else `unknown` (see [protocol.md → pi selectors](protocol.md#pi-selectors) and the `status` field).

### Hook state files (optional)

- If `$TDROID_STATE_DIR/<sessionId>.json` exists and holds `{"event": "<HookName>", "t": <unix seconds>}` with `t` less than 60 s old, it decides the state:
  - `UserPromptSubmit`, `PreToolUse` → working
  - `Stop` → idle
  - `Notification` → idle if the screen shows the input box, else waiting (a menu, or a dialog the screen parser doesn't know, which hides the input box). Claude also sends it when a session has just sat idle.
- An older file, an unknown event or a parse error falls through to the screen.
- `agent/hooks/tdroid-state-hook.sh` writes them from Claude Code hooks. It's optional and not installed by default, since screen detection proved accurate; setup is in [helper.md → The hook script](helper.md#the-hook-script).

### Screen detection

Used when no fresh state file exists. The helper captures the pane (plain text), replaces U+00A0 with spaces, and checks in this order.
The formats were taken from real Claude Code 2.1.314 screens.

1. A numbered menu ([Prompt object](protocol.md#prompt-object-numbered-menu-on-screen)) → **waiting**.
2. A spinner line anywhere on screen, `<glyph> <Verb>… (12s · …`, or the text `esc to interrupt` → **working**.
   - The input box stays visible while Claude works, so this check must come before idle.
   - A finished turn leaves `✻ Brewed for 6s · done 7:52 PM` (no ellipsis), which doesn't match.
3. A dialog under a `▔▔▔` rule with no input box below it (2.1.332: the Settings dialog of `/cost`, `/status`, `/config`) → **waiting**: it holds the agent until you close it, and Claude's own sessions record says `waiting` for it too. Unless a busy row shows in it (`✻ Summarizing…`, rewind's "Summarize from here" on 2.1.353) → **working**.
4. The input box: a full-width `─` rule, a line that is `❯` (or starts with `❯ `), the rows its text goes on to (indented 2), and a `─` rule → **idle**. (The input box's `❯` is followed by U+00A0.) Several rows (a long or multi-line message in it, as after a rewind) count too; they read as unknown before 2026-12-20.
   Clatter's `bus_screen_input_line` uses the same input-box check.
5. Otherwise → **unknown**.

The thread view also treats a menu in the latest `screen` event as waiting, and an agent's busy line (`status`) as working, before the 5 s state check catches up.

## Transcript reading

Claude transcripts are append-only JSONL files that can be tens of MB. pi session files are read the same way (see above).

- **On `open`:** start at the last complete line and read backwards in chunks (64 KB, doubling) until 50 messages are collected.
  Each pass re-normalizes the whole window in forward order, so a tool result pairs with a tool call from an earlier chunk.
  A trailing partial line (Claude mid-write) is left for the follower.
  The event's `more` is `true` unless the read reached the start of the file with at most 50 messages on the current branch.
- **Following:** each poll reads the complete lines appended since the last offset. New messages and updated tool messages go out in one `messages` event.
- **Bad lines:** a line that raises while being normalized is skipped (it would fail the same way on every retry) and reported once as an `error` event; the lines after it are read as usual. Windows are read a line at a time, not as one block.
- **`history`:** with `before`, the same backward read, widened until the window holds that message with more than `limit` messages ahead of it, or reaches the start of the file. The cost grows with how far back the page is, not with the file size. The branch filter gives the same answer on a window as on the whole file: parents are written before their children, so the current branch's chain, once it leaves the window, never comes back. A `before` that isn't found reads the whole file.
- **Memory:** a normalizer keeps the newest 300 tool calls (`TOOL_KEEP`) for pairing results; a result for an older one is dropped. The per-transcript activity readers are dropped when no current pane uses their transcript.
- **`search`:** each raw line is checked for the ASCII part of every query word as bytes before any JSON parsing, so a non-matching file costs one read (a query with no such part, like `&&`, parses every line). A line that passes goes through the session's normalizer, as the chat reads it (a Codex rollout with the segments it continues, agy's steps); only user and assistant text counts. A file with hits is read once more, every line normalized, so only the current branch's hits count (see Branches below; a Codex chain is already its branch).

**Branches.** Claude entries point at their parent (`parentUuid`, or `logicalParentUuid` across a compaction), and pi entries at theirs (`parentId`). A rewind continues from an older entry and leaves the old branch in the file. The reader keeps only messages whose entry is an ancestor of the newest entry, plus the rest of a Claude reply that is partly one (parallel tool calls whose results came back out of order; same `message.id`) (sidechains always shown); tool results that hang off their tool call still fill in its card. A new prompt whose parent isn't the newest entry marks a rewind, and the follower reloads the tail with `initial: true`. This holds when the parent is older than the 50 messages loaded on open: the parent need not have been read. Replaying a real 2,000-entry transcript, normal flow never triggered it; an edited message did. A compaction's boundary (no `parentUuid`, a `logicalParentUuid`) counts like a prompt: rewind's "Summarize from here" summarizes from an older message, and its boundary continues from there.

**Claude's rewind seen on screen.** Claude Code's `/rewind` (Esc Esc) writes nothing to the transcript until the next prompt (checked on 2.1.353): "Restore conversation" (or "Restore code and conversation", or "Summarize from here") only redraws the screen and puts the chosen message back in the input box. So once the rewind dialog (a prompt with question `Rewind`) has been up, the next screen whose input box holds text is matched against your messages on the current branch (spaces ignored, as Claude wraps it in the box); the newest match ends the branch at its parent, and the helper sends a fresh `messages` list (`initial: true`). The cut is `(leaf, cut)`: it holds only while `leaf` is still the newest entry, and any newer entry reloads the branch from the file (the next prompt continues from the cut anyway). It is kept per transcript in `rewind.json` next to `STATE_DIR` (newest 50), because the helper restarts with every connection, and `open` and `history` apply it. Text in the input box with no rewind dialog before it (↑ recalls your last message) changes nothing. "Restore code" leaves the input box empty and the chat as it is.

agy's steps have no parent pointers. Its `/rewind` leaves the abandoned steps in the file and appends the new ones, from your new message on, reusing their indexes (… 96, 97, 36, 37). The reader keeps the current branch as a stack of steps: a message (`USER_INPUT`) whose index is at or below the top of the stack pops the steps it replaces, which marks a rewind (the follower reloads, as above). Any other step just goes on top, so one written late, with a lower index, is never taken for a rewind. An image id carries its step's time, so it finds that step's image, not one from an abandoned step with the same index.

agy's rewind seen at once. agy writes the rewind to its transcript only with your next message, but it cuts its conversation database (`<data>/conversations/<id>.db`, table `steps`, one row per step `idx`) at once (checked on agy 1.6.1, Esc Esc's chat-only picker). The helper reads that table's newest `idx` (read-only, `mode=ro`: agy has the database open) when the open pane's rewind picker (question `Rewind Conversation…`) closes (each poll for 4 s, until it finds a cut), and whenever the transcript of a conversation it saw rewound grows (a step of the abandoned turn written late). It cuts only when that `idx` fell below its value when the picker opened, and is below the newest step on the current branch: agy's database can trail its transcript by a whole exchange with no rewind at all (a live pane, 2026-12-20: 709 against 714), so a lower number alone proves nothing, and the pane being opened is no trigger (a rewind made while no app watched shows with your next message, as before). Then the branch ends at the step with that index: the same `(leaf, cut)` as Claude's, kept in `rewind.json`, and a fresh `messages` list (`initial: true`). An abandoned turn's running tool card leaves the chat with it. During a turn the database is ahead of the transcript (a step is in it from its start, in the transcript once it completes), and a database behind it is a rewind only right after the picker.

Codex's rewind writes a new segment file (above) a moment after Enter (up to about 3 s on codex-cli 0.179); the pane scan finds it, so for 4 s after the rewind mode (`Rewind to a message`) closes the pane list is refreshed every second instead of every 5 s.

Normalization rules and message ids: [protocol.md → Message object](protocol.md#message-object-claude-transcript-normalized).

## Activity (inbox sort)

Gives every pane, not just the open one, a recent-activity time for the inbox sort. The aim: a pane moves up only when there is something new to see.

- **Claude panes with a transcript:** dated by the transcript, checked every 5 s in both modes. A new line that the chat view shows (a message, or a tool result) sets activity to now. Screen changes (spinner, status line, redraws) never count. At start, the newest message's timestamp is the seed. The file is looked up afresh each check (pi, Codex and sandboxed Claude by the path the pane scan just found), so a resumed sandboxed agent, whose file is read through its new process's `/proc/<pid>/root`, keeps moving; a pane whose file changed is dated by its newest message again.
- **Other panes:** the sweep, every 3 s in foreground mode. One tmux invocation per batch of up to 40 panes, chaining `capture-pane -p -t %1 -S -5 ; display-message -p '<<<<nonce> %1 #{alternate_on}>>>' ; …` (each pane's capture, then a marker with a per-helper nonce). tmux stops a `;` list at the first failing command, such as a pane that closed since the last listing, so the batch is re-run from the pane after the first one without a marker. Each pane's chunk (visible screen plus 5 lines of scrollback, `-J`) is reduced to its last 8 non-blank lines without trailing blanks, then hashed, so a resize (another client attaching, a zoom) that only reflows the screen isn't activity.
  - **Full-screen programs** (alternate screen: htop, vim, less, pi): entering or leaving counts. Redraws while running don't.
  - **Normal screen:** a changed hash sets activity to now, unless the pane is a constant stream. A pane that has kept changing for `LIVE_AFTER` (60 s) with no pause longer than `QUIET_GAP` (30 s) is flagged `live` and stops moving. It loses the flag after 30 s of quiet, and its next change counts again.
- **tmux's `window_activity`** only seeds panes the helper hasn't seen, and panes alone in their window whose screen changed since the last save. It moves on any output, including redraws that change nothing visible, and it is per window, not per pane, so it isn't followed afterwards.
- **Across restarts:** the helper restarts with every connection, so it saves each pane's time, screen hash and alternate-screen flag to `activity.json` (next to `STATE_DIR`, by default `~/.cache/tdroid/activity.json`) every 10 s and on exit. At start, a pane keeps its saved time if its screen is unchanged, it is still full-screen, or it shares its window with other panes (there `window_activity` would be the newest output of any of them: a sibling's spinner dated idle shells "now" at every reconnect, fixed 2026-11-10). The file is ignored after a tmux server restart (pane ids are reused), using tmux's `#{start_time}`, and a helper that sees the server restart under it (checked at each pane-list refresh) drops its in-memory times and hashes. Several helpers can run at once, so a save re-reads the file and merges under an `flock`: per pane the newer time wins, and the screen hash and flag come from whichever helper took them last (`s` in the file).

## The app

Kotlin and Jetpack Compose, one activity. Package `dev.tmuxdroid`, sources in `app/src/main/java/dev/tmuxdroid/`.

| file | role |
|---|---|
| `TdroidApp.kt` | Application. Installs the full BouncyCastle provider and creates the `Hub`. |
| `Hub.kt` | App-wide state: server configs, connections, panes, the open thread, search, snippets, notifications. Not a ViewModel, so connections outlive the activity. |
| `Agent.kt` | Protocol data classes and `AgentConnection`: one SSH connection running the helper, with request/reply matching, an event stream, reconnect and an offline queue. |
| `Ssh.kt` | `KeyManager` (the phone's ed25519 key) and `HostKeyStore` (host-key pinning). |
| `Screens.kt` | Compose UI: inbox, thread, servers screen, dialogs. |
| `Ansi.kt` | Turns `capture-pane -e` output into styled text. Handles SGR only: 16/256/24-bit colour, bold, dim, italic, underline, reverse. |
| `Notifier.kt` | Notification channels and per-pane notifications. |
| `WatchService.kt` | Foreground service that keeps the process alive while background notifications are on. |
| `MainActivity.kt` | Navigation (`inbox`, `thread/{server}/{pane}`, `settings`) and notification-tap handling. |

### Data flow

- **Connect:** `AgentConnection` connects with sshj, authenticates with the phone's key and execs the helper. On `hello` it flushes queued input, the Hub sends `mode`, and if a thread on that server is open, sends `open` again.
- **Inbox:** `panes`, `activity` and `state` events update the Hub's per-server pane lists. The inbox reads them.
- **Open a thread:** the Hub cancels that pane's notification, sends `close` to the previous pane's server if it was a different server, then `open`. `screen` and `messages` events for any other pane are ignored.
- **Leave a thread:** the thread screen sends `close` when it leaves the composition (back button or system back). The back arrow (and a kill-pane reply) pops only while its screen is the top entry, so a second tap on a screen still fading out can't pop the inbox and leave an empty back stack (a blank app).
- **Closed pane:** while connected, the thread shows a "pane is gone" banner once the pane list (`paneIds` when a session is chosen) no longer has the open pane. It keeps the pane's last listing (`Hub.lastPane`) for the title and view, and turns Send and Insert off.
- **Input:** `send`, `keys`, `type` and `wheel` are fire-and-forget. While a server is disconnected only `send` is queued, for at most a minute (dropped then, even while still offline, with a note), and sent after the next `hello`; the others are refused, with a note. Other requests fail while offline.

### Liveness

- sshj's `KEEP_ALIVE` provider sends a keepalive every 15 s in the foreground (60 s in the background) and disconnects after 5 unanswered.
- The app pings the helper every 30 s in the foreground (every 90 s in the background) with a 10 s timeout. A missed reply closes the connection, which triggers a reconnect.
- Reconnect uses exponential backoff from 1 s up to 30 s, reset after a successful `hello`. A host-key mismatch stops retrying.
- Requests time out after 15 s (`search`: 60 s).

### Foreground and background

- When an activity becomes visible, all enabled connections start, all pane notifications are cleared, and every helper is put in `foreground` mode.
- When no activity is visible, every helper is put in `background` mode. Then:
  - With "Background notifications" off, the connections stop after 60 s.
  - With it on, `WatchService` (foreground service, type `specialUse`) keeps the process and connections alive, and `state` events turn into notifications.
