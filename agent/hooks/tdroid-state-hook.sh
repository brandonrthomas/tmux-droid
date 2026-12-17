#!/bin/sh
# tdroid-state-hook: a Claude Code hook for tmux-droid.
#
# Records the session's latest hook event, so tdroid-agent can tell working / idle / waiting
# without reading the screen. Register it for UserPromptSubmit, PreToolUse, Stop and
# Notification (see docs/helper.md, "Hook state files").
#
# Reads the hook's JSON from stdin (`session_id`, `hook_event_name`) and writes
#   $TDROID_STATE_DIR/<session_id>.json   (default ~/.cache/tdroid/state)
# as {"event": "<hook_event_name>", "t": <unix seconds>}, atomically (temp file + rename).
# Prints nothing and always exits 0: a failing hook must never block Claude.

python3 -c '
import json, os, re, sys, time
tmp = None
try:
    d = json.load(sys.stdin)
    sid, ev = d.get("session_id"), d.get("hook_event_name")
    if not (isinstance(sid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid)
            and isinstance(ev, str) and ev):
        sys.exit(0)
    base = os.environ.get("TDROID_STATE_DIR") or os.path.expanduser("~/.cache/tdroid/state")
    os.makedirs(base, mode=0o700, exist_ok=True)
    tmp = os.path.join(base, ".%s.%d.tmp" % (sid, os.getpid()))
    with open(tmp, "w") as f:
        json.dump({"event": ev, "t": int(time.time())}, f)
    os.replace(tmp, os.path.join(base, sid + ".json"))
    tmp = None
except Exception:
    pass
finally:
    if tmp:
        try:
            os.unlink(tmp)
        except OSError:
            pass
' >/dev/null 2>&1 || true
exit 0
