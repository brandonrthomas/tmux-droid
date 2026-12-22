#!/usr/bin/env bash
# Point tdroid-agent at a throwaway tmux server, so the app can be tested and screenshotted
# without real sessions: agents and screenshots never see the user's real panes.
#
#   e2e.sh up      private tmux server "tdroid-e2e" (shell, colors, htop, fake claude, fake pi) + fake ~/.claude,
#                  and ~/.local/bin/tdroid-agent swapped for a shim that uses them
#                  (TDROID_E2E_KEEP_LINK=1: the link stays; only a key forced to run the shim reaches the
#                  test server, e.g. the emulator's: command="<dir>/tdroid-agent serve" in authorized_keys)
#   e2e.sh down    put the real agent (link or copy) back, stop shim agents, remove the test server
#   e2e.sh status
#
# While "up", the app on the phone sees ONLY the test panes. Agents already connected keep the
# old target until they reconnect, so both directions stop running agents.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
AGENT="$REPO/agent/tdroid_agent.py"
LINK="$HOME/.local/bin/tdroid-agent"
SAVED="$LINK.e2e-saved"  # what $LINK was before `up`: a symlink or an installed copy
DIR="${TDROID_E2E_DIR:-/tmp/tdroid-e2e-$USER}"
SOCK=tdroid-e2e
T="$DIR/claude/projects/-e2e/e2e-session.jsonl"
tm() { tmux -f /dev/null -L "$SOCK" "$@"; }  # no user config: it may auto-restore a saved layout

