# Helper reference (`tdroid-agent`)

The server-side helper, `agent/tdroid_agent.py`. One file, Python standard library only.
The protocol it speaks is in [protocol.md](protocol.md); how it works inside is in [architecture.md](architecture.md).

## Requirements

- Linux. The helper reads the process tree from `/proc`.
- tmux. Tested with 3.4.
- python3. Tested with 3.12. No third-party packages.
- An SSH server the phone can reach, with public-key login for the user who owns the tmux sessions.
- Optional: Claude Code (for the chat view) and the Clatter session registry (for exact pane → session matching).

## Install

The app runs the helper by absolute path: `exec "$HOME/.local/bin/tdroid-agent" serve`.
A non-interactive SSH session may not have `~/.local/bin` on `PATH`, so the location matters and the name has no `.py`.

On the server:

```sh
mkdir -p ~/.local/bin
install -m 755 agent/tdroid_agent.py ~/.local/bin/tdroid-agent
```

On a machine where you edit the repo, a symlink keeps it current:

```sh
ln -sfn "$PWD/agent/tdroid_agent.py" ~/.local/bin/tdroid-agent
```

### Deploy to other servers

`agent/dev/deploy.sh` copies the helper to one or more SSH hosts and smoke-tests it:

```sh
agent/dev/deploy.sh example-host other-host
```

- Each argument is an `ssh` destination (a `~/.ssh/config` alias works). It uses `BatchMode=yes`, so key login must already work.
- It writes `~/.local/bin/tdroid-agent.new`, makes it executable and renames it over `~/.local/bin/tdroid-agent`.
- Then it runs the helper the way the app does, with `TDROID_IDLE_TIMEOUT=5`, and prints the first line, which should be the `hello` event:

  ```
  example-host: {"ev":"hello","agent":"tdroid-agent","version":"0.2.0","proto":1,"host":"example-host","tmux":"3.4","ops":["ping","list",…]}
  ```
- Copies don't update themselves. Re-run it after every change to `agent/tdroid_agent.py`.

## Commands

| command | what it does |
|---|---|
| `tdroid-agent serve` | The protocol loop on stdin/stdout. This is what the app runs. |
| `tdroid-agent list` | Print the pane list as JSON (the same Pane objects `list` returns). |
| `tdroid-agent snapshot <pane> [--scrollback N]` | Print one pane's screen as JSON (`text`, `width`, `height`, `cursor`, `prompt`). |
| `tdroid-agent messages <transcript.jsonl> [count]` | Print a transcript's normalized messages as JSON. All of them, or the last `count`. |

- `list` and `snapshot` print pane titles, transcript names and screen text. Keep that in mind before running them on a server with sensitive panes.
- `serve` writes only protocol to stdout. Diagnostics go to stderr, prefixed `[tdroid-agent]`. When the helper exits, the app shows the last stderr line as the connection error.
- An exception in a poll-loop step doesn't stop `serve`: the traceback goes to stderr (each line prefixed) and the app gets an `error` event, at most once per step every 30 s ([protocol.md → Events](protocol.md#events)).

## Environment variables

| variable | default | effect |
|---|---|---|
| `TDROID_TMUX_SOCKET` | unset | Passed to every tmux call as `-L <name>`, selecting a named tmux server. Unset means the user's default server. Tests and the e2e setup use this to keep away from real sessions. |
| `TDROID_CLAUDE_DIR` | `~/.claude` | Where to find `clatter/registry/` and `projects/`. |
| `TDROID_STATE_DIR` | `~/.cache/tdroid/state` | Where to look for hook state files (`<sessionId>.json`). |
| `TDROID_IDLE_TIMEOUT` | `300` | Seconds without a request before `serve` exits. `0` or less disables the watchdog. The app pings every 30 s in the foreground and every 90 s in the background. |

All four are read once at start.

## What it touches

