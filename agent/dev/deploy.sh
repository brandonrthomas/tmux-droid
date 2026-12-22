#!/usr/bin/env bash
# Copy the agent to servers as ~/.local/bin/tdroid-agent (on the machine with this checkout, a symlink
# to agent/tdroid_agent.py works too; make it again with `ln -sfn` after a change). Running helpers then
# reload by themselves. Re-run after changing it.   Usage: agent/dev/deploy.sh HOST...
# (HOST is anything ssh accepts: an alias from ~/.ssh/config, user@host, …)
set -euo pipefail
AGENT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/tdroid_agent.py"
for h in "$@"; do
  # The new copy must say hello, run the way the app runs it, before it replaces the installed one.
  hello=$(ssh -o BatchMode=yes "$h" 'mkdir -p ~/.local/bin && cd ~/.local/bin && cat > tdroid-agent.new && chmod +x tdroid-agent.new &&
    echo | TDROID_IDLE_TIMEOUT=5 ./tdroid-agent.new serve | grep "\"ev\":\"hello\"" &&
    mv tdroid-agent.new tdroid-agent || { rm -f ~/.local/bin/tdroid-agent.new; exit 1; }' < "$AGENT") ||
    { echo "$h: failed, the installed helper is unchanged" >&2; exit 1; }
  echo "$h: $hello"
done
