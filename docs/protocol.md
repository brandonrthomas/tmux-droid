# Helper protocol (v1)

The wire protocol between the app and `tdroid-agent serve`. This file is the single source of truth for it.
The code lives in `agent/tdroid_agent.py` (class `Server`) and `app/.../Agent.kt` (`AgentConnection` and the data classes).

## Framing

- One JSON object per line, UTF-8, `\n`-terminated, in both directions.
- **Request** (app → helper): `{"id": <int>, "op": "<name>", ...args}`
- **Reply** (helper → app): `{"id": <same>, "ok": true, ...result}` or `{"id": <same>, "ok": false, "error": "<text>"}`
- **Event** (helper → app, unsolicited): `{"ev": "<name>", ...}`. Events have no `id`.
- Everything the helper writes to stdout is protocol. Diagnostics go to stderr, prefixed `[tdroid-agent]`.
- Replies usually come in request order. Exceptions: `search`, `history`, `file` and `list-dirs` run on their own threads, and the ops that type into a pane (`send`, `pick`, `keys`, `type`, `wheel`) on one of their own, which runs them in the order they came, so their replies can arrive after later replies. Match on `id`.
- When stdin closes (also on the idle timeout, SIGTERM or SIGHUP), the helper first runs the input requests it has already read, for up to 10 s, then exits.
- Half an emoji in a text (a lone surrogate, `"\ud83d"` in JSON) isn't valid UTF-8: it goes out, and into tmux, as U+FFFD.

### Errors

- A line that isn't JSON: `{"id": null, "ok": false, "error": "malformed JSON: …"}`. The helper keeps running.
- A line that is JSON but not an object: `{"id": null, "ok": false, "error": "request must be a JSON object"}`.
- No `op`: `missing 'op'`. Unknown op: `unknown op: <name>`.
- Ops that take a pane and get none: `missing 'pane'`.
- A failed tmux command: `tmux error (<exit code>): <tmux stderr>`. A tmux call that takes over 10 s: `tmux command timed out: …`.

## On start

The first line is always `hello`:

```json
{"ev":"hello","agent":"tdroid-agent","version":"0.4.0","proto":1,"host":"example-host","tmux":"3.4",
 "ops":["ping","list","open","close","snapshot","history","send","keys","type","new-window","rename-window","kill-pane","mode","search"]}
```

