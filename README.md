# tmux-droid

An Android app that shows the panes of remote tmux servers as chat threads. It is not a terminal emulator.

- Claude Code panes show their conversation as message bubbles, read from Claude's transcript files.
- Every other pane shows its screen text, with colours.
- You type into a composer, and the text is pasted into the pane.

App 0.4.0-beta.2, helper 0.4.0, protocol v1. The phone needs Android 12 or newer.

> **Beta.** tmux-droid started as a personal project and is used daily by its author, but it has rough edges: agent harnesses change their screens and session files often, and some matching between panes and sessions is still heuristic. Issues and reports are welcome.

## Features

- **Inbox** of every pane on every connected server, most recent activity first. Claude panes get a state dot: waiting, working or idle.
- **Filters** (All, Your turn, Agents, Shells) and a search box over names, directories, commands and sessions.
- **Chat view** for Claude, pi, Codex and agy (Antigravity CLI) panes (also inside sbx sandboxes): markdown replies, collapsible tool cards with input and output, collapsed thinking, older history on demand.
- **Screen view** for any pane, with ANSI colours and optional wrapping. Claude panes can switch to it.
- **Menu buttons** for numbered prompts such as Claude's permission dialog. One tap sends the option's digit.
- **Key chips**, by default: Esc, ⇧Tab, ↑, ↓, ^C, Tab, 📎 attach, ★ snippets, sticky Ctrl, ⏎, ⌫, PgUp, PgDn, Insert, sticky Alt and Shift, Fn (F1–F12), Del, Home, End, 1, 2, 3, y, n. The row can be rearranged. Send with an empty box sends Enter.
- **Snippets**: saved texts you can drop into the composer.
- **Conversation search** across the session files of live agent panes on all servers (the current branch of each conversation, as the chat shows it).
- **Pane actions**: new window, rename window, kill pane.
- **Notifications** when an agent pane needs you or finishes, from a background connection.
- **Offline queue**: text sent while disconnected goes out if the server reconnects within a minute; after that it is dropped, with a note. Keys aren't queued.

## How it works

```
Android app ──SSH──▶ tdroid-agent serve   (one per server)
                     JSON lines on stdin/stdout
                       │ tmux list-panes / capture-pane / paste-buffer / send-keys
                       │ Claude transcripts in ~/.claude/projects
```

- **Helper** (`agent/tdroid_agent.py`): one Python file, stdlib only, installed on each server as `~/.local/bin/tdroid-agent`.
  The app starts it over SSH. It lists panes, streams the open pane's screen and transcript, and types into panes. It exits when the connection closes.
- **App** (`app/`): Kotlin and Jetpack Compose. One SSH connection per server (sshj), with reconnect, keepalives and an offline queue.
- The helper opens no port, never attaches a tmux client and never resizes a window. It does zoom the pane you have open when that pane shares its window (`resize-pane -Z`), and puts the window back when you leave. What it writes on the server: [docs/security.md](docs/security.md#what-the-helper-writes-on-the-server).

Details: [docs/architecture.md](docs/architecture.md).

## Quick start

### 1. Install the helper on each server

Needs Linux, tmux and python3. On the server, from a checkout of this repo:

```sh
mkdir -p ~/.local/bin
install -m 755 agent/tdroid_agent.py ~/.local/bin/tdroid-agent
```

Or push it from your machine over SSH. The copy is installed only if it starts and says hello:

```sh
agent/dev/deploy.sh example-host
```

Check that it prints a `hello` line:

```sh
echo | TDROID_IDLE_TIMEOUT=5 ~/.local/bin/tdroid-agent serve | head -1
```

Do this again whenever you update the app: this version needs helper 0.4.0 or later, and warns when a server's is older.

### 2. Install the app

Needs Android 12 or newer. Either install the signed release APK from the [Releases page](https://github.com/brandonrthomas/tmux-droid/releases), or build it yourself.

Building needs a full JDK 21 and the Android SDK with platform 37. See [docs/building.md](docs/building.md).

```sh
cd app
./gradlew assembleDebug
adb install -r build/outputs/apk/debug/tmux-droid-debug.apk
```

- **Stay with one of the two.** A debug build can't update a release install, or the other way round: they are signed with different keys, and Android refuses.
- **Uninstalling deletes the phone's key** and the server list. You would have to authorize a new key on every server.

### 3. Set up a server in the app

- Open **Servers** (the inbox shows an **Add a server** button while there are none) and use **+ Add server**: a **Name**, the **Host or IP** (for example `example-host` or `100.x.y.z`), **User** and **Port** (default 22). **Add** saves it and connects.
- The server list is stored on the phone, encrypted with a key in the Android Keystore. No servers are built into the app.
- More: [docs/app-guide.md → Configuring servers](docs/app-guide.md#configuring-servers).

### 4. Authorize the phone's key

- On the **Servers** screen, tap **Copy** under "This phone's public key".
- Append it to `~/.ssh/authorized_keys` for that user on each server.
- The first connection pins the server's host key. Compare the fingerprint on the server's card with `ssh-keygen -lf` on the server. See [docs/security.md](docs/security.md).

### 5. Optional: notifications

On **Servers**, turn on **Background notifications** and allow unrestricted battery use.

## Documentation

| doc | contents |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Components, data flow, Claude session lookup, state detection, transcript reading |
| [docs/protocol.md](docs/protocol.md) | The helper's JSON-lines protocol: ops, events, pane and message objects |
| [docs/helper.md](docs/helper.md) | Installing and deploying the helper, its commands and environment variables |
| [docs/app-guide.md](docs/app-guide.md) | Using the app: inbox, threads, snippets, search, servers, notifications |
| [docs/building.md](docs/building.md) | JDK, SDK and Gradle setup, building and installing the APK |
| [docs/development.md](docs/development.md) | Unit tests, the on-device e2e setup, the fake Claude |
| [docs/security.md](docs/security.md) | The phone's key, host-key pinning, what the helper can and can't do, what is stored where |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Common problems and fixes |
| [DESIGN.md](DESIGN.md) | Design decisions, milestones and project rules |

tmux-droid is under the MIT License ([LICENSE](LICENSE)).

Fonts: IBM Plex Sans and Plex Mono, under the SIL Open Font License ([third_party/ibm-plex/LICENSE.txt](third_party/ibm-plex/LICENSE.txt)). A subset of Noto Sans Symbols 2 (⏴⏵⏶⏷ only, for glyphs that Plex and older Android system fonts lack), under the SIL Open Font License ([third_party/noto-sans-symbols2/LICENSE.txt](third_party/noto-sans-symbols2/LICENSE.txt)).

## Repo layout

```
agent/tdroid_agent.py     server helper
agent/tests/              helper unit tests (private tmux server only)
agent/dev/                deploy script, e2e test setup, fake Claude
app/                      Android app (Gradle project)
docs/                     documentation
DESIGN.md                 design notes
```
