#!/usr/bin/env bash
# Copy the agent to servers as ~/.local/bin/tdroid-agent (on the machine with this checkout, a symlink
# to agent/tdroid_agent.py works too). Re-run after changing it.   Usage: agent/dev/deploy.sh HOST...
# (HOST is anything ssh accepts: an alias from ~/.ssh/config, user@host, …)
set -euo pipefail
AGENT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/tdroid_agent.py"
for h in "$@"; do
  ssh -o BatchMode=yes "$h" 'mkdir -p ~/.local/bin && cat > ~/.local/bin/tdroid-agent.new && chmod +x ~/.local/bin/tdroid-agent.new && mv ~/.local/bin/tdroid-agent.new ~/.local/bin/tdroid-agent' < "$AGENT"
  # smoke test: the protocol hello, run the way the app runs it
  hello=$(echo | ssh -o BatchMode=yes "$h" 'TDROID_IDLE_TIMEOUT=5 "$HOME/.local/bin/tdroid-agent" serve 2>/dev/null | head -1')
  echo "$h: $hello"
done
