# Development and testing

## Repo layout

```
agent/tdroid_agent.py     the server helper (one file, stdlib only)
agent/tests/test_agent.py unittest suite
agent/dev/deploy.sh       copy the helper to other servers and smoke-test it
agent/dev/e2e.sh          point the helper at a throwaway tmux server for on-device testing
agent/dev/fake_claude.py  a stand-in for Claude Code used by e2e.sh
agent/dev/fake_pi.py      a stand-in for the pi coding agent used by e2e.sh
app/                      Android Gradle project (Kotlin, Compose)
DESIGN.md                 decisions, milestones, project rules
docs/                     this documentation
```

## Ground rules

- **Never send keys to your default tmux server while developing.** It holds your live sessions.
  Tests and dev runs use a private server via `TDROID_TMUX_SOCKET` (passed to tmux as `-L`).
- Don't print real pane contents or real transcript text into logs or tool output. Check structure and counts. Fixtures are synthetic.
- Verify UI against the e2e test server, not a real one: the inbox shows transcript-derived names.
- Find helper processes by exact argv, never with a bare `pgrep -f`, which also matches any shell whose command line mentions the helper.
- DESIGN.md → "Development rules" has the project's full list, including which windows and directories agents must never read.

## Helper unit tests

```sh
cd agent
python3 -m unittest tests.test_agent
```

- Needs tmux and python3 on the machine. No other dependencies.
- The test module sets `TDROID_TMUX_SOCKET=tdroid-test-<pid>` before importing the helper, so nothing can reach the default tmux server. Each test class creates and kills its own private server.
- Discovery, hook-state and transcript tests point `CLAUDE_DIR` / `STATE_DIR` at temp directories with synthetic files.
- Areas covered:
  - protocol round-trips against a real `serve` subprocess: hello, ping, list, open/screen, send (single and multi-line), keys, snapshot, new/rename/kill, malformed lines, unknown ops, exit on stdin close;
  - the activity sweep and rules: alternate-screen enter/redraw/leave, constant streams going live and quiet, Claude panes dated by transcript, saved activity across restarts;
  - transcript normalization: blocks, thinking, tool use and results, system-injected text, `isMeta`, sidechains, titles, tail and forward reads, chunk boundaries, pagination, truncation;
  - Claude discovery through the registry, including pi entries and a pane whose own process is `claude`;
  - screen state from real Claude Code 2.1 screen layouts, including numbered lists that aren't menus;
  - hook state files, including stale ones;
  - search, the idle watchdog, the `mode` op.

## App tests

```sh
cd app
./gradlew testDebugUnitTest
```

- Plain JVM unit tests in `app/src/test/` (JUnit 4). No device, emulator or instrumentation.
- They cover the app's pure logic. Most of it lives in `Logic.kt` so the tests can reach it without Android classes:
  - `Ansi`: `strip()`, and `toAnnotated()` text and spans for 16, 256 and true colour, bold/dim/italic/underline/reverse, resets, and malformed or unterminated escapes;
  - message upsert (append, replace by `uuid` in place, mixed batches) and scrollback (`lines()`, `historyReset` / `historyAppend`, the `SCROLLBACK_MAX` cap);
  - the thread screen's key handling: sticky Ctrl/Alt composition (`C-`, `M-`, the `^C` chip, `Space`) and menu-option keys;
  - server form validation;
  - JSON decoding of `ServerConfig`, `Pane`, `ClaudeInfo`, `Screen`, `Msg` and `Hello` with the app's `json` (defaults, unknown keys, `displayName` fallback).
- Compose's `Color` and `AnnotatedString` load on the plain JVM, so `Ansi` is tested directly.
- Not covered: Composables, `Hub` itself (needs an `Application`), SSH and the Keystore.

## After changing the helper