Reads:
- tmux, via `list-panes`, `capture-pane`, `display-message` and `-V`.
- `/proc/<pid>/comm` and `/proc/<pid>/status` for every process (to find `claude` under a pane).
- `$TDROID_CLAUDE_DIR/clatter/registry/*.json`
- `$TDROID_CLAUDE_DIR/projects/*/*.jsonl` (Claude transcripts)
- `$TDROID_STATE_DIR/*.json`
- Directory listings (`list-dirs`) of whatever path the app asks for, as the SSH user, for the folder picker.
- Files that links in a pane point at (`file`), only when you tap one, as the SSH user: read-only, regular files up to 50 MB. To resolve a relative link, the pane's agent process's cwd (`/proc/<pid>/cwd`; a sandboxed agent's files are read through `/proc/<pid>/root`).
- For an agent not in the Clatter registry (sandboxed Claude, Codex): the process's cwd, start time and only `HOME`, `CLAUDE_CONFIG_DIR` or `CODEX_HOME` from its environment; then `<config dir>/projects/…/*.jsonl` or `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl`.
- For a Codex 0.177 pane, whose threads run in Codex's shared app-server daemon: the argument list of each `codex` process (only to tell an app-server from the rest), the open files of the user's Codex app-server processes (their rollouts' first lines and thread-writer locks' mtimes), `$CODEX_HOME/session_index.jsonl` (thread names), and the pane's footer row (the thread title).
- For pi panes: the pi process's cwd and its `PI_CODING_AGENT_DIR` variable (only that one is read from `/proc/<pid>/environ`), `/proc/<pid>/stat` for its start time, and pi session files under `<agent dir>/sessions/`.

Writes:
- Input to panes, only when the app asks: `load-buffer`/`paste-buffer` (tmux buffer `tdroid-paste`, deleted after each paste) and `send-keys`.
- Window changes, only when the app asks: `new-window`, `split-pane` (`split-window`, which resizes the pane it splits), `rename-window`, `kill-pane`.
- One file: `activity.json` next to `$TDROID_STATE_DIR` (default `~/.cache/tdroid/activity.json`), each pane's last activity time, screen hash and alternate-screen flag, so a restarted helper keeps the inbox order. See [architecture.md → Activity](architecture.md#activity-inbox-sort).

Never:
- attaches a tmux client;
- runs `resize-pane` or `resize-window`;
- opens a network port.

## Hook state files

Optional. If Claude Code hooks write `$TDROID_STATE_DIR/<sessionId>.json` as

```json
{"event": "Stop", "t": 1761879000}
```

the helper uses it instead of reading the screen, as long as `t` is under 60 s old.
Events: `UserPromptSubmit` and `PreToolUse` → working, `Stop` → idle, `Notification` → waiting.
See [architecture.md → State detection](architecture.md#state-detection).

### The hook script

`agent/hooks/tdroid-state-hook.sh` writes these files. It is a POSIX `sh` script that needs only `python3` (no `jq`):

- It reads the hook's JSON from stdin and takes `session_id` and `hook_event_name`.
- It writes `{"event": "<hook_event_name>", "t": <unix seconds>}` to `$TDROID_STATE_DIR/<session_id>.json` (default `~/.cache/tdroid/state/`), creating the directory. The write is atomic: a temp file in the same directory, then a rename.
- It prints nothing and always exits 0, even on bad input or an unwritable directory, so it can never block Claude. A `session_id` that isn't a plain id (letters, digits, `-`, `_`) is ignored.
- The hook runs in Claude's environment, not the helper's. If you set `TDROID_STATE_DIR` for the helper, set the same value for Claude.

Install it on each server where Claude Code runs:

```sh
install -m 755 agent/hooks/tdroid-state-hook.sh ~/.local/bin/tdroid-state-hook
```

Then register it in `~/.claude/settings.json` (merge this into any `hooks` you already have; nothing installs it for you):

```json
{
  "hooks": {
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "$HOME/.local/bin/tdroid-state-hook"}]}],
    "PreToolUse":       [{"matcher": "*", "hooks": [{"type": "command", "command": "$HOME/.local/bin/tdroid-state-hook"}]}],
    "Stop":             [{"hooks": [{"type": "command", "command": "$HOME/.local/bin/tdroid-state-hook"}]}],
    "Notification":     [{"hooks": [{"type": "command", "command": "$HOME/.local/bin/tdroid-state-hook"}]}]
  }
}
```

To check it, send a prompt and look for a fresh `<sessionId>.json` in the state directory. If none appears, restart the Claude session so it reloads its settings.

Caveats:
- Claude Code also sends `Notification` when a session has been waiting for input for a while, not only for permission prompts, so an idle session can show `waiting` for up to 60 s.
- After you answer a permission prompt, the file says `Notification` until the next `PreToolUse` or `Stop`; for a long-running tool, the state stays `waiting` until the 60 s trust runs out and the screen takes over.

## Limits

- One open pane per connection. The app opens one connection per server, so it shows one thread at a time.
- `search` only covers panes the helper currently lists as Claude panes with a session id. Transcripts of sessions that have ended are not searched.
- `history` with `before` reads backwards from the end of the transcript until it has the page. Paging far back still re-reads everything after that page, and a `before` that isn't found reads the whole file.
- Each transcript's normalizer remembers only the newest 300 tool calls; a tool result for an older call isn't attached to its card.
- tmux calls time out after 10 s.