- `version` is the helper's version. `0.2.0` added `ops` here, `more` on the initial `messages` event and the `error` event. `0.3.0` added chunked `upload` (`token`, `part`) and `warning` on `new-window` / `split-pane`; the app sends upload parts only to a helper reporting 0.3.0 or later. `0.4.0` added `pick`, `prompt.id` and `send`'s `prompt` (see [Answering a menu safely](#screen-details)). `proto` stays 1 because every addition is a new field or event an older app ignores.
- `ops` lists the op names this helper handles (its dispatch table). An app can check it before sending a newer op instead of waiting for `unknown op`. A 0.1.0 helper sends no `ops`.
- `host` is the short hostname (`platform.node()` up to the first dot).
- `tmux` is the `tmux -V` version, or `"unknown"` if that fails.
- Right after `hello`, the helper sends one `panes` event with the full list. If tmux couldn't list the panes (a timeout, a stuck server), it sends an `error` event (`where: "list_panes"`) instead, and the first refresh that works sends `panes`, even an empty list. A `panes` event is never sent for a failed listing: `[]` always means there are no panes (no tmux server running counts as none).

## Pane object

```json
{
  "id": "%53",
  "session": "0", "window": 4, "windowName": "work", "index": 0,
  "title": "…",
  "cwd": "/home/user/project",
  "cmd": "claude",
  "active": true,
  "width": 191, "height": 29,
  "activity": 1761879000,
  "claude": null
}
```

| field | meaning |
|---|---|
| `id` | tmux `pane_id`. Stable for the pane's lifetime and the key everywhere: a pane is listed once, also when its window is linked into several sessions (it then has the first one's `session` and `window`). Unique per tmux server only. |
| `session`, `window`, `windowName`, `index` | `session_name`, `window_index`, `window_name`, `pane_index` |
| `title` | `pane_title` |
| `cwd` | `pane_current_path` |
| `cmd` | `pane_current_command` |
| `active` | The pane is the active pane of its session's active window. |
| `width`, `height` | Pane size in cells (80×24 if tmux returns something unparseable). |
| `activity` | Unix seconds: when the pane last had something new to see. Rules in [architecture.md → Activity](architecture.md#activity-inbox-sort). tmux's `#{window_activity}` only seeds panes the helper hasn't seen. |
| `workspace` | Only for an agent (Claude, pi, Codex) started by sbx: the last component of `SBX_WORKSPACE` from the agent process's environment (sbx sets it to the workspace, for an encrypted sandbox its decrypted mount point), since the pane's `cwd` is only where sbx was launched. Only that variable is read. |
| `live` | `true` while the pane changes constantly (a log, a ticker). Its `activity` then stays put. |
| `claude` | `null` for a pane that doesn't run Claude Code, else a Claude object. |

### Claude object

```json
{"sessionId": "20d6d448-…", "name": "my session", "transcript": true, "state": "idle"}
```

- `sessionId`: the Claude session id, or `null` when the pane runs `claude` but no session could be matched.
- `name`: the name the user gave, from Claude's own record of the running session (`nameSource` "user"), else the transcript's title: first non-empty of `custom-title`, `agent-name`, `ai-title` (the latest line of each kind wins). Else `null`.
- `transcript`: a transcript file was found. The app shows the chat view only when this is `true`.
- `state`: `working`, `idle`, `waiting` or `unknown`. See [architecture.md → State detection](architecture.md#state-detection).
- `harness`: `"claude"`, `"pi"` for the pi coding agent, `"codex"` for the Codex CLI, or `"agy"` for the Antigravity CLI (its conversation id, title, transcript and screen state). A Codex object's `name` is its thread name from `session_index.jsonl`; its session is the thread on screen (Codex 0.177: one of the threads its app-server daemon holds, matched by folder and the footer's title; see architecture.md), so right after `/clear` it has `sessionId` null and `transcript` false until the first message. A pi object has the same fields: `sessionId` is pi's session id, `name` its `/name`, `transcript` whether its session file was found, and `state` comes from pi's screen: `waiting` while a pi selector is open, `working` while its busy line shows, else `idle` (pi has no hook files). `history`, `open` and `search` work the same for both.

- `guessed` (only when true): the session was picked by a fallback (the newest file in the folder, start times), not matched exactly; the app marks the thread "guess".
- `shared` (only when non-empty): ids of other panes whose agent was matched exactly to this same session file. Two live agents are writing one session (one resumed the other's while it ran), so the transcript interleaves both; the app shows a banner in the chat view.

How a pane is matched to a session: [architecture.md → Finding a pane's Claude session](architecture.md#finding-a-panes-claude-session).

## Ops

| op | args | reply |
|---|---|---|
| `ping` | none | `{"t": <unix float>}` |
| `list` | none | `{"panes": [Pane…]}`. An error reply when tmux couldn't list the panes; `[]` only when there are none. |
| `open` | `pane` | `{}`. Starts streaming `screen` events (and `messages` for a Claude pane with a transcript) for this pane. One open pane per connection: opening another replaces it. In a window with several panes, the pane is zoomed to fill the window while open; `close`, opening another pane, `mode background` and the helper exiting (EOF, idle timeout, SIGTERM/SIGHUP) put the window back as it was, unless the user changed it meanwhile. |
| `close` | `pane` | `{}`. Stops streaming if `pane` is the open pane; otherwise does nothing. |
| `snapshot` | `pane`, `scrollback` (lines, default 0) | `{"text", "width", "height", "cursor": {"x", "y"}, "prompt", "status", "cmd"}`. Same fields as a `screen` event, plus `cmd`, the pane's foreground command. |
| `history` | `pane`, `before` (message `uuid` or null), `limit` (default 50) | `{"messages": [Msg…], "more": bool}`. Chronological. With `before`, the `limit` messages just before it, and `more` says whether older ones exist. With `before` null, the last `limit` messages, and `more` as on the initial `messages` event (`false` only when the read reached the start of the file with no more than `limit` messages on the current branch; earlier helpers always said `true`). With a `before` that isn't found, the last `limit` messages, and `more` says whether there are more than `limit`. A pane without a transcript gets `{"messages": [], "more": false}`. Runs on its own thread (a page far back can take seconds) and always replies; a bad `limit` gets an error reply. |
| `send` | `pane`, `text` (default `""`), `enter` (default `true`), `replace` (default `false`) | `{}`. See below. |
| `pick` | `pane`, `prompt` (the menu's `id`), and one of `option` (index into its `options`), `apply` (index into its `apply`), `effort` (`"Left"` / `"Right"`) | `{}`. One tap on a menu card. See below. |
| `keys` | `pane`, `keys` (list of strings) | `{}`. Each element is sent with its own `tmux send-keys -t <pane> -- <key>` (not `-l`), so tmux key names work: `Escape`, `C-c`, `Enter`, `Up`, `Down`, `Tab`, `BTab`, `1`, `y`. The `--` keeps a key that starts with `-` from being read as an option: `-` or `-l` is sent as that text. Two `Escape`s in a row go 0.1 s apart: back to back, agy 1.6.1 reads them as one Alt+Esc. |
| `type` | `pane`, `text` | `{}`. Live typing: `tmux send-keys -l -- <text>`, so the text arrives literally (key names and leading dashes stay text), with no paste and no Enter. |
| `new-window` | `session`, `cwd`, `cmd`, `name` (all optional) | `{"pane": "%x"}`, the new window's pane id, plus `warning` (text) when the window was made but typing `cmd` into it failed: the pane exists, so don't retry (that makes a second one). A `cwd` that isn't a directory gets the error `no such folder: <path>`. | A `cmd` is typed into the new pane's shell followed by Enter (not handed to tmux to run), so it gets the user's shell setup (PATH, aliases) and the pane stays when it ends.
| `split-pane` | `pane`, `direction` (`right` or `below`), `cwd` (optional; default the target pane's current directory; `~` expanded), `cmd` (optional) | `{"pane": "%9"}`, the new pane id. `tmux split-window -t <pane> -h|-v -c <dir>`, then `cmd` (if any) typed into the new shell with Enter, as for `new-window` (including `warning`). |
| `list-dirs` | `path` (default `~`; `~` expanded), `hidden` (default false) | `{"path", "parent", "dirs", "truncated"}`: the resolved absolute path, its parent (equal to `path` at `/`), immediate subdirectory names sorted case-insensitively (symlinks to directories included; dot-dirs only with `hidden`), at most 500 with `truncated: true` beyond that. A name that isn't valid UTF-8 is left out. Not a readable directory → error reply. Runs on its own thread, counted among `file`'s 4 (more get its `busy` error). For the app's folder picker. |
| `make-dir` | `path` (the parent; default `~`, expanded), `name` (one path component: no `/`, not `.` or `..`) | `{"path"}`: the new folder's absolute path. Creates exactly one folder (no parents); an existing name, a missing parent or a permission problem → error reply. For the folder picker's New folder. |
| `sessions` | none | `{"sessions": [{"name", "windows", "attached", "created"}], "current"}`: the tmux server's sessions (`[]` with no server) and the one this helper works on (`null`: all). |
| `session` | `session` (a name, or `null` for all) | `{"session"}`, then a `panes` event. From then on the helper lists, sweeps and tracks only that session's panes; what it tracked for the others is dropped (a switch back starts them afresh). An unknown name is an error. While a session is chosen, `panes` events carry `session` and `paneIds` (every pane id on the server), so the app keeps the other sessions' pins and unread marks. |
| `new-session` | `name` (no `.` or `:`), `cwd` (optional) | `{"pane", "session"}`: `tmux new-session -d -s <name>`; starts the tmux server if none runs. |
| `rename-window` | `pane`, `name` | `{}`. Renames the window that holds `pane`. |
| `kill-pane` | `pane` | `{}` |
| `image` | `image` (an id from a message's `images`: `<entry uuid>:<block index>`) | `{"mediaType", "data"}` (base64): a pasted image from the open pane's Claude transcript. The entry is found by searching the file from its end. |
| `upload` | `name` (only its extension is used), `data` (base64, at most 256 MB decoded) | `{"path"}`: the file saved as `~/.cache/tdroid/uploads/<time>-<random>.<ext>` (next to `STATE_DIR`), mode 600, directory 700. Files older than a week are removed on each upload. For images the user wants an agent to see. Optional `token` + `part` send a file in parts: see [`upload`](#upload) below. |
| `file` | `pane`, `path` (a link's raw target), `base` (optional folder), `offset` (optional, default 0) | `{"path", "kind", "size", "line", "offset", "data"}`: a file a link in the pane points at, read-only. See [`file`](#file) below. |
| `wheel` | `pane`, `up` (bool, toward older), `count` (1-50, default 1) | `{}`. Mouse-wheel notches at the pane's centre, as raw bytes (`send-keys -H`): SGR (`ESC[<64;x;yM`, 65 for down) when the program asked for SGR, else legacy X10. Error reply if the program has no mouse reporting on. The app turns drags on a full-screen screen into these. |
| `search` | `query`, `limit` (default 30) | `{"results": [{"pane", "count", "snippets": [{"role", "text"}]}]}`. See below. |
| `mode` | `mode`: `"foreground"` or `"background"` | `{}`. See below. |

### `send`

- `replace: true` (Claude, Codex and agy panes) first empties the agent's input line when it holds text (see `input` under [`screen` details](#screen-details)): Down to the box's last row, `C-e`, then `C-u` for each row and each line break (checked on Claude Code 2.1.353, where `C-u` clears a row back to its start and, at a row's start, joins it to the row above, and on agy 1.6.1; `C-c` would stop a turn in progress, and Esc Esc on an empty line opens the rewind list). It reads the screen again for up to a second, twice; if the line still isn't empty, or no input box the helper knows shows (also in a pi pane or one with no agent), nothing is pasted and the reply is an error, also sent as an `error` event (`where: "send"`), since the app ignores replies to input. The app sets it when its composer took the text from the input line (after a rewind), so the edited message replaces the old one instead of being glued onto it.
- Non-empty `text` goes through a tmux buffer named after the helper's pid: `load-buffer -b tdroid-paste-<pid> -` then `paste-buffer -p -d -b tdroid-paste-<pid> -t <pane>`, so two helpers sending at once can't paste each other's text. If the paste fails (the pane closed), the buffer is deleted and the error is the reply.
  - `-p` uses bracketed paste when the program in the pane asked for it, so multi-line text arrives as one paste.
  - `-d` deletes the buffer after pasting.
- If `enter` is true, the helper then sends `send-keys -- Enter`. After a paste it waits 150 ms first, so the program finishes handling the paste and the Enter submits instead of landing inside the text.
- Empty `text` with `enter: true` sends a bare Enter.
- A `send` to the open pane speeds its screen polling back up to 100 ms.

### `new-window`

- `session` → `-t <session>:`. Without it, tmux picks the session.
- `cwd` → `-c`, with `~` expanded by the helper (tmux doesn't expand it). The home directory is the SSH user's. A path that isn't a directory gets the error reply `no such folder: <expanded path>` and no window (tmux would quietly open it in `~`).
- `name` → `-n`. Names and folders (here, in `split-pane`, `new-session` and `rename-window`) reach tmux with each `#` doubled, since it expands formats in them (`#(…)` would run a command), and a trailing `;` escaped.
- `cmd` is typed into the new pane's shell with `send-keys -l`, then Enter. Without it, the window just runs the default shell.
- A multi-line `cmd` runs line by line: each newline ends a command, as if typed. (A bracketed paste wouldn't keep the lines together: the new shell hasn't started, so it hasn't asked for bracketed paste, and tmux adds the markers only for a program that has.)
- If typing `cmd` fails, the reply is still ok with the pane id and a `warning`.

### `upload`

- Single shot (no `token`): `data` is the whole file, as before.
- In parts (helper 0.3.0+): every part carries the same `token` (8-32 letters or digits, chosen by the app), `part`, and its own base64 `data` (non-empty); `name` matters only on `last`.
  - `first`: creates `uploads/.part-<token>` (mode 600, `O_EXCL`) and appends the data. Reply `{}`. A part file already there for that token → error.
  - `middle`: appends. Reply `{}`.
  - `last`: appends, renames the part file to the final name (as for a single shot, extension from `name`) and replies `{"path"}`.
- Errors: a bad `token` or `part`; `middle`/`last` for a token with no part file (never started, finished, deleted, or expired); more than 256 MB decoded in total for a token (the part file is deleted).
- Part files untouched for an hour are removed on every `upload` call.

### `file`

- `path` is the link target as written: `file://…` (percent-decoded, host ignored), an editor's `vscode://file/…` (also `vscode-insiders`, `cursor`, `windsurf`), `sandbox:/…` (ChatGPT's download links, which Codex writes), absolute, `~/…`, or relative. A `#fragment` is dropped (`#L12`, `#L12-L20`, `#L12C3` give the line), and so is a `:12` or `:12:5` suffix. A relative path that doesn't exist and has a `%` is tried percent-decoded too (`My%20Notes.md`).
- Relative to `base` when given (the app sends a viewed file's folder for the links inside it), else to the pane's agent folder: the working directory of the pane's Claude, pi, Codex or agy process, or the pane's current path when it runs none. A sandboxed agent's paths are read as it sees them (through `/proc/<pid>/root`).
- Reply: `path` the resolved absolute path (in the agent's view), `kind` (`image` by extension: png, jpg, jpeg, gif, webp, bmp; else `markdown` for `.md`/`.markdown` or `text` when the first 8 KB are UTF-8 with no NUL; else `other`), `size` in bytes, `line` (int or null), `offset`, and `data`: base64 of up to 256 KB from `offset` (small, so other events get through between chunks). To read more, ask again with `offset`, sending the resolved path back as a `file://` URI; the app loads viewed files and saves `other` files this way. At most 4 reads (with `list-dirs`) run at once: more (each stuck on a hung network mount, say) get a `busy` error.
- Errors (`<reason>: <path>`): `not found`, `it is a folder`, `not a regular file` (a FIFO or device), `too big (<n> bytes, max 52428800)`, `can't read it (<reason>)`; also `missing 'path'`, a bad `offset`, and tmux's error for an unknown pane.
- Runs on its own thread (a hung network mount can't stall other requests) and always replies.

### `search`

- Searches the session files of the panes in the helper's current pane list whose agent object has a `sessionId`: Claude, pi, Codex and agy.
- A message matches when its text contains every whitespace-separated word of `query`, case-insensitive.
- Each line goes through the session's normalizer, as the chat reads it: a Codex rollout is read with the rewind/fork chain it continues (each earlier segment up to the point it was continued from), agy's transcript as its steps.
- Only the current branch counts, as in the chat. Claude and pi: messages on the entry tree's current branch; agy: the steps its `/rewind` left in place (a Claude or agy rewind seen on screen counts at once, as in the chat); Codex: its segment chain, which is already the branch. A file with hits is read once more, every line normalized, to find its branch.
- Only user and assistant message text is searched. Tool input and output, thinking, notices, `isMeta` lines and system-injected user text (see the normalization rules below) are not.
- `count` is the number of matching messages. `snippets` holds the last 3 matches, each about 160 characters around the first query word.
- Results are sorted by `count`, highest first, and cut to `limit`.
- An empty `query` gets `missing 'query'`.
- Runs on its own thread: reading every transcript can take seconds, and pings must keep flowing. It always replies: a bad `limit` gets an error reply, and a transcript that can't be searched is skipped.

### `mode`

- `foreground` (the default at start): screen and transcript streaming for the open pane, the activity sweep, pane-list refreshes and state checks.
- `background`: the open pane is closed (the app must send `open` again later). Screen, transcript and activity polling stop. Pane-list refreshes (`panes`) and state checks (`state`) carry on at the same 5 s rate.
- Used by the app whenever none of its screens is visible.

## Events

| ev | fields | when |
|---|---|---|
| `hello` | `agent`, `version`, `proto`, `host`, `tmux`, `ops` | Once, first line. See [On start](#on-start). |
| `panes` | `panes: [Pane…]` | Once after `hello`. Then whenever a refresh (every 5 s, both modes; at once when the open pane's agent leaves the foreground, seen at the screen poll) finds a change in the set of panes or in any field other than `activity`. |
| `activity` | `pane`, `activity`, `live` | A pane has something new (screen sweep every 3 s in foreground; Claude transcripts every 5 s in both modes), or its `live` flag changed. |
| `state` | `pane`, `state`, `prev`, `prompt` | A Claude pane's state changed (both modes; checked every 5 s). Not sent for a pane's first check after start. `prompt` is the on-screen menu when `state` is `waiting`, else `null`. |
| `queued` | `pane`, `messages` (list of strings) | The open agent pane's messages typed while it works and not yet delivered: Claude's from `queue-operation` lines in its transcript, without its own `<task-notification>` notices, which wait in the same queue but after the user's messages (a `dequeue` line doesn't name what was taken: it is the oldest message; `popAll` empties the list, and a delivered message, `promptSource` "queued", leaves it) (a queued /command or image has no text there: it comes from Claude's screen, the first row of each `❯ …` block above the one `⎿  Queued · …` row, matched from the newest up, else "(queued message)"), pi's from its screen (`Steering: …` / `Follow-up: …` rows above `↳ … to edit all queued messages`; one truncated row each, as pi draws them); Codex's from its screen (the `↳ …` rows under `• Messages to be submitted after next tool call`, sent with Enter while it works, first; then those under `• Queued follow-up inputs`, queued with Tab); agy's from its screen (`▸ … (alt+m to send immediately)` rows). Sent after `messages` on open and whenever the list changes. A message Claude takes in mid-turn arrives as an ordinary user message (from its `queued_command` attachment); one sent at the end of the turn, as its own prompt. |
| `session` | `pane`, `model`, `effort` (either may be null) | The open agent pane's model and effort, from its session file (not the screen, so it works for sandboxed and encrypted sessions and when the screen doesn't show it). Claude: the newest reply's `message.model` (not `<synthetic>`) and that same record's `effort` (null when that record has none, not an older record's). pi: `model_change` / `thinking_level_change` entries and replies' `model` / `thinkingLevel`. Codex: `turn_context`'s `model` / `effort` and `thread_settings_applied`. agy: the `Model Selection` settings change in your messages ("Gemini 3.8 Flash (Low)" → model and effort `low`), until its screen footer has been seen: from then on the footer at the right end of agy's bottom row (`mode · model · effort`, `auto · Gemini 4 Neon · medium`) wins, since agy's file records a change (`/model`, a resume with `--effort`) only with the next message. The footer also gives them before agy has a transcript (a fresh agy, the pane after `/clear`). The mode may hold hyphens (`accept-edits`), and segments after the effort (`· 1 task(s)`) are ignored. Sent on open and when it changes. |
| `screen` | `pane`, `text`, `width`, `height`, `cursor: {x, y}`, `prompt`, `status`, `input`, `alt`, `mouse`, and scrollback fields (see below) | The open pane's screen changed (foreground mode only). Also sent once right after `open`. |
| `messages` | `pane`, `initial` (bool), `messages: [Msg…]`, `more` (bool, only with `initial: true`) | `initial: true` on `open`, with the last 50 messages of the current branch (none for a file with no messages yet, such as Claude's new file after `/clear`), again after a rewind (a new prompt or a compaction continued from an older message, Claude's rewind seen on screen, or agy's seen in its database: see [architecture.md → Branches](architecture.md#transcript-reading)), and again (replacing the list) when the open pane's session file first appears or changes (checked with each 5 s pane refresh). `more` says whether older messages exist than the ones sent: `false` when the backward read reached the start of the file and found no more than 50 messages on the current branch, else `true` (so "Load older" can be hidden for a short conversation). Then `initial: false`, without `more`, for every new message and for every tool message updated by its result. **The app must upsert by `uuid`.** |
| `error` | `error`, `where` | A step of the helper's poll loop raised an exception: `error` is a short message (`"<ExceptionType>: <text>"`, at most 200 characters), `where` the step's function name (`_refresh_panes`, `_do_sweep`, `_check_states`, `_check_claude_activity`, `_poll_screen`, `_poll_transcript`, or `_poll_loop` for anything outside them; also `list_panes` for a failed listing at start, `enrich_prompt` when matching a menu to its AskUserQuestion call failed (the plain screen prompt went out), and `open` when the first screen after an `open` failed, already answered `ok`). The loop carries on with its other steps and the next pass. At most one per `where` every 30 s, so a step that keeps failing doesn't flood; the full traceback goes to stderr. Three steps report differently: `_poll_transcript` sends each distinct error once (a transcript line that fails to normalize is skipped, so the chat carries on past it; a read error is retried every poll), `_refresh_panes` sends one when tmux couldn't list the panes (that refresh is skipped and the last list kept) and again only after a listing has worked in between, and `_poll_screen` sends one when the open pane can't be captured and again only after a capture has worked in between; meanwhile that pane is polled every 2 s instead of every 100 ms. A pane that closed (tmux: `can't find pane`) sends none: it isn't a failure, and the next `panes` event no longer lists it. Non-fatal: the connection stays up, though whatever that step feeds (pane list, states, the open pane's screen) may be stale while it fails. The app shows it in the thread's status strip. |

### `screen` details

- `text` is `capture-pane -p -e -J` output: the visible screen only, with SGR colour escapes and wrapped lines joined.
- The text, cursor, size, flags and scrollback of one event come from a single tmux invocation (commands chained with `;`), so they describe the same moment.
- `cursor` is tmux's `cursor_x`/`cursor_y`.
- `alt`: the pane is on the alternate screen (a full-screen program). It has no scrollback.
- `mouse`: the pane's program turned on mouse reporting (Claude, full-screen pi, htop), so `wheel` scrolls it.
- `live` (pi and agy panes with a session file while their busy line shows, and Codex panes with one while its turn is open): the screen rows for the turn in progress, with colours: from just after your last message (by its first line; the top of the screen if it scrolled away) to the busy line. For Codex, to the first of its `Working` row, its queued block and its input box (0.177 draws a rule above the input box, which is left out); Codex writes a reply to its rollout only when the reply is complete, and hides its busy line while streaming one. agy: from its echo of your message (`> …`) to its busy row. For both, your message's echo is the row whose text begins your message (for Codex, an echo below that one wins: a message the session file doesn't have yet, read a moment after Codex draws it, so the block starts under it and its rows) (so an early wrap still matches; markdown markers `*`, `` ` ``, `_` and `~` are ignored on both sides, since Codex draws your bold and code text styled, without them); with none (a message not in the session file yet, an image on its own), the lowest echo. The rows an echo wrapped onto are skipped, also when its first row has scrolled off the top, and so is Codex's one-row copy of your message pinned at the top (`› …`, cut short with `…`). When the echo is on screen (below the top row), the block is the whole turn and replaces what was kept instead of being merged as below, since Codex redraws rows in place. Each block starts with the colour codes in effect where it was cut out of the screen (tmux carries an attribute over the rows after it), and a window spliced after kept rows starts with `ESC[0m`. `null` while a menu is up (its rows would repeat the prompt card). pi writes an assistant message to its session file only when it completes, so this is the only place its streaming reasoning and reply exist until then. The helper keeps the whole turn while the pane is open: it remembers where the last screen window began in what it has, finds how far the screen scrolled by matching the new window's top 3 rows there (equal, or the old row a prefix of the new one; 2 of 3 when pi redrew one of them), and replaces everything from that point with the new window, since pi redraws the block it is still writing (a markdown span styled once it closes) while rows that scrolled off are final. No match at all: the window goes after what it has behind a ` …` row, nothing dropped. Merged this way, the text only grows (up to 600 rows). Rows the agent wrapped at the pane width are joined back: a row was wrapped when the next row's first word wouldn't have fitted after it within the width less the agent's margin (pi 2, Codex 0, agy 3), and the next row goes on at the same indent, or under a list item: deeper than the item, up to its text's column (Codex indents items numbered 10 and up one column short of it; a reply's `• 1. ` first item is a list item too). Never joined: a row that starts a list item (to the one above), table and box rows (starting or ending with a box char such as `│ | ┌ ─`, or mostly such chars), a ``` fence, and a row ending in `{ } ; ) ]`. Reset when the turn ends, a new prompt starts one, or the pane width changes. Panes opened mid-turn start from what the screen shows. `null` otherwise.
- Scrollback (normal screen only), kept exact with tmux's `history_size`:
  - `history` + `historyReset: true`: replace the scrollback with these lines (up to 500). Sent on `open`, after the history shrinks (cleared), when more than 500 lines scrolled off at once, and, when tmux's history is full and lines roll off uncounted, at most every 2 s.
  - `historyAppend`: the lines that scrolled off the top since the previous event, oldest first.
  - Both are `capture-pane -p -e -J` text, starting with `ESC[0m`: each chunk's colours start from the defaults, not from where the app's scrollback ends (a prompt's bold blue). The event is also sent when only the scrollback changed.
- `intro` (only while the open agent's chat is empty: no session file yet, or none of its messages yet, such as Claude's new file right after `/clear`): what its screen says about the session, `{"agent", "version", "details": [...], "status": [...]}`. Claude: the `Claude Code v…` row and the rows under it at that column until a blank one, at most 3 (beside the logo: model and plan, folder; a narrow pane stacks the title above the logo and puts model, plan and folder on 3 rows beside it), and the rows under its input box (mode hints like `(shift+tab to cycle)` dropped). pi: its footer (context use, model • thinking, folder). Codex: the version from `>_ OpenAI Codex (v…)`, the folder row under it, and the model and effort from the row under its input box. agy: the version from `Antigravity CLI …`, the rows under it (model, folder; the Google account row left out), and `mode · model · effort` from its bottom row. `null` otherwise. The screen is sent again, even if the text didn't change, when the 5 s pane refresh first recognises the pane's agent, when its session file appears, and when the chat goes from empty to not (or back), so a fresh agent's still screen gets its intro within one refresh and loses it with the first message. Likewise when a Claude menu's AskUserQuestion call reaches the transcript (read at most every 2 s, see `preview`), so a still question menu drawn before that gets the call's text.
- **Answering a menu safely** (helper 0.4.0):
  - `prompt.id` names a menu: a hash of its question, detail and option labels, as the screen has them (the detail with the rows `detail` leaves out, without a list position). The highlight, the effort level and the key presses don't change it.
  - `pick` reads the screen again first. Another menu, or none: nothing is sent, and the reply is `ok: false` with an `error` that starts with `menu changed`. A numbered option is sent as its number. For an arrow menu the helper sends the arrows, reads the screen until the highlighted row's label is the one picked, and only then sends Enter; if that doesn't happen within about a second it sends no Enter and says so. The label must be there on two reads in a row, at the picked place too unless the list scrolled; in a scrolled list a label that two rows share is refused. A digit that needs an Enter (AskUserQuestion with previews) is checked the same way. An `apply` item, an `effort` key and an option that only moves the highlight (Claude's `/model`) are sent as they are.
  - `send` takes an optional `prompt`: the `id` of the menu the app was showing, `""` for none. If another menu is up by then, nothing is pasted and the reply's `error` starts with `menu changed`. Without the field, `send` works as before.
  - `keys` is not checked: it is the user's own key press.
  - The app falls back to `keys` when `pick` isn't in the `ops` of the helper's hello.
  - A Codex, agy or pi screen with no menu, busy row or input box that the helper knows has the state `unknown`, not `idle` (also while Codex's session file shows its turn open). Known input boxes: Codex's composer between `─` rules, or without them over its `<model> · <folder>` footer; agy's box with at most 3 rows under it, not counting rules and its background agents (`  ● Tool(…)  …` rows) or running tasks (`  ● [13:34:28] … running`), any number, or its slash list; pi's editor between the two lowest rules, unless a blank row and then text follow the upper one (a selector).
- `prompt` is parsed from the screen with the escapes stripped. `null` when no menu is on screen.
- `status` is the agent's busy line without its spinner glyph, or `null`: Claude's spinner line (`Pondering… (12s · ↓ 93 tokens · …)`), Codex's busy row up to its first ` · ` (`Working (3s • esc to interrupt)`; only a row with `(<n>s … esc to interrupt)` in parentheses counts, not a footer's `· esc to interrupt`, agy's tip row or Codex's steer header; never in agy panes), agy's busy row after its braille spinner (`Generating...`, `Running command...` or its thought summary; agy panes only), or the text pi draws inside the rule above its editor (pi panes and `snapshot`; a spinner glyph, never a letter or digit, so Codex's `/resume` position row `──── 1 / 2 · 100% ─` is none; `── ⠧ Working ──` → `Working`; also `Compacting context... (…)`, `Auto-compacting...`, `Retrying (1/3) in 5s...`, `Summarizing branch...`). The lowest such line wins.
  Claude's busy row inside a dialog counts too (Claude Code 2.1.353: rewind's "Summarize from here" draws `✻ Summarizing…` over `esc to cancel` in its dialog, and the pane is `working`, not `waiting`).
- `inputPart`: text in Claude's input box that the helper can't give whole, so the app must not take it to edit (Send would replace all of it): some rows of a box that scrolls (`─── ↑ 137 more ───` / `─── ↓ 33 more ───` as its rules) or a `[Pasted text #1 +120 lines]` / `[Image #1]` label, when no message of the session fits it. `input` is `null` then; when one fits, `input` is that message's text. A `send` with `replace` empties such a box with one Ctrl+C, only while Claude is idle.
- Claude's shell mode (`!` typed first, its prompt then `!`) has `input` `"!"` or `"! <command>"`: what is sent there runs as a command.
- `input`: what Claude's input box, Codex's composer or agy's input box holds, `""` when empty, `null` when no input box shows (a menu or dialog in its place, another agent, or an unknown layout). The box is a `─` rule, a row starting `❯ ` (Codex `› `, agy `> `), the rows the text goes on to (indented 2, or blank), and a `─` rule, the lowest such on screen (Codex also draws a shaded block without rules: the lowest `› ` row over its `<model> · <folder>` footer); rows the agent wrapped (the next row's first word wouldn't have fitted in the rule's width less 6, agy 4) are joined with a space, others with a newline. A first row drawn dim or in any grey is a placeholder (Codex's `Ask Codex to do anything`, agy's `Auto mode: …`) and reads `""`. agy draws a rule over each of your messages too: a bold `> ` row is that echo, not its box (`null`). Always `null` while `prompt` is set. Once Claude's rewind has matched (see [architecture.md](architecture.md#transcript-reading)), it is that message's own text.
- Polling is adaptive. The interval drops to 100 ms after a change or a `send`. With no change it goes to 0.5 s after 2 s, then rises by 0.1 s per poll up to 1 s after 5 s. While the pane can't be captured (closed), 2 s.

## Prompt object (numbered menu on screen)

```json
{"id": "b4671b8b5dd44f49",
 "question": "Do you want to proceed?",
 "detail": "Bash command\nRemove a temp file\nrm -f ./x.tmp",
 "options": [{"key": "1", "label": "Yes", "selected": true}, {"key": "2", "label": "No", "selected": false}]}
```

Option fields: `key` (the digit, `""` for an item with no number), `label`, `selected` (the highlighted one), and two optional ones: `keys`, the keys that pick it when the digit alone doesn't (see below), and `description`, text drawn under the label (AskUserQuestion's option descriptions, Claude `/rewind`'s "No code changes", agy `/rewind`'s `(5m ago)`).

Detection:
- Each agent's panes are read with that agent's menus only (Claude `❯`, Codex `›`, agy `> `, pi `→ `); a pane with no agent has no prompt.
- A menu must be live: no input box of the agent (Claude's `❯` between `─` rules, Codex's composer) below it or around it (a draft `1. …`), no newer menu below it (a cursor row, an option 1, a `▔` rule), even one the helper can't read, and a line with the word "esc" (not "esc to interrupt") within 8 lines after the options, such as "Esc to cancel" or "esc back", or else the nearest rule above the options is a `▔` rule (Claude's `/rewind` confirmation, a dialog under `▔▔▔` with no Esc hint). This is what tells a menu from your own numbered message, which Claude echoes with `❯`. Exception: Claude's AskUserQuestion layout (a preview box beside the options, or its `☐`/`☒`/`✔` header row within 4 rows above the question's first row) with no input box below counts as live without the hint (not for Codex's `›` menus, which never draw it), because a tall question can push its bottom rows ("Chat about this", the Esc hint) off the pane.
- An option line is `N. label` with up to 4 leading spaces, optionally preceded by a cursor: `❯ ` (Claude) or `› ` (Codex).
- In a Codex menu (`›` cursor), options also get `keys` (arrows from the highlighted option, then `Enter`) and labels with runs of spaces turned into ` — `, since Codex may not take a bare digit. Codex dialogs have no top rule: the question is the dialog's top row ("Would you like to run the following command?") and the detail is the rows between it and the options (`Environment:`, `Reason:`, `$ command`; up to 12), with the `$ command` row and the rows after it moved first (the app shows 3 detail rows), stopping at the conversation above (two blank rows, a row starting at column 0, or `Worked for …`).
- A menu is at least 2 consecutively numbered options with one of them marked by the `❯` cursor.
  The cursor is what tells a menu apart from a numbered list in Claude's output.
- A line indented 5+ spaces right after an option is wrapped option text and is joined onto its label. In AskUserQuestion's layout it is the option's description instead and goes to `description`; the label stays as drawn.
- In AskUserQuestion with previews a digit only moves the highlight, so each option gets `keys: [<digit>, "Enter"]`. Only a box that starts on the menu's first option counts.
- An option numbered 10 or higher gets `keys` (arrows from the highlighted option, then `Enter`): typed, `10` is a 1 and then a 0.
- AskUserQuestion with several questions draws an arrow-framed tab row (`← ☒ A  ✔ Submit →`), which counts up to 30 rows above the options. Its last step, **Review your answers** over Submit / Cancel, gets `question: "Review your answers"` and the answers (bars removed) as `detail`.
- If several menus are on screen, the lowest one wins.
- Claude's unnumbered lists (checked against Claude Code 2.1.332), when no numbered menu is found: the folder-trust prompt ("Accessing workspace:" over ` ❯ No, exit` / `   Yes, I trust this folder`) and `/rewind`'s list of your messages. `❯ ` at column 1-4 marks the highlighted item and the others start 2 columns further in (an echoed message starts at column 0, so it never matches); the list must be live, as above. Items are single rows (a row whose first word wouldn't have fitted on the row above, by the rule's width less 4, goes on with that label), unless blank rows separate them (`/rewind`): then an item's first row is its label and the rows under it its `description`. A long `/rewind` list scrolls: its `↑ 9 more` / `↓ 2 more` rows (the `↓` one can sit two blank rows below the last item) go to the end of the detail, never into an option. Options get `"key": ""` and `keys` (arrows from the highlighted item, then `Enter`). The question is the dialog's first row under its rule, the detail the rows after it.
- agy menus (approvals, the trust prompt, `/model`, `/rewind`'s picker and Esc Esc's chat-only one; parsed only in agy panes) mark the highlighted item with `> ` at column 0 and have a hint row with `↑/↓ Navigate` under the list (not the slash-command list shown while you type, whose hint has `tab Complete`). Options get `keys` (arrows, then `Enter`); a numbered option wrapped onto rows at column 0 is joined. There is no menu when agy's input box, or more than 3 rows (counted the same way), are under the hint, or rows of another dialog between the list and the hint. `/rewind`'s picker draws each item as a label row, a row under it (`    (5m ago)`, the option's `description`) and a blank row; a scrolled list's position (`[8-12 of 12 items]`) goes to the end of the detail, not into an option. The question is the row just above the list ("Run this command?"), the detail the rows above it up to the rule; when a blank row parts the list from the rows above it, those are a heading, and its first row is the question (agy 1.6.1's Esc Esc picker: "Rewind Conversation (chat only)", its detail "Workspace and artifact files are left untouched.").
- `/resume` pickers (checked 2026-12-20): Claude Code 2.1.353's is a spaced list as above (each session over its `13 seconds ago · HEAD · 463.3KB` row); the folder name heading it, a row with no description, is not an option, and its `⌕ type to search` row is left out of the detail. In a dialog (under a `▔` rule) one item is a list too (one other session in the folder). With none ("No sessions in this project yet" under the `⌕` row, an `esc to close` hint, no `❯` row) the prompt is the dialog's rows (hint rows left out) with one option, `{"key": "Esc", "label": "Close", "keys": ["Escape"]}`.
- Claude's numbered labels have their column padding (runs of 2+ spaces, as in `/model`'s `Opus 5.5 ✔             For complex work…`) turned into ` · `. A `⚠` row under the options (`/rewind`'s confirmation: `⚠ Restored files go back whole, …`, with any rows it wraps onto) goes to the end of the detail. When the rows under a model menu offer `s to use this session only` (Claude Code 2.1.353), an option `{"key": "s", "label": "Use <highlighted model> for this session only", "keys": ["s"]}` follows the models: the digits save the default for new sessions, `s` switches this session only (move the highlight with the arrow keys first). agy 1.6.1's list starts under its `Type to search conversations...` row; the rows above that are its header (question and detail), never options.
- Claude's `/model` (2.1.354; a list with a `◉ xHigh effort ←/→ to adjust` row under it) has two more fields: `effort`, the highlighted model's level (send `Left` / `Right` to move it), and `apply`, the options that end the menu: `{"key": "s", "label": "This session only", "keys": ["s"]}` (when its hint row offers it) and `{"key": "⏎", "label": "Save as default", "keys": ["Enter"]}`. Its `options` then only move the highlight: `keys` are the arrows from the highlighted model (none for that one), since a model's digit would pick it and close the menu before its effort is set.
- Effort controls of agy (checked 2026-12-20): a model menu with an effort row under its list, agy 1.6.1's `Effort ◂ ●━━◉──○──○ ▸` slider over its `low medium high xhigh` row (`◉` marks the level), gets `Effort: <level>` as the first detail line and two more options after the list (and after `s`): `{"key": "←", "label": "Less effort", "keys": ["Left"]}` and `{"key": "→", "label": "More effort", "keys": ["Right"]}`. They move the level and leave the menu open (no Enter). Codex asks for the effort as a second menu instead.
- Codex's rewind (Esc Esc on an empty composer, codex-cli 0.179) is a mode, not a list: when one of the last 3 non-blank rows starts `Browsing transcript · `, the prompt is `{"question": "Rewind to a message", …}`, its detail starting `Highlighted: <message>` when the message Codex highlights (in reverse video, SGR 7, read from the colour codes) is on screen, with options `⏎` (`keys: ["Enter"]`, selected: rewind to the highlighted message, which goes back into Codex's composer), `h` and `l` (earlier and later message; never `Left`, which on an empty composer opens Codex's agents list) and `Esc` (`["Escape"]`).
- Codex's `/model` steps (codex-cli 0.179): under their `enter select · esc back` hint they get `{"key": "Esc", "label": "Back", "keys": ["Escape"]}` last, and a `↓` (or `↑`) row right under the options (the list goes on off screen) adds `↓ more in the screen view` to the detail.
- Codex's pop-ups over its composer (codex-cli 0.179's start-up "Your 2026 Codex Recap"): a hint row with `enter select` and `esc dismiss`; the items are the rows above it (`› Watch now` highlighted, the others indented 2) up to a blank row, the question the row above them; the hint row sits right on the composer. Options: each item (`keys` arrows, then Enter), then `{"key": "Esc", "label": "Dismiss", "keys": ["Escape"]}`.
- Codex's `/resume` picker (codex-cli 0.179, full screen): its first row is `Resume a previous session` and one of its last 3 rows has `enter resume`. Each session row (`  › 1s ago      Reply with charlie`, the highlighted one; the others indented 4) above the bottom rule is an option (a row with a single column, a heading or a wrapped title, is not): its last column (split at runs of 2+ spaces) the label, the others its `description`, `keys` arrows from the highlighted row then Enter. Then `{"key": "Esc", "label": "Close", "keys": ["Escape"]}`. The detail: `No sessions yet` or a typed search, then the position from the rule (`1 / 2 · 100%`). The filter, sort and search-box rows are left out.
- `question`: the first non-empty line above the options, unless it is a `─` or `╌` rule. A long AskUserQuestion question spans several rows that each start with a `│` bar: they are joined, bars removed.
- `detail`: up to 8 lines between the dialog's top `─` (or `▔`) rule and the question, skipping `╌` rules and lines starting with `Tip:`. In a `▔` dialog whose row above the options isn't a question (`/rewind`'s confirmation), the question is the first row under the rule and the detail the rows after it.
- `preview` (only when present): Claude's AskUserQuestion with previews draws the highlighted option's preview as a box beside the options (`❯ 1. label    ┌───┐`, `│ text │` rows, `└───┘`, then `Notes: press n to add notes`). The box column is cut off before the options are read, so labels stay clean; its text comes back here ("No preview available" counts as none). A tall box is cut by a `├─── ✂ ─── 2 lines hidden ───┤` row, kept in the preview as `✂ 2 lines hidden` (also when a narrow pane wraps that row). It follows the highlight as ↑/↓ move it. Checked against Claude Code 2.1.323. For an open Claude pane, the helper then looks up the newest AskUserQuestion call in its transcript (last 8 MB, cached per file size and read at most every 2 s; a call of an unexpected shape, or any error while matching it, leaves the screen's prompt as it is); if its option labels match (in order) and its question starts like the screen's, `question` becomes the call's full text and `preview` the highlighted option's whole preview as markdown, with `previewMarkdown: true` (the screen clips the box at the pane's right edge). Options the screen drew without a description (the preview layout draws none) get the call's `options[].description`.

Answering: with `pick`. Without it (an older helper), the app sends the option's `keys` as one `keys` op when it has them, else its digit. On Claude Code 2.1.314 the digit answers a numbered menu at once, with no Enter (AskUserQuestion with previews aside, see above).

### pi selectors

When no numbered menu is found, the screen is checked for a pi selector (`/model`, `/thinking`, `/settings`, extension dialogs; checked against pi 1.0.4):
- The highlighted item starts with `→ ` at column 0; the other items are indented two spaces; `✓` marks the current value.
- The items are the contiguous non-blank lines around the cursor line, stopping at a blank line or a page indicator like `(1/32)`. Long lists scroll, so only the visible items are offered.
- A key-hint footer (a line with `Enter` and `·`, such as `Enter to select · … · Escape/Ctrl+C to cancel`) must follow within 7 lines, with no rule before it and at most one after it, and pi's editor must not show; an arrow in ordinary output is not a menu.
- `question` / `detail`: the lines between the rule above and the list, minus pi's `>` filter line.
- Options have `"key": ""`, a label with runs of spaces turned into ` — ` (`medium — Moderate reasoning (~8k tokens) · default`), and `keys`: the arrow presses from the highlighted item, then `Enter` (for example `["Down", "Enter"]`). The app sends `keys` as one `keys` op.

## Message object (Claude transcript, normalized)

```json
{
  "uuid": "…",
  "t": "2026-10-30T19:01:02Z",
  "role": "user",
  "kind": "text",
  "text": "…",
  "sidechain": false,
  "tool": null
}
```

| field | meaning |
|---|---|
| `uuid` | Message id; see "Message ids". The app upserts by it. |
| `entry` | The transcript entry (line) the message came from: the Claude `uuid` or pi entry id. Used to keep only the current branch; the app ignores it. |
| `t` | The transcript line's `timestamp`, as written by Claude. |
| `role` | `user`, `assistant`, `tool`, or `system` for a notice. |
| `kind` | `text`, `thinking`, `tool` or `notice`. |
| `text` | Markdown for assistant text, plain for user text, the reasoning for thinking, the notice's words for a notice. Empty for tool messages. |
| `sidechain` | The line's `isSidechain` (subagent traffic). The app dims these. |
| `tool` | `null`, or a tool object for `kind: "tool"`. |

Tool object:

```json
{"name": "Bash", "summary": "ls -la", "input": "{\n  \"command\": \"ls -la\"\n}",
 "output": null, "error": false, "truncated": false}
```

- `summary`: one line, at most 200 characters.
  - `Bash`: the command (first 100 characters). `Read`/`Write`/`Edit`: `file_path`. `Grep`/`Glob`: `pattern`.
  - `Agent`: `description`, else the first 80 characters of `prompt`. `WebSearch`: `query`. `WebFetch`: `url`.
  - Any other tool: the first non-empty string value in its input.
- `input`: the input as pretty-printed JSON, cut at 4096 characters (with `…` appended).
- `output`: the `tool_result` text, cut at 8192 characters. `null` while the tool is still running.
- `error`: the result's `is_error`.
- `truncated`: the input or the output was cut.

A notice marks an event in the conversation, not a message: `{"uuid", "entry", "t", "role": "system", "kind": "notice", "text", "sidechain", "tool": null}`. The app shows it as a dim centred line, and `search` never matches it.
- `"Conversation compacted"`: a Claude user line with `isCompactSummary` (`/compact`'s summary, which Claude shows only in its transcript view); a Codex compaction (a `ContextCompaction` item, or `context_compacted` in a legacy rollout).
- `"Interrupted"`: Claude's `[Request interrupted by user]` and `[Request interrupted by user for tool use]`, which Claude writes as your own message; a Codex `turn_aborted`.

### Message ids

- Text block: the line's `uuid`. If it isn't the line's first content block: `<uuid>:<block index>`.
  Rare in practice: about one transcript line in 1,900 carries several blocks.
- Thinking block: that id plus `:thinking`.
- Tool: the `tool_use` block's `id`.
- Codex: its items' ids (a card: its call id). A legacy-history rollout's messages have none: the first 24 hex digits of the SHA-1 of the record's line, which never changes; a pasted image is `<message id>:<k>` (k from 0).
- agy (its steps have no ids): `s<step index>.<created_at, digits only>`, since after `/rewind` agy reuses step indexes. A reply's tool call adds `:call<n>`; a pasted image is `<step id>:<k>` (k from 1), the id the `image` op takes.

### Normalization rules

- Only lines whose `type` is `user` or `assistant` produce messages. Everything else (`attachment`, `api-request`, …) is skipped.
  The title lines (`custom-title`, `agent-name`, `ai-title`) feed `claude.name` and produce no message.
- An assistant `content[]` becomes one message per block:
  - `text` → role assistant, kind text.
  - `thinking` → role assistant, kind thinking. Skipped when the thinking text is empty (stored only as a signature).
  - `tool_use` → role tool, kind tool, `output` null.
- User content that is a string, or a `text` block, → role user, kind text. Skipped:
  - lines with `isMeta: true`;
  - text that starts (after whitespace) with `<system-reminder>` or `<local-command-`;
  - a command record (nothing but tagged fields, `<command-name>` and the like) of `/clear`, `/new`, `/resume`, `/exit` or `/quit`. Any other command's shows as typed (`/review src/a.py`); a prompt that quotes such tags is shown whole.
- A user line with `isCompactSummary`, and a user text that is exactly one of Claude's interrupt markers, become notices (see above).
- A user `tool_result` block updates the matching tool message (by `tool_use_id`): sets `output` and `error`.
  The helper re-sends that tool message in a `messages` event, and the app replaces it by `uuid`.
  It remembers only the newest 300 tool calls per transcript (to bound its memory); a result for an older call is dropped, and that card keeps `output: null`.
  Result content can be a string or a list of blocks; text blocks are joined with newlines.
- Only the current branch is sent. A Claude reply (entries sharing a `message.id`) with one entry on it is on it whole: with parallel tool calls, those after the one whose result came last aren't ancestors of what follows.
