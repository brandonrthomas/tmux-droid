# tmux-droid — design

An Android app that shows remote tmux panes as chat threads. It is not a terminal.
Claude Code and pi panes show their conversation as message bubbles (read from the agent's
session files); every other pane shows its screen text. You type into a composer, and the text
is pasted into the pane, so the phone keyboard's swipe typing and autocorrect work.

## Decisions

- Claude and pi panes default to the chat view, with a toggle to the raw screen.
- Alerts are Android notifications from the app itself, over the app's own SSH connection. No push service.
- Every pane is listed and fully interactive. Nothing is filtered.
- The phone uses a normal SSH key (no forced command).
- Agent state comes from the screen (works for sessions started before any configuration).
  Claude Code hooks can feed a state file, but they are optional.
- Servers and their host-key pins are entered on the phone and stored encrypted there. Nothing about
  the user's servers is built into the app.
- MuxPod (moezakura/mux-pod, Apache-2.0) is a source of ideas and portable code, not the base.

## Architecture

```
Android app ──SSH──▶ tdroid-agent serve   (python3 stdlib, one per server)
  Kotlin/Compose   JSON lines         │ tmux list-panes / capture-pane
  sshj             stdin/stdout       │ tmux load-buffer / paste-buffer / send-keys
                                      │ ~/.claude: Clatter registry → transcript *.jsonl
                                      │ pi: ~/.pi/agent/sessions/… *.jsonl
```

- The agent is not a daemon and opens no port. The app runs it over SSH, and it exits when stdin closes.
- **The agent never attaches a tmux client and never resizes windows.** Two layout changes only: `split-pane` when the user asks for one, and zoom-while-viewed (since 2026-11-10): the open pane is zoomed to fill its window (`resize-pane -Z`) so full-screen programs draw more rows, and the window goes back to how it was when the app leaves the pane, goes to the background, or disconnects. The saved state lives on the window (`@tdroid-zoom`), so a helper that takes over after a reconnect restores the original, and a new helper undoes zooms left by one that was killed. A window the user changed meanwhile (unzoomed, other pane) is left alone.
- The agent is installed per server as `~/.local/bin/tdroid-agent` (a copy, or a symlink to
  `agent/tdroid_agent.py`). `agent/dev/deploy.sh HOST…` copies it and installs the copy only if it says hello.
  The app runs it by absolute path, `"$HOME/.local/bin/tdroid-agent" serve`, since a non-interactive
  SSH session may not have `~/.local/bin` on PATH.

Details live in `docs/`, one source of truth each:
- Wire protocol: [docs/protocol.md](docs/protocol.md).
- Session lookup (Claude and pi), state detection, transcript reading, activity: [docs/architecture.md](docs/architecture.md).
- The app's screens and behaviour: [docs/app-guide.md](docs/app-guide.md).
- Keys and storage: [docs/security.md](docs/security.md).

## Development rules

- Agent tests and dev runs use a private tmux server (`tmux -f /dev/null -L …`, selected by `TDROID_TMUX_SOCKET`). `-f /dev/null` matters: a user config with tmux-resurrect/continuum restores the saved layout into any new server.
  **Never send keys to the default tmux server during development**: it holds the user's live sessions.
- Don't print real pane contents or real transcript text into agent or tool output during development.
  Check structure and counts only. Fixtures are synthetic or come from test sessions.
- Verify UI on a device in test mode: `agent/dev/e2e.sh up` / `down` / `status` / `tap "<text>"`
  (see [docs/development.md](docs/development.md)). **Always run `down` when finished.**
  Don't tap screenshot coordinates: the inbox re-sorts live.
- Find agent processes by exact argv, never with a bare `pgrep -f`: that also matches any shell whose
  command line mentions the agent (it once killed the developer's own shell mid-command).
- Machine-specific notes (real servers, devices, house rules for agents) go in `CLAUDE.local.md`,
  which is gitignored.

## Milestones

- **M0:** SDK, repo, skeleton app builds. ✅ 2026-10-30
- **M1:** agent with list/snapshot/send/keys, `panes`/`screen`/`activity` events, and the transcript parser, all tested. ✅ 2026-10-30
- **M2:** app connects, shows the inbox and a shell thread view, sends text and keys. ✅ 2026-10-30
- **M3:** Claude transcript view and permission-menu buttons. ✅ 2026-10-30
- **M4:** app notifications with a background connection. ✅ 2026-10-30 (deep Doze not verified)
- **M5:** search, multi-server, snippets, pane actions. ✅ 2026-10-30
- **M6:** activity-based sort (live streams, full-screen programs), pi chat view, status line, pi menus. ✅ 2026-10-31
- **M7:** servers added on the phone and stored encrypted; no personal data in the repo. 2026-11-01