- Where `~/.local/bin/tdroid-agent` is a symlink to the repo, the next connection uses the new code. Running helpers keep the old code until the app reconnects.
- Where it is a copy, re-deploy: `agent/dev/deploy.sh example-host`. See [helper.md → Deploy](helper.md#deploy-to-other-servers).

## On-device testing: `agent/dev/e2e.sh`

Lets the app on a phone run against a throwaway tmux server, so it can be tested and screenshotted without real sessions.
Run it on the server the phone connects to.

```sh
agent/dev/e2e.sh up        # start the test setup
agent/dev/e2e.sh status    # what's running
agent/dev/e2e.sh tap "✦ e2e chat"   # tap a UI element by its text
agent/dev/e2e.sh down      # undo everything
```

### `up`

1. Kills any previous test server and recreates the test directory (`$TDROID_E2E_DIR`, default `/tmp/tdroid-e2e-$USER`; it refuses an existing folder it didn't make).
2. Writes a fake `~/.claude` there: a seeded transcript titled "e2e chat" (a user question, thinking, a Bash tool call with its result, a markdown reply, and a hidden `<system-reminder>`).
3. Starts tmux server `tdroid-e2e` with session `demo` and five windows:
   - `shell`: `bash --norc` in the repo;
   - `colors`: prints coloured text every 4 s (the constant-stream case: it turns `live` after a minute);
   - `htop`: a full-screen program, whose redraws must not move it up;
   - `claude`: `fake_claude.py`, started so tmux reports its command as `claude`;
   - `pi`: `fake_pi.py`, a full-screen stand-in for pi named `pi`, writing a pi-format session file (seeded with a question, thinking, a bash call and a reply; each message you send gets a reply, and "run …" adds a bash call) under `$DIR/pi`.
4. Writes a Clatter-style registry entry that maps the fake Claude's pid to the seeded session.
5. Writes a shim that runs the repo's helper with `TDROID_TMUX_SOCKET=tdroid-e2e`, `TDROID_CLAUDE_DIR` and `TDROID_STATE_DIR` pointed at the test directory.
6. Points `~/.local/bin/tdroid-agent` at the shim and stops running real helpers, so the app reconnects and sees only the test panes.

### `down`

- Puts back what `~/.local/bin/tdroid-agent` was before `up`, a symlink or a copy (`up` keeps it as `tdroid-agent.e2e-saved`).
- Stops helpers started through the shim, kills the test server and removes its socket.
- **Always run `down` when finished.** Until then, every phone connecting to this server sees only the test panes.

### `status`

Prints where the link points, each running helper (shim or real), and the test server's panes.

### `tap "<text>"`

- Dumps the UI with `uiautomator`, finds the node whose text is exactly `<text>`, and taps its centre.
- Inbox rows for Claude panes read `✦ <name>` (here `✦ e2e chat`). The back button is `‹`.
- Set `TDROID_ADB` to the device's adb serial; the script's built-in default is one specific device.
- Prefer it to tapping screenshot coordinates: the inbox re-sorts live, and an adb tap lands seconds after the screenshot.

### Notes

- `up` and `down` stop running helpers (real ones on `up`, shim ones on `down`). Any phone connected to this server reconnects.
- Helpers are told apart by `TDROID_TMUX_SOCKET` in their environment. Unit-test helpers use their own sockets and are left alone.

## The fake Claude (`agent/dev/fake_claude.py`)

Draws the bottom of a Claude Code 2.1 screen and writes a transcript in Claude's JSONL format, so the helper treats it like a real session.
Its screens copy real Claude Code 2.1.314 layouts.

- Sets its process name to `claude` and asks the terminal for bracketed paste.
- A submitted message goes into the transcript. After about 2 s of "working" (spinner line `✻ Pondering… (Ns · …)`), it replies with a markdown sample.
- A message containing `slow` works for 12 s, long enough for the helper's 5 s state check to see `working`.
- A message containing `run <cmd>` gets a Bash tool call and a permission menu with 4 options.
  - `1`, `2` or `3` approves: a tool result and "Ran `<cmd>`." are written.
  - `4` or Esc declines.
- In its input box: Backspace deletes, Ctrl-C clears, Enter submits.

Usage outside `e2e.sh`: `fake_claude.py <transcript.jsonl>`, run inside a tmux pane.

## Building the app

See [building.md](building.md).