agent_pids() {  # running "tdroid-agent serve" processes, matched on exact argv
  # (a plain pgrep -f also matches any shell whose command line mentions the agent)
  local p args
  for p in $(pgrep -f 'tdroid[-_]agent(\.py)? serve' || true); do
    mapfile -d '' -t args < "/proc/$p/cmdline" 2>/dev/null || continue
    [[ ${#args[@]} -eq 3 && "${args[0]##*/}" == python3* && "${args[2]}" == serve \
       && "${args[1]##*/}" =~ ^tdroid(-agent|_agent\.py)$ ]] && echo "$p"
  done
  return 0
}

stop_agents() {  # $1 = "shim" or "real": which running agents to stop
  for p in $(agent_pids); do
    env="$(tr '\0' '\n' < "/proc/$p/environ" 2>/dev/null || true)"
    if grep -q "^TDROID_TMUX_SOCKET=$SOCK\$" <<<"$env"; then
      [ "$1" = shim ] && kill "$p" && echo "stopped shim agent $p"
    elif ! grep -q "^TDROID_TMUX_SOCKET=" <<<"$env"; then  # unit tests use their own sockets
      [ "$1" = real ] && kill "$p" && echo "stopped real agent $p"
    fi
  done
  return 0
}

seed_transcript() {
  python3 -I - "$T" <<'EOF'
import json, sys
L = [{"type": "custom-title", "customTitle": "e2e chat"}]
def u(i, c): L.append({"type": "user", "uuid": f"u{i}", "timestamp": "2026-10-30T19:00:00Z", "message": {"role": "user", "content": c}})
def a(i, b): L.append({"type": "assistant", "uuid": f"a{i}", "timestamp": "2026-10-30T19:00:00Z", "message": {"role": "assistant", "content": b}})
u(1, "Can you list the files in the agent directory?")
a(1, [{"type": "thinking", "thinking": "The user wants a directory listing. I'll run ls."}])
a(2, [{"type": "text", "text": "Sure, running `ls` now."}])
a(3, [{"type": "tool_use", "id": "toolu_seed1", "name": "Bash", "input": {"command": "ls agent/"}}])
u(2, [{"type": "tool_result", "tool_use_id": "toolu_seed1", "content": "tdroid_agent.py\ntests"}])
a(4, [{"type": "text", "text": "The **agent** directory has:\n\n- `tdroid_agent.py`\n- `tests/`"}])
u(3, "<system-reminder>hidden from the app</system-reminder>")
open(sys.argv[1], "w").write("".join(json.dumps(x) + "\n" for x in L))
EOF
}

up() {
  # $DIR gets deleted: refuse a folder that has no shim of ours in it.
  if [ -e "$DIR" ] && ! grep -qs '^# e2e shim' "$DIR/tdroid-agent"; then
    echo "$DIR exists and isn't from e2e.sh: remove it or set another TDROID_E2E_DIR" >&2; exit 1
  fi
  tm kill-server 2>/dev/null || true
  rm -rf "$DIR"
  mkdir -p "$DIR"
  # The shim comes first: it marks the folder as ours, also if a later step fails.
  cat > "$DIR/tdroid-agent" <<EOF
#!/bin/sh
# e2e shim: the real agent, pointed at the private tmux server and the fake ~/.claude
export TDROID_TMUX_SOCKET=$SOCK
export TDROID_CLAUDE_DIR=$DIR/claude
export TDROID_STATE_DIR=$DIR/state
exec $AGENT "\$@"
EOF
  chmod +x "$DIR/tdroid-agent"
  mkdir -p "$DIR/claude/clatter/registry" "$DIR/claude/projects/-e2e" "$DIR/state"
  seed_transcript

  tm new-session -d -s demo -n shell -x 100 -y 30 -c "$REPO" 'bash --norc'
  tm new-window -d -t demo: -n colors 'bash --norc -c "while :; do printf \"\e[32mok\e[0m \e[1;31mERR\e[0m \e[38;5;208morange\e[0m %s\n\" \"\$(date +%T)\"; sleep 4; done"'
  # full-screen program: its redraws must not move it up the inbox (the colors loop above is the
  # constant-stream case, which turns "live" after a minute)
  tm new-window -d -t demo: -n htop 'htop'
  # exec -a: argv[0] "claude", which is where tmux gets pane_current_command from
  tm new-window -d -t demo: -n claude -c "$REPO" "exec -a claude python3 -I $REPO/agent/dev/fake_claude.py $T"
  local cpid=""
  for _ in $(seq 1 20); do cpid=$(pgrep -f "fake_claude.py $T" | head -1 || true); [ -n "$cpid" ] && break; sleep 0.2; done
  [ -n "$cpid" ] || { echo "fake claude did not start" >&2; exit 1; }
  # fake pi: full-screen like pi's default mode; writes a pi-format session file
  tm new-window -d -t demo: -n pi -c "$REPO" "PI_CODING_AGENT_DIR=$DIR/pi exec python3 -I $REPO/agent/dev/fake_pi.py"
  printf '{"sessionId":"e2e-session","pid":%s,"machine":"%s","cwd":"%s","mode":"auto","started":"%s"}\n' \
    "$cpid" "$(hostname)" "$REPO" "$(date -Iseconds)" > "$DIR/claude/clatter/registry/e2e-session.json"

  if [ -n "${TDROID_E2E_KEEP_LINK:-}" ]; then
    echo "e2e up: shim at $DIR/tdroid-agent; $LINK unchanged (real panes for every other device)"
    return
  fi
  if [ "$(readlink "$LINK")" != "$DIR/tdroid-agent" ]; then  # else still swapped by an earlier `up`
    if [ -e "$SAVED" ] || [ -L "$SAVED" ]; then
      echo "$SAVED is left from an earlier up: move it back to $LINK, or delete it" >&2; exit 1
    fi
    if [ -e "$LINK" ] || [ -L "$LINK" ]; then mv -T "$LINK" "$SAVED"; fi
    ln -s "$DIR/tdroid-agent" "$LINK"
  fi
  stop_agents real
  echo "e2e up: $LINK -> shim; the app will reconnect to the test server"
}

down() {
  # Only undo what `up` did: it points the link at the shim unless TDROID_E2E_KEEP_LINK=1. Linking
  # to $AGENT would point the owner's helper at whichever checkout runs this (a worktree's copy).
  if [ "$(readlink "$LINK")" = "$DIR/tdroid-agent" ]; then
    if [ -e "$SAVED" ] || [ -L "$SAVED" ]; then mv -fT "$SAVED" "$LINK"; else rm -f "$LINK"; fi
    echo "e2e down: $LINK restored"
  else
    echo "e2e down: $LINK unchanged ($(readlink "$LINK"))"
  fi
  stop_agents shim
  tm kill-server 2>/dev/null || true
  rm -f "/tmp/tmux-$(id -u)/$SOCK"
}

status() {
  echo "link: $(readlink "$LINK")"
  for p in $(agent_pids); do
    if tr '\0' '\n' < "/proc/$p/environ" 2>/dev/null | grep -q "^TDROID_TMUX_SOCKET=$SOCK\$"; then echo "  agent $p: shim"; else echo "  agent $p: real"; fi
  done
  if tm has-session 2>/dev/null; then tm list-panes -a -F '  #{pane_id} #{window_name} #{pane_current_command}'; else echo "  test server not running"; fi
}

# Tap the UI node whose text is exactly $1 (via uiautomator), e.g. `e2e.sh tap "✦ e2e chat"`, `tap "‹"`.
# Use this instead of screenshot coordinates: the inbox re-sorts live, so a row's position is
# stale by the time an adb tap lands.
tap() {
  # TDROID_ADB picks the device (e.g. host:5555 for adb over TCP); unset = adb's default device
  local adb=(adb ${TDROID_ADB:+-s "$TDROID_ADB"}) xml="$DIR/ui.xml" xy
  "${adb[@]}" shell uiautomator dump /sdcard/tdroid-ui.xml >/dev/null
  "${adb[@]}" pull -q /sdcard/tdroid-ui.xml "$xml" >/dev/null
  xy=$(python3 -I - "$xml" "$1" <<'EOF'
import re, sys, xml.etree.ElementTree as ET
for n in ET.parse(sys.argv[1]).iter("node"):
    if (n.get("text") or "") == sys.argv[2]:
        a, b, c, d = map(int, re.findall(r"\d+", n.get("bounds"))); print((a + c) // 2, (b + d) // 2); break
EOF
)
  [ -n "$xy" ] || { echo "no UI node with text '$1'" >&2; exit 1; }
  # shellcheck disable=SC2086
  "${adb[@]}" shell input tap $xy && echo "tapped '$1' at $xy"
}

case "${1:-}" in
  up) up ;;
  down) down ;;
  status) status ;;
  tap) tap "${2:?text}" ;;
  *) echo "usage: $0 up|down|status|tap <text>" >&2; exit 2 ;;
esac
