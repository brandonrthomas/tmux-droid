#!/usr/bin/env python3
"""tdroid-agent: server helper for the tmux-droid Android app.

Speaks JSON lines over stdin/stdout. Runs as:
    tdroid-agent serve       # protocol loop
    tdroid-agent list        # dump panes as JSON
    tdroid-agent snapshot <pane>
    tdroid-agent messages <transcript.jsonl> [n]
"""

import argparse
import base64
import codecs
import datetime
import fcntl
import glob
import hashlib
import json
import os
import platform
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse

# ---------------------------------------------------------------------------
# Config (overridable via env)
# ---------------------------------------------------------------------------

CLAUDE_DIR = os.environ.get("TDROID_CLAUDE_DIR", os.path.expanduser("~/.claude"))
STATE_DIR = os.environ.get("TDROID_STATE_DIR", os.path.expanduser("~/.cache/tdroid/state"))
TMUX_SOCKET = os.environ.get("TDROID_TMUX_SOCKET", "")
# Last known activity per pane, kept between agent runs (the agent restarts with every connection).
ACTIVITY_FILE = os.path.join(os.path.dirname(os.path.normpath(STATE_DIR)), "activity.json")
# Claude rewinds seen on screen, per transcript: [leaf, cut] (TranscriptNormalizer.head), newest 50
REWIND_FILE = os.path.join(os.path.dirname(os.path.normpath(STATE_DIR)), "rewind.json")
# Titles found by reading whole transcripts, so a new helper needn't (get_session_name)
NAMES_FILE = os.path.join(os.path.dirname(os.path.normpath(STATE_DIR)), "names.json")
ESC_GAP = 0.1  # s between two Escapes in one `keys` op
REWIND_CHECK_S = 4  # s after agy's or Codex's rewind closes: look for its cut every poll / pane refresh each second

LIST_DIRS_MAX = 500  # list-dirs entries per reply

UPLOAD_DIR = os.path.join(os.path.dirname(os.path.normpath(STATE_DIR)), "uploads")  # ~/.cache/tdroid/uploads
UPLOAD_MAX = 256 * 1024 * 1024
IMAGE_MAX = 20 * 1024 * 1024  # an image shown in the chat: it is read whole
UPLOAD_TOKEN_RE = re.compile(r"[A-Za-z0-9]{8,32}")  # a chunked upload's id (see Server._op_upload)
UPLOAD_PART_MAX_AGE = 3600  # s: an unfinished chunked upload's part file untouched this long goes

# A pane that keeps changing (tail -f, a build log) stops moving up the inbox once it has been
# changing for LIVE_AFTER seconds with no gap longer than QUIET_GAP; it is flagged "live" instead.
LIVE_AFTER = 60
QUIET_GAP = 30

# Exit if no request arrives for this long. The app pings every 30 s in the foreground and every
# 90 s in the background; without this, an agent whose SSH connection died half-open (phone killed,
# network switched) lingers until TCP gives up.
IDLE_TIMEOUT = float(os.environ.get("TDROID_IDLE_TIMEOUT", "300"))

DRAIN_TIMEOUT = 10  # s a helper that is leaving waits for input still queued for a pane

# A poll-loop step that keeps failing sends at most one `error` event per this many seconds.
ERROR_EVERY = 30
UPDATE_QUIET = 5  # an updated helper makes way for the new one once nothing but pings came for this many seconds
SCREEN_FAIL_INTERVAL = 2.0  # screen poll interval while the open pane can't be captured (closed)

VERSION = "0.4.0"
PROTO = 1

# ---------------------------------------------------------------------------
# tmux helpers — every tmux call goes through here
# ---------------------------------------------------------------------------

def _tmux_base_args():
    """Return the base tmux command list, with -L if a socket is set."""
    args = ["tmux"]
    if TMUX_SOCKET:  # a private dev/test server: never load the user's config into it
        args += ["-f", "/dev/null", "-L", TMUX_SOCKET]
    return args


def whole_text(s):
    """`s` with each lone surrogate (half an emoji, cut by whatever wrote it) as U+FFFD: such a string
    can't be written as UTF-8 at all."""
    try:
        s.encode()
        return s
    except UnicodeEncodeError:
        return s.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def tmux_arg(s):
    """User text as one tmux argument: tmux takes a trailing `;` for the end of the command."""
    return s[:-1] + "\\;" if s.endswith(";") else s


def tmux_name(s):
    """A name or folder for an argument tmux expands as a format (-c, -n, new-session's -s, rename-window):
    unescaped, a folder named `#(cmd)` runs cmd. `##` stands for `#`, but tmux leaves #s before a `[` alone."""
    return tmux_arg(re.sub(r"#+(?![#\[])", lambda m: m.group() * 2, s))


def tmux_run(*args, check=True, input_data=None, timeout=10):
    """Run a tmux command and return stdout. Raises on failure if check=True."""
    if len(args) == 4 and args[:3] == ("capture-pane", "-p", "-t"):
        shot = getattr(_listing, "screens", {}).get(args[3])
        if shot is not None:
            return shot
    cmd = _tmux_base_args() + [whole_text(a) for a in args]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           input=whole_text(input_data) if input_data else input_data)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"tmux command timed out: {cmd}")
    if check and r.returncode != 0:
        raise RuntimeError(f"tmux error ({r.returncode}): {r.stderr.strip()}")
    return r.stdout


_listing = threading.local()  # .screens: pane id -> text, while this thread lists the panes


def capture_screens(pane_ids):
    """{pane id: screen text} of many panes in few tmux runs: each run costs about as much as the 40
    captures in it. A pane that closed ends its run early: the ones after it are missing here."""
    mark, out = f"<<<tdroid {os.urandom(4).hex()}>>>", {}  # unguessable, so pane text can't fake it
    for i in range(0, len(pane_ids), 40):
        batch = pane_ids[i:i + 40]
        args = []
        for pid in batch:
            args += ["capture-pane", "-p", "-t", pid, ";", "display-message", "-p", "-t", pid, mark, ";"]
        try:
            texts = tmux_run(*args[:-1], check=False).split(mark + "\n")
        except RuntimeError:
            continue
        out.update(zip(batch, texts[:-1]))
    return out


def tmux_server_start():
    """The tmux server's start time, which tells one server's pane ids from the next one's."""
    try:
        return tmux_run("display-message", "-p", "#{start_time}").strip()
    except RuntimeError:
        return ""


# ---------------------------------------------------------------------------
# Process tree helpers
# ---------------------------------------------------------------------------

def get_ppid(pid):
    """Get parent pid from /proc."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("PPid:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def get_proc_name(pid):
    """Get the process command name from /proc/pid/comm.

    Claude Code's native install keeps each version as a file named after it
    (~/.local/share/claude/versions/2.1.346). Started by that path, as an sbx sandbox does, its comm is
    the version, not "claude": such a process counts as "claude"."""
    try:
        with open(f"/proc/{pid}/comm") as f:
            name = f.read().strip()
    except OSError:
        return None
    if re.fullmatch(r"\d+\.\d+\.\d+", name):
        try:
            if "/claude/versions/" in os.readlink(f"/proc/{pid}/exe"):
                return "claude"
        except OSError:
            pass
    return name


def proc_snapshot():
    """One pass over /proc. Returns (children: ppid -> [pid], names: pid -> comm)."""
    children, names = {}, {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        name = get_proc_name(pid)
        ppid = get_ppid(pid)
        if name is None or ppid is None:
            continue
        names[pid] = name
        children.setdefault(ppid, []).append(pid)
    return children, names


AGENT_COMMS = ("claude", "pi", "codex", "antigravity")  # antigravity: agy's binary


def find_agent_process(pane_pid, procs, comms=AGENT_COMMS):
    """(pid, comm) of the pane process itself or its nearest descendant (breadth-first) whose comm is
    in `comms`, else (None, None). With the default, the pane's agent: the shallowest one, so an
    agent's own tools (agy running `claude -p`, pi running codex) don't change what the pane runs."""
    children, names = procs
    queue, seen = [pane_pid], set()
    while queue:
        p = queue.pop(0)
        if p in seen:
            continue
        seen.add(p)
        if names.get(p) in comms:
            return p, names[p]
        queue.extend(children.get(p, []))
    return None, None


def find_named_process(pane_pid, name, procs):
    """The pane process itself or its nearest descendant whose comm is `name`, else None."""
    return find_agent_process(pane_pid, procs, (name,))[0]


# ---------------------------------------------------------------------------
# pi session discovery (pi coding agent: ~/.pi/agent/sessions/--<cwd>--/<time>_<id>.jsonl)
# ---------------------------------------------------------------------------

SESSION_FILES = {}  # session id -> file, for sessions found outside ~/.claude (pi, Codex, sandboxed
                   # Claude); find_transcript() looks here first


def proc_env(pid, names):
    """The given variables from a process's environment (only those are kept), or {}."""
    out = {}
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            for kv in f.read().split(b"\0"):
                k, _, v = kv.partition(b"=")
                k = k.decode(errors="replace")
                if k in names:
                    out[k] = v.decode(errors="replace")
    except OSError:
        pass
    return out


def newest_since(paths, started):
    """The most recently modified of `paths` written since `started` (Unix s, with 2 s slack), else None."""
    best, best_m = None, 0
    for f in paths:
        try:
            m = os.path.getmtime(f)
        except OSError:
            continue
        if m >= started - 2 and m > best_m:
            best, best_m = f, m
    return best


def _proc_start_time(pid):
    """A process's start time in Unix seconds, from /proc (None if unknown)."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        with open("/proc/stat") as f:
            btime = next(int(l.split()[1]) for l in f if l.startswith("btime "))
        return btime + int(fields[19]) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def proc_view(pid, path):
    """A path as process `pid` sees it, readable from here.

    A process in another mount namespace (an sbx/bwrap sandbox) can see different files at the same
    path, or files at paths that don't exist on the host: read those through /proc/<pid>/root, its
    own view of the filesystem. Same namespace: the path as is.
    """
    if not path or not path.startswith("/"):
        return path
    try:
        if os.stat(f"/proc/{pid}/ns/mnt").st_ino == os.stat("/proc/self/ns/mnt").st_ino:
            return path
    except OSError:
        return path
    return f"/proc/{pid}/root" + path


def pi_session_dir(pid):
    """Where pi process `pid` files its sessions, as a path readable from here (see proc_view).

    pi's order: --session-dir (not readable: pi overwrites its argv), $PI_CODING_AGENT_SESSION_DIR,
    the `sessionDir` setting (relative to its cwd), else <agent dir>/sessions/--<cwd with / as ->--.
    A custom directory holds the session files directly, with no per-directory subfolder.
    """
    env = proc_env(pid, ("PI_CODING_AGENT_DIR", "PI_CODING_AGENT_SESSION_DIR", "HOME"))
    try:
        cwd = os.readlink(f"/proc/{pid}/cwd")  # as the process sees it
    except OSError:
        return None
    home = env.get("HOME") or os.path.expanduser("~")

    def expand(p):
        return home + p[1:] if p == "~" or p.startswith("~/") else p

    agent_dir = expand(env.get("PI_CODING_AGENT_DIR") or "~/.pi/agent")
    custom = env.get("PI_CODING_AGENT_SESSION_DIR")
    if not custom:
        try:
            with open(proc_view(pid, os.path.join(agent_dir, "settings.json"))) as f:
                custom = (json.load(f) or {}).get("sessionDir")
        except (OSError, ValueError, AttributeError):
            custom = None
    if isinstance(custom, str) and custom:
        d = expand(custom)
        d = d if d.startswith("/") else os.path.join(cwd, d)
    else:
        enc = "--" + re.sub(r"[/\\:]", "-", cwd.lstrip("/\\")) + "--"
        d = os.path.join(agent_dir, "sessions", enc)
    return proc_view(pid, os.path.normpath(d))


def _pi_registered(pi_pid, registry):
    """The session file pi's clatter extension registered for the process, or None."""
    path = None
    for e in registry:
        try:
            sf = proc_view(pi_pid, e.get("sessionFile") or "")
            if int(e.get("pid") or 0) == pi_pid and sf and os.path.isfile(sf):
                path = sf
        except (TypeError, ValueError):
            continue
    return path


def share_pi_files(pids, registry):
    """{pid: session file or None} for each unregistered pi that shares its session directory with
    another pi: "the newest file" would be the same one for all, and move between them with every message.
    A file goes to the pi started last before the file was; each pi takes the file started last of its
    own, else of those no pi took that were written since it started. File times that don't change with
    every message keep the choice the same from poll to poll and from one helper to the next."""
    dirs = {}
    for pid in pids:
        d = pi_session_dir(pid)
        if d:
            dirs.setdefault(d, []).append((_proc_start_time(pid) or 0, pid))
    out = {}
    for d, group in dirs.items():
        if len(group) < 2:
            continue
        registered = {pid: _pi_registered(pid, registry) for _, pid in group}
        guess = sorted(((start, pid) for start, pid in group if not registered[pid]), reverse=True)
        taken = {os.path.realpath(p) for p in registered.values() if p}
        files = []  # (when started, last write, path), the last started first
        for f in glob.glob(os.path.join(glob.escape(d), "*.jsonl")):
            try:
                written = os.path.getmtime(f)
            except OSError:
                continue
            if guess and written >= guess[-1][0] - 2 and os.path.realpath(f) not in taken:
                files.append((_file_started(f), written, f))
        files.sort(reverse=True)
        owner = {f: next((pid for start, pid in guess if start <= began + 1), None) for began, _, f in files}
        for own in (True, False):
            for start, pid in guess:
                if out.get(pid) is None:
                    out[pid] = next((f for _, written, f in files if f not in out.values() and written >= start - 2
                                     and (owner[f] == pid or not own)), None)
    return out


def find_pi_session(pi_pid, registry, pane_id=None, shared=None):
    """pi info dict for a pane whose process `pi_pid` is pi, in the same shape as Claude's.

    The session file comes from the Clatter registry when pi's clatter extension registered it,
    else it is the newest file in the process's session directory written since the process
    started (a pi that hasn't saved a message yet has none: the screen view is used until then), or
    the one share_pi_files chose (`shared`) when several pi run there.
    """
    path = _pi_registered(pi_pid, registry)
    exact = path is not None
    if path is None and pi_pid in (shared or {}):
        path = shared[pi_pid]
    elif path is None:
        d = pi_session_dir(pi_pid)
        if d:
            path = newest_since(glob.glob(os.path.join(glob.escape(d), "*.jsonl")), _proc_start_time(pi_pid) or 0)
    sid = None
    if path:
        base = os.path.basename(path)[:-len(".jsonl")]
        sid = base.split("_", 1)[1] if "_" in base else base
        SESSION_FILES[sid] = path
    return {
        "sessionId": sid,
        "name": get_session_name(sid, path) if path else None,
        "transcript": path is not None,
        "state": get_state_from_screen(pane_id, "pi") if pane_id else "unknown",
        "harness": "pi",
        **({"_exact": True} if exact else {"_pid": pi_pid}),
    }


# ---------------------------------------------------------------------------
# Codex session discovery (Codex CLI: $CODEX_HOME/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl)
# ---------------------------------------------------------------------------

_codex_meta_cache = {}  # rollout path -> (mtime, session_meta payload)


def _codex_meta(path):
    """The session_meta payload on a rollout file's first line, or {}. Cached per (path, mtime)."""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    hit = _codex_meta_cache.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        with open(path, "rb") as f:
            obj = json.loads(f.readline())
        meta = obj.get("payload") or {} if obj.get("type") == "session_meta" else {}
    except (OSError, ValueError, AttributeError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    if len(_codex_meta_cache) > 2000:
        _codex_meta_cache.clear()
    _codex_meta_cache[path] = (mtime, meta)
    return meta


def _codex_subagent(path):
    """Whether a rollout is a sub-agent's thread: its thread_source is "subagent" or its source an
    object (inferred; yours have source "cli", or "vscode" from 0.177's daemon)."""
    meta = _codex_meta(path)
    return meta.get("thread_source") == "subagent" or isinstance(meta.get("source"), dict)


def codex_open_rollout(pid):
    """(the rollout file Codex process `pid` holds open for the thread it shows, readable from here (see
    proc_view), or None; that thread's id, or None).

    Codex keeps its current rollout open from the first message on, and from the start when it
    resumes or forks a session; after a rewind it moves to the new segment file. The thread it shows:
    Codex 0.172 holds $CODEX_HOME/thread-writer-locks/<thread id>.lock for each thread it has open,
    from the start (before the thread has a file). /clear takes a new lock and keeps the old thread's
    lock and rollout open, so the newest lock (by mtime: the file is created when taken) names the
    thread on screen; until its first message it has no file (None, its id). No lock (an older Codex):
    the most recently written open rollout. Not readable for another user's process (a sandbox user),
    or a Codex that talks to a remote app server."""
    try:
        fds = os.listdir(f"/proc/{pid}/fd")
    except OSError:
        return None, None
    found, locks = set(), []
    for fd in fds:
        try:
            t = os.readlink(f"/proc/{pid}/fd/{fd}")
        except OSError:
            continue
        if "/sessions/" in t and os.path.basename(t).startswith("rollout-") and t.endswith(".jsonl"):
            found.add(proc_view(pid, t))
        elif "/thread-writer-locks/" in t and t.endswith(".lock"):
            try:  # stat through the fd: the lock itself, whatever mount namespace it is in
                locks.append((os.stat(f"/proc/{pid}/fd/{fd}").st_mtime, os.path.basename(t)[:-len(".lock")]))
            except OSError:
                pass
    # Sub-agent threads have rollouts of their own, open in the same process: prefer one that isn't a
    # sub-agent's, then the most recently written.
    # shortcut: a sub-agent's lock taken before its rollout exists counts as the thread on screen
    # (no file yet) until that rollout is written; check against a real multi-agent Codex if it shows.
    subs = {_codex_meta(p).get("id") for p in found if _codex_subagent(p)}
    thread = max((l for l in locks if l[1] not in subs), default=(0, None))[1]
    if thread:
        found = {p for p in found if _codex_meta(p).get("id") == thread}

    def rank(p):
        try:
            return (not _codex_subagent(p), os.path.getmtime(p))
        except OSError:
            return (False, 0)
    return (max(found, key=rank) if found else None), thread


_codex_served = [None, None, None]  # [procs, home, threads]: one scan per pane listing


def codex_served_threads(procs, home):
    """{thread id: [rollout path or None, lock mtime or None]}: the threads the user's Codex app-server
    processes (a `codex app-server …` argv, among `procs`, a proc_snapshot) hold open for $CODEX_HOME
    `home`. Codex 0.177's TUI is a client of a shared app-server daemon (`codex app-server
    --remote-control --listen unix://… --managed-daemon`), which holds the rollout and the
    thread-writer lock of every thread its clients have open; the TUI holds neither. (A TUI started
    with --no-daemon, or with -c overrides, runs its threads itself, as 0.172 did.) A lock is taken
    when the thread is started, resumed or loaded; a thread has a rollout from its first message.
    Scanned once per pane listing."""
    if _codex_served[0] is procs and _codex_served[1] == home:
        return _codex_served[2]
    threads = {}
    real = os.path.realpath(home)  # fd links name real paths
    sessions, locks = os.path.join(real, "sessions", ""), os.path.join(real, "thread-writer-locks", "")
    for pid, name in procs[1].items():
        if name != "codex":
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                if b"app-server" not in f.read().split(b"\0"):
                    continue
            fds = os.listdir(f"/proc/{pid}/fd")
        except OSError:
            continue
        for fd in fds:
            try:
                t = os.readlink(f"/proc/{pid}/fd/{fd}")
                if t.startswith(sessions) and os.path.basename(t).startswith("rollout-") and t.endswith(".jsonl"):
                    tid = _codex_meta(t).get("id")
                    entry = threads.setdefault(tid, [None, None]) if tid else None
                    if entry and (entry[0] is None or os.path.getmtime(t) > os.path.getmtime(entry[0])):
                        entry[0] = t  # after a rewind: the newest segment
                elif t.startswith(locks) and t.endswith(".lock"):
                    threads.setdefault(os.path.basename(t)[:-len(".lock")], [None, None])[1] = os.stat(f"/proc/{pid}/fd/{fd}").st_mtime
            except OSError:
                continue
    _codex_served[:] = [procs, home, threads]
    return threads


def codex_footer_title(text):
    """The thread title in Codex 0.177's footer, the rows under the rule below its input box:
    "<Model> <effort> · <folder> · <title>", wrapped onto more rows, then "← for agents · ? for
    shortcuts". During the first turn, before Codex names the thread, the title is your first
    message, cut short with "…". "" when the footer has no title (a thread with no message yet, or one
    never named), None when no footer shows (a menu is up, or not 0.177's layout)."""
    lines = [ANSI_RE.sub("", l).replace(" ", " ").rstrip() for l in text.split("\n")]
    box = max((j for j, r in enumerate(lines) if r == "›" or r.startswith("› ")), default=None)
    if box is None:
        return None
    hint = lambda r: re.match(r"\s*(← |\? for shortcuts)", r)  # the hints row under the footer
    rule = next((j for j in range(box + 1, len(lines)) if _is_rule(lines[j])), None)
    rows = []
    if rule is not None:
        for r in lines[rule + 1:]:
            if not r.strip() or hint(r):
                break
            rows.append(r.strip())
    else:  # no rule under the box (seen at 159 columns): the footer is the rows just above the hints row
        hints = next((j for j in range(box + 1, len(lines)) if hint(lines[j])), None)
        if hints is None:
            return None
        j = hints - 1
        while j > box and lines[j].strip() and len(rows) < 4:
            rows.insert(0, lines[j].strip())
            j -= 1
        if not rows or " · " not in rows[0]:
            return None
    parts = " ".join(rows).split(" · ", 2)
    return parts[2] if len(parts) == 3 else "" if len(parts) == 2 else None


def _codex_title_match(name, title):
    """Whether a thread name is the footer's title (rows joined at any wrap; "…" ends a cut one). The
    footer can carry more items after the title (" · Main [default]", the agent): those are ignored."""
    n, t = re.sub(r"\s+", "", name or ""), re.sub(r"\s+", "", title)
    return bool(n) and (n == t or t.startswith(n + "·") or (t.endswith("…") and n.startswith(t[:-1])))


def _codex_next_start(pid, cwd, started, procs):
    """When the next Codex TUI in folder `cwd` started after process `pid`: a daemon client (holding no
    rollout or lock itself), not an app-server. inf if none."""
    nxt = float("inf")
    for q, name in procs[1].items():
        if name != "codex" or q == pid:
            continue
        s = _proc_start_time(q)
        if not s or s <= started or s >= nxt:
            continue
        try:
            with open(f"/proc/{q}/cmdline", "rb") as f:
                if os.readlink(f"/proc/{q}/cwd") != cwd or b"app-server" in f.read().split(b"\0"):
                    continue
        except OSError:
            continue
        if codex_open_rollout(q) == (None, None):
            nxt = s
    return nxt


_codex_pinned = {}  # (pane id, Codex pid) -> the thread last matched exactly, while the daemon still holds it


def codex_served_thread(pid, home, cwd, started, procs, pane_id=None):
    """(rollout path or None, thread id or None, exact) for a Codex TUI (process `pid`, folder `cwd`,
    started at `started`) whose threads an app-server daemon runs (codex_served_threads), or None when
    no app-server holds any thread (an older Codex: the folder scan).

    The TUI's thread is one the daemon holds whose session_meta cwd is the TUI's folder (sub-agents'
    left out). Exactly one, started by a TUI (originator "codex-tui"), with no thread taken since then
    that has no file yet, is exact. Otherwise (two Codex in one folder; another client's thread there,
    such as Claude Code's Codex plugin; after /clear, which starts a new thread and leaves the old one
    loaded for a few minutes; a fresh TUI), the footer's title (codex_footer_title) decides. While the
    footer is hidden (a menu or /status is up), the pane keeps its last exact match if still held: the one
    loaded thread with that name is exact; no title means a thread with no name: the newest fresh one
    (no file: the intro), else the newest unnamed one here. Without that: the newest TUI-started thread
    here taken between this TUI's start and the next Codex TUI's start in this folder, else the
    newest here (not exact)."""
    threads = codex_served_threads(procs, home)
    for k in [k for k in _codex_pinned if k[1] not in procs[1]]:  # that Codex has exited
        del _codex_pinned[k]
    if not threads:
        return None

    def at(tid):
        p, lock = threads[tid]
        return lock if lock is not None else _file_started(p)
    files = {tid: p for tid, (p, _) in threads.items() if p and not _codex_subagent(p)}
    here = [tid for tid, p in files.items() if _codex_meta(p).get("cwd") == cwd]
    tui = [tid for tid in here if _codex_meta(files[tid]).get("originator") == "codex-tui"]
    since = max([started - 2] + [at(t) for t in here])
    fresh = [tid for tid, (p, _) in threads.items() if p is None and at(tid) >= since]
    key = (pane_id, pid)
    if len(here) == 1 and tui and not fresh:
        if pane_id:
            _codex_pinned[key] = here[0]
        return files[here[0]], here[0], True
    try:
        title = codex_footer_title(tmux_run("capture-pane", "-p", "-t", pane_id)) if pane_id else None
    except RuntimeError:
        title = None
    if title is None and pane_id and _codex_pinned.get(key) in files:  # footer hidden (a menu, /status): keep the last exact match
        return files[_codex_pinned[key]], _codex_pinned[key], True
    pool = tui or here
    if title:
        named = [tid for tid in files if (tid in here or at(tid) >= started - 2)
                 and _codex_title_match(codex_session_name(home, tid), title)]
        if len(named) == 1:
            if pane_id:
                _codex_pinned[key] = named[0]
            return files[named[0]], named[0], True
        pool = named or [tid for tid in here if not codex_session_name(home, tid)] or pool  # not named yet: its first turn
    elif title == "":  # a thread with no name: a fresh one first (the intro), else an unnamed one here
        unnamed = fresh or [tid for tid in here if not codex_session_name(home, tid)]
        if unnamed:
            pick = max(unnamed, key=at)
            return files.get(pick), pick, False
    if not pool:
        return None, None, False
    nxt = _codex_next_start(pid, cwd, started, procs)
    pick = max((t for t in pool if started - 2 <= at(t) < nxt - 2), key=at, default=None) or max(pool, key=at)
    return files[pick], pick, False


_codex_names = {}  # session_index.jsonl path -> (mtime, {thread id: name})


def codex_session_name(home, sid):
    """A Codex thread's name (the title Codex gives it, or /rename's) from $CODEX_HOME/session_index.jsonl."""
    path = os.path.join(home, "session_index.jsonl")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    hit = _codex_names.get(path)
    if not hit or hit[0] != mtime:
        names = {}
        try:
            with open(path, "rb") as f:
                for raw in f:
                    try:
                        o = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(o, dict) and isinstance(o.get("id"), str) and isinstance(o.get("thread_name"), str):
                        names[o["id"]] = o["thread_name"]  # later lines win (a rename appends)
        except OSError:
            pass
        hit = _codex_names[path] = (mtime, names)
    return hit[1].get(sid)


def find_codex_session(codex_pid, pane_id=None, procs=None):
    """Codex info dict (Claude's shape, harness "codex") for a pane whose process `codex_pid` is Codex.

    The session is the rollout file the process holds open (codex_open_rollout); that match is exact
    (`_exact`), so one_pane_per_transcript keeps it over another pane's guess. A Codex 0.177 TUI holds
    none: its threads run in the shared app-server daemon, and its session is found among the daemon's
    (codex_served_thread; needs `procs`, the pane listing's proc_snapshot). With none open and no
    app-server holding any (a fresh older Codex, which has no file yet), the newest rollout
    file under the process's $CODEX_HOME (else $HOME/.codex) written since the process started whose
    session_meta id is the thread its newest lock names (else whose cwd is the process's cwd). Codex
    writes the file at its first message, so a fresh Codex, and one just after /clear, shows the
    screen view until then.

    Codex files a rollout under the date its session began, so a session resumed or kept open for
    days lives in an older folder: the date folders of today and the two days before are searched
    first, and only if none of them has a match, those of the 11 days before that.
    """
    env = proc_env(codex_pid, ("CODEX_HOME", "HOME"))
    home = env.get("CODEX_HOME") or (os.path.join(env["HOME"], ".codex") if env.get("HOME") else None)
    home = proc_view(codex_pid, home)
    started = _proc_start_time(codex_pid) or 0
    try:
        cwd = os.readlink(f"/proc/{codex_pid}/cwd")
    except OSError:
        cwd = None
    path, thread = codex_open_rollout(codex_pid)
    # its own open file, or the thread its lock names: authoritative over another pane's folder-scan guess
    exact = path is not None or thread is not None
    served = codex_served_thread(codex_pid, home, cwd, started, procs, pane_id) if not exact and home and procs else None
    if served:
        path, thread, exact = served
    elif home and not path:
        def newest_in(days):
            files = []
            for days_ago in days:
                day = time.localtime(time.time() - days_ago * 86400)
                files += glob.glob(os.path.join(glob.escape(home), "sessions", time.strftime("%Y/%m/%d", day), "rollout-*.jsonl"))
            recent = []  # written since the process started (stat only), before any file is opened
            for f in files:
                try:
                    if os.path.getmtime(f) >= started - 2:
                        recent.append(f)
                except OSError:
                    pass
            if thread:  # its thread has no open file: that thread's file (its id is in the name), no other
                return newest_since([f for f in recent if thread in os.path.basename(f)
                                     and _codex_meta(f).get("id") == thread], started)
            return newest_since([f for f in recent if _codex_meta(f).get("cwd") == cwd], started)
        path = newest_in(range(0, 3)) or newest_in(range(3, 14))
    sid = _codex_meta(path).get("id") if path else None
    if path and sid:
        SESSION_FILES[sid] = path
    return {
        "sessionId": sid,
        "name": codex_session_name(home, sid) if home and sid else None,
        "transcript": bool(path and sid),
        "state": get_session_state(sid, pane_id, "codex") if pane_id else "unknown",
        "harness": "codex",
        "_pid": codex_pid,
        **({"_exact": True} if exact else {}),
    }


# ---------------------------------------------------------------------------
# Antigravity CLI (agy) session discovery (<data dir>/brain/<conversation>/.system_generated/logs/)
# ---------------------------------------------------------------------------

AGY_LOCK_RE = re.compile(r"^(.*)/presence/([0-9a-fA-F-]{36})\.lock$")


def agy_transcript(data_dir, conv):
    return os.path.join(data_dir, "brain", conv, ".system_generated", "logs", "transcript_full.jsonl")


def find_agy_session(agy_pid, pane_id=None):
    """agy info dict (Claude's shape, harness "agy") for a pane whose process `agy_pid` is agy
    (Antigravity CLI: its `agy` wrapper execs a binary named `antigravity`).

    The conversation is the one whose <data dir>/presence/<id>.lock the process holds open, from its
    first message on (also after `-c` / --conversation); the match is exact (`_exact`). An agy
    holding no lock has no conversation yet: the screen view (its intro) until its first message.
    (cache/last_conversations.json[cwd] is no substitute: written since this agy started, it would be
    another agy's conversation in the same folder.) The name is the title in annotations/<id>.pbtxt."""
    data, conv = None, None
    try:
        fds = os.listdir(f"/proc/{agy_pid}/fd")
    except OSError:
        fds = []
    for fd in fds:
        try:
            m = AGY_LOCK_RE.match(os.readlink(f"/proc/{agy_pid}/fd/{fd}"))
        except OSError:
            continue
        if m:
            data, conv = proc_view(agy_pid, m.group(1)), m.group(2)
            break
    path = agy_transcript(data, conv) if conv else None
    path = path if path and os.path.isfile(path) else None
    name = None
    if path:
        SESSION_FILES[conv] = path
        try:
            with open(os.path.join(data, "annotations", conv + ".pbtxt"), errors="replace") as f:
                m = re.search(r'title:"((?:[^"\\]|\\.)*)"', f.read(64 * 1024))
            name = re.sub(r'\\(["\\])', r"\1", m.group(1)) if m else None
        except OSError:
            pass
    return {
        "sessionId": conv if path else None,
        "name": name,
        "transcript": path is not None,
        "state": get_state_from_screen(pane_id, "agy") if pane_id else "unknown",
        "harness": "agy",
        "_pid": agy_pid,
        **({"_exact": True} if path else {}),
    }


# ---------------------------------------------------------------------------
# Claude session discovery
# ---------------------------------------------------------------------------

def load_registry(harness="claude"):
    """Load the Clatter registry entries of one harness ("claude" or "pi"). Returns list of dicts."""
    reg_dir = os.path.join(CLAUDE_DIR, "clatter", "registry")
    entries = []
    if not os.path.isdir(reg_dir):
        return entries
    for fn in os.listdir(reg_dir):
        if not fn.endswith(".json"):
            continue
        path = os.path.join(reg_dir, fn)
        try:
            with open(path) as f:
                data = json.load(f)
            if data.get("harness", "claude") != harness:  # entries without one are Claude's
                continue
            entries.append(data)
        except (OSError, json.JSONDecodeError):
            continue
    return entries


def find_transcript(session_id):
    """Find the transcript .jsonl file for a session ID (Claude, or pi/Codex/sandboxed Claude via SESSION_FILES)."""
    if session_id in SESSION_FILES:
        return SESSION_FILES[session_id]
    projects_dir = os.path.join(CLAUDE_DIR, "projects")
    if not os.path.isdir(projects_dir):
        return None
    pattern = os.path.join(projects_dir, "*", f"{session_id}.jsonl")
    matches = glob.glob(pattern)
    if matches:
        return matches[0]
    return None


def find_claude_session(pane_id, pane_pid, pane_cwd, registry=None, procs=None):
    """Find Claude session info for a pane. Returns a claude dict or None.

    Returns None if the pane doesn't run Claude at all.
    Returns a dict with sessionId, name, transcript, state if it does.
    `registry` and `procs` let list_panes() load them once for all panes.
    """
    if registry is None:
        registry = load_registry()
    children, names = procs or proc_snapshot()
    cpid = find_named_process(pane_pid, "claude", (children, names))

    # Claude's own record of the process: exact, and it follows /clear and --resume at once
    rec = claude_session_record(cpid) if cpid else None
    if rec:
        sid, path = rec["sessionId"], rec["_path"]
        if path:
            SESSION_FILES[sid] = path
        state = get_session_state(sid, pane_id)
        if state == "unknown":  # a dialog the screen parser doesn't know: Claude's own word
            state = {"busy": "working", "idle": "idle", "waiting": "waiting"}.get(rec.get("status"), state)
        return {
            "sessionId": sid,
            # A name the user gave: a branched session's file can end with a title line naming the original
            "name": (rec.get("nameSource") == "user" and rec.get("name")) or get_session_name(sid, path),
            "transcript": path is not None,
            "state": state,
            "_exact": True,
        }

    # Build pid->pane_pid mapping: registry pid's parent should be pane_pid
    best = None
    for entry in registry:
        reg_pid = entry.get("pid")
        if not reg_pid:
            continue
        try:
            reg_pid = int(reg_pid)
        except (ValueError, TypeError):
            continue
        # Usually claude runs under the pane's shell (parent == pane_pid); when tmux
        # started claude directly, the claude process is the pane process itself.
        if reg_pid == pane_pid or get_ppid(reg_pid) == pane_pid:
            started = entry.get("started", "")
            if best is None or started > best.get("started", ""):
                best = entry

    if best:
        sid = best.get("sessionId", "")
        transcript_path = find_transcript(sid)
        name = get_session_name(sid, transcript_path)
        state = get_session_state(sid, pane_id)
        return {
            "sessionId": sid,
            "name": name,
            "transcript": transcript_path is not None,
            "state": state,
            "_exact": True,
        }

    # Fallback: check if pane runs a claude process
    if not cpid:
        return None  # Not a Claude pane at all

    path = find_claude_transcript_for_process(cpid)
    if path:
        sid = os.path.basename(path)[:-len(".jsonl")]
        SESSION_FILES[sid] = path
        return {
            "sessionId": sid,
            "name": get_session_name(sid, path),
            "transcript": True,
            "state": get_session_state(sid, pane_id),
            "_pid": cpid,
        }

    # Try to find transcript by cwd match
    transcript_path, sid = find_transcript_by_cwd(pane_cwd)
    name = get_session_name(sid, transcript_path) if sid else None
    state = get_session_state(sid, pane_id)  # no sid: from the screen (a fresh Claude, a trust prompt)
    return {
        "sessionId": sid,
        "name": name,
        "transcript": transcript_path is not None,
        "state": state,
        "_pid": cpid,
    }


def claude_config_dir(pid):
    """A claude process's own config dir, readable from here: $CLAUDE_CONFIG_DIR, else $HOME/.claude.
    A sandbox (sbx) gives Claude its own HOME, so its files aren't under this user's ~/.claude."""
    env = proc_env(pid, ("CLAUDE_CONFIG_DIR", "HOME"))
    config = env.get("CLAUDE_CONFIG_DIR") or (os.path.join(env["HOME"], ".claude") if env.get("HOME") else None)
    return proc_view(pid, config)


def _read_json(path):
    """The JSON in `path`, or None if it can't be read or parsed."""
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _other_pid_ns(pid):
    """Whether process `pid` lives in another pid namespace than this helper (an sbx sandbox)."""
    try:
        return os.readlink(f"/proc/{pid}/ns/pid") != os.readlink("/proc/self/ns/pid")
    except OSError:
        return False


def claude_session_record(pid):
    """Claude Code's own record of a running claude process, <config dir>/sessions/<pid>.json (2.1.332:
    pid, sessionId, cwd, procStart, status, …), plus `_path`: its transcript if that exists yet.
    sessionId is the session the process is in now: it changes at once on /clear, and --resume <id>
    starts with that id. Only a record whose procStart matches the process (its start in clock ticks,
    /proc/<pid>/stat field 22) counts, so a dead process's leftover file for a reused pid doesn't.
    A Claude in a pid-namespaced sandbox (sbx) files the record under its own, inner pid: for a process
    in another pid namespace with no <pid>.json, the one record in its config dir whose procStart
    matches counts. None without one (older Claude)."""
    config = claude_config_dir(pid)
    if not config:
        return None
    try:
        with open(f"/proc/{pid}/stat") as f:
            ticks = f.read().rsplit(")", 1)[1].split()[19]
    except (OSError, ValueError, IndexError):
        return None
    rec = _read_json(os.path.join(config, "sessions", f"{pid}.json"))
    if rec is None and _other_pid_ns(pid):
        found = [r for r in (_read_json(p) for p in glob.glob(os.path.join(glob.escape(config), "sessions", "*.json")))
                 if isinstance(r, dict) and str(r.get("procStart")) == ticks]
        rec = found[0] if len(found) == 1 else None
    sid = rec.get("sessionId") if isinstance(rec, dict) else None
    if not isinstance(sid, str) or not re.fullmatch(r"[0-9A-Za-z-]{8,64}", sid) or str(rec.get("procStart")) != ticks:
        return None
    projects = os.path.join(config, "projects")
    cwd = rec.get("cwd") if isinstance(rec.get("cwd"), str) else ""
    path = os.path.join(projects, re.sub(r"[^A-Za-z0-9]", "-", cwd), f"{sid}.jsonl")
    if not os.path.isfile(path):  # Claude shortens a very long folder name
        path = next(iter(glob.glob(os.path.join(glob.escape(projects), "*", f"{sid}.jsonl"))), None)
    return dict(rec, _path=path)


def find_claude_transcript_for_process(pid):
    """The transcript a running claude process writes: the newest file in
    <config dir>/projects/<cwd with non-alphanumerics as ->/ written since the process started."""
    config = claude_config_dir(pid)
    try:
        cwd = os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return None
    if not config:
        return None
    d = os.path.join(config, "projects", re.sub(r"[^A-Za-z0-9]", "-", cwd))
    return newest_since(glob.glob(os.path.join(glob.escape(d), "*.jsonl")), _proc_start_time(pid) or 0)


_first_cwd = {}  # transcript path -> (inode, size when read, first cwd or None)


def _transcript_first_cwd(path, st):
    """The `cwd` of a transcript's first line that has one. Cached: once found it never changes (the
    file is append-only), and a file that has none yet is re-read only after it grows."""
    hit = _first_cwd.get(path)
    if hit and hit[0] == st.st_ino and (hit[2] is not None or hit[1] == st.st_size):
        return hit[2]
    found = None
    try:
        with open(path, "rb") as f:
            for line in f:
                if b'"cwd"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if isinstance(obj, dict) and obj.get("cwd"):
                    found = obj["cwd"]
                    break
    except OSError:
        return None
    _first_cwd[path] = (st.st_ino, st.st_size, found)
    return found


def find_transcript_by_cwd(cwd):
    """Fallback: find the most recently modified transcript whose first cwd matches.
    Returns (path, sessionId) or (None, None).

    Runs every 5 s for each Claude pane with no other match, over every transcript: each file's
    first cwd is read once (see _transcript_first_cwd), then only stat() is paid.
    """
    projects_dir = os.path.join(CLAUDE_DIR, "projects")
    if not os.path.isdir(projects_dir):
        return None, None

    best_path, best_mtime = None, 0
    paths = glob.glob(os.path.join(projects_dir, "*", "*.jsonl"))
    for path in paths:
        try:
            st = os.stat(path)
        except OSError:
            continue
        if st.st_mtime <= best_mtime:
            continue
        if _transcript_first_cwd(path, st) == cwd:
            best_path, best_mtime = path, st.st_mtime
    if len(_first_cwd) > len(paths) + 100:  # forget deleted transcripts
        live = set(paths)
        # list(): another thread (the request thread's list op vs the poll loop's refresh) may add
        # entries meanwhile, and iterating the dict itself would raise "changed size during iteration".
        for k in [k for k in list(_first_cwd) if k not in live]:
            _first_cwd.pop(k, None)
    if best_path is None:
        return None, None
    base = os.path.basename(best_path)
    return best_path, base.rsplit(".", 1)[0] if "." in base else base


_name_cache = {}  # transcript path -> (bytes scanned, name)
NAME_WORDS = (b'-title"', b'"agent-name"', b'"session_info"')  # in every title line: its type
NAME_CHUNK = 128 * 1024  # bigger is slower: each read then maps fresh memory
NAME_SAVE = 1024 * 1024  # a scan of this many bytes is worth keeping for the next helper
_names_saved = None  # NAMES_FILE as read once: path -> [inode, bytes scanned, check, name]


def _name_check(f, scanned):
    """A digest of the last bytes before `scanned`: the same in a file that only grew since."""
    f.seek(max(0, scanned - 1024))
    return hashlib.md5(f.read(min(scanned, 1024))).hexdigest()


def _read_names():
    saved = _read_json(NAMES_FILE)
    return saved if isinstance(saved, dict) else {}


def _saved_name(path, f):
    """(bytes scanned, name) an earlier helper kept for the open transcript `f`, if it is still that file."""
    global _names_saved
    if _names_saved is None:
        _names_saved = _read_names()
    try:
        ino, scanned, check, name = _names_saved[path]
        st = os.fstat(f.fileno())
        if ino == st.st_ino and scanned <= st.st_size and check == _name_check(f, scanned):
            return scanned, tuple(name) if name else None
    except (KeyError, TypeError, ValueError):
        pass
    return 0, None


def _save_name(path, f, scanned, name):
    """Keep a scan's result in NAMES_FILE. Not for a path in /proc (a sandbox's view): it means nothing
    once that process is gone."""
    if path.startswith("/proc/"):
        return
    names = _read_names()  # again: another helper may have saved since
    names.pop(path, None)
    names[path] = [os.fstat(f.fileno()).st_ino, scanned, _name_check(f, scanned), name]
    tmp = f"{NAMES_FILE}.{os.getpid()}.{threading.get_ident()}"
    try:
        os.makedirs(os.path.dirname(NAMES_FILE), exist_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
            json.dump(dict(list(names.items())[-300:]), out)
        os.replace(tmp, NAMES_FILE)
    except OSError as e:  # the next helper scans the file again
        log(f"names file: {e}")


def _apply_title(obj, name):
    """Title precedence: custom-title > agent-name > ai-title (latest of each kind wins)."""
    t = obj.get("type")
    if t == "custom-title" and obj.get("customTitle"):
        return ("custom", obj["customTitle"])
    if t == "session_info" and obj.get("name"):  # pi: /name
        return ("custom", obj["name"])
    if t == "agent-name" and obj.get("agentName") and (name is None or name[0] != "custom"):
        return ("agent", obj["agentName"])
    if t == "ai-title" and obj.get("aiTitle") and (name is None or name[0] == "ai"):
        return ("ai", obj["aiTitle"])
    return name


def get_session_name(session_id, transcript_path):
    """Get the display name for a session from transcript title lines.

    The first call scans the whole file, or what was appended since an earlier helper's scan
    (NAMES_FILE); later calls only read complete lines appended since. Read in chunks, so a transcript
    of tens of MB is never held in memory at once.
    """
    if not transcript_path or not os.path.isfile(transcript_path):
        return None
    cached = _name_cache.get(transcript_path)
    scanned, name = cached or (0, None)
    try:
        size = os.path.getsize(transcript_path)
        if size < scanned:  # file was replaced/truncated
            scanned, name = 0, None
        if size > scanned:
            with open(transcript_path, "rb") as f:
                if cached is None:
                    scanned, name = _saved_name(transcript_path, f)
                start = scanned
                f.seek(scanned)
                rest = []  # the line being read, when it is longer than a chunk
                while chunk := f.read(NAME_CHUNK):
                    lines, nl, tail = chunk.rpartition(b"\n")
                    if not nl:
                        rest.append(chunk)
                        continue
                    buf = b"".join(rest) + lines + nl
                    rest = [tail]  # a partial last line (being written) is read again next time
                    scanned += len(buf)
                    found = set()  # where the lines that may set a title start
                    for word in NAME_WORDS:
                        at = buf.find(word)
                        while at >= 0:
                            found.add(buf.rfind(b"\n", 0, at) + 1)
                            at = buf.find(word, buf.index(b"\n", at))
                    for at in sorted(found):
                        try:
                            obj = json.loads(buf[at:buf.index(b"\n", at)])
                        except ValueError:
                            continue
                        if isinstance(obj, dict):
                            name = _apply_title(obj, name)
                if scanned - start >= NAME_SAVE:
                    _save_name(transcript_path, f, scanned, name)
    except OSError:
        pass
    _name_cache[transcript_path] = (scanned, name)
    return name[1] if name else None


# ---------------------------------------------------------------------------
# Session state
# ---------------------------------------------------------------------------

def get_session_state(session_id, pane_id, harness="claude"):
    """Determine a Claude (or pi) session's state. Returns working/idle/waiting/unknown."""
    # Try hook state file first (Claude only)
    if session_id and harness == "claude":
        state_file = os.path.join(STATE_DIR, f"{session_id}.json")
        if os.path.isfile(state_file):
            try:
                with open(state_file) as f:
                    data = json.load(f)
                event = data.get("event", "")
                file_t = data.get("t", 0)
                # If the state file is recent (less than 60s old), trust it
                if time.time() - file_t < 60:
                    if event in ("UserPromptSubmit", "PreToolUse"):
                        return "working"
                    elif event == "Stop":
                        return "idle"
                    elif event == "Notification":
                        # Claude sends Notification for a question or permission dialog, and also when a
                        # session has merely sat idle for a while. Only the visible input box means idle;
                        # a dialog the screen parser doesn't recognise hides that box ("unknown"), and
                        # the hook's word wins then: waiting.
                        screen = get_state_from_screen(pane_id, harness)
                        return "idle" if screen == "idle" else "waiting"
            except (OSError, json.JSONDecodeError, TypeError):
                pass

    if harness == "codex":
        # Codex hides its "Working" row while it streams a reply, so the screen alone says idle then:
        # a turn its session file shows open is working (not under a menu, known or not: "waiting", "unknown").
        screen = get_state_from_screen(pane_id, harness)
        path = find_transcript(session_id) if session_id else None
        return "working" if screen == "idle" and path and codex_turn_open(path) else screen

    # Screen fallback
    return get_state_from_screen(pane_id, harness)


CODEX_TURN_QUIET = 120  # s: an open turn in a file untouched this long is a dead process's
_codex_turns = {}  # path -> (bytes read: the start of the first incomplete line, turn open)


def codex_turn_open(path):
    """Whether a Codex rollout's last turn is still running: its newest turn record is task_started,
    not task_complete / turn_aborted or the turn's final answer (an AgentMessage with phase
    final_answer: Codex writes task_complete about 0.2 s after it, while the chat already shows the
    reply, so the live block showed it twice), and the file changed in the last CODEX_TURN_QUIET s. Each call
    reads only the lines added since the last one (the whole file the first time, or after it shrank),
    so a turn that writes megabytes (a pasted image, big tool output) is still seen as open."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    if time.time() - st.st_mtime > CODEX_TURN_QUIET:
        return False
    done, is_open = _codex_turns.get(path, (0, False))
    if st.st_size < done:
        done, is_open = 0, False
    try:
        with open(path, "rb") as f:
            f.seek(done)
            for line in f:
                if not line.endswith(b"\n"):
                    break  # being written: read it next time
                done += len(line)
                if b'"type":"task_started"' in line:
                    is_open = True
                elif b'"type":"task_complete"' in line or b'"type":"turn_aborted"' in line \
                        or b'"phase":"final_answer"' in line:
                    is_open = False
    except OSError:
        return False
    if len(_codex_turns) > 200:
        _codex_turns.clear()
    _codex_turns[path] = (done, is_open)
    return is_open


def get_state_from_screen(pane_id, harness="claude"):
    """Detect Claude's (or pi's) state by looking at the pane's screen content."""
    if not pane_id:
        return "unknown"
    try:
        text = tmux_run("capture-pane", "-p", "-t", pane_id)
    except RuntimeError:
        return "unknown"

    return classify_screen_state(text, harness)


# Claude Code 2.1's spinner line: "<glyph> <Verb>… (12s · ↓ 93 tokens · …)". A finished turn
# leaves "✻ Brewed for 6s · done 7:52 PM" instead (no ellipsis), which must not match.
WORKING_RE = re.compile(r"^\s*\S\s+\S[^()]*…\s*\(\d+[smh]")
OPTION_RE = re.compile(r"^(\s{0,4})([❯›]\s+)?(\d+)\.\s+(.*)$")  # ❯ Claude's cursor, › Codex's


def _normalize_screen(text):
    return [line.replace("\u00a0", " ").rstrip() for line in text.splitlines()]


def _is_rule(s, ch="─"):
    """A full-width rule: starts with three rule chars and ends with one."""
    return bool(s) and s.startswith(ch * 3) and s.endswith(ch)


# Claude's input box when its text is taller than it: "─── ↑ 137 more ───" / "─── ↓ 33 more ───" as its rules
INPUT_MORE_RE = re.compile(r"^─+ [↑↓] (\d+) more ─+$")
INPUT_LABEL_RE = re.compile(r"\[(?:Pasted text|Image) #\d+[^\]\n]*\]")  # what Claude shows for a long paste, an image


def _input_box(lines, glyph="❯"):
    """The agent's input box, the lowest on screen: a ─ rule, a row starting with `glyph` (Claude's ❯,
    Codex's ›; the glyph alone when empty), the rows its text goes on to (indented 2, or blank), a ─
    rule. Returns (first text row, last text row), else None. `lines` as _normalize_screen gives them."""
    for i in range(len(lines) - 2, 0, -1):
        if _is_rule(lines[i - 1]) and (lines[i] == glyph or lines[i].startswith(glyph + " ") or (
                glyph == "❯" and (lines[i] == "!" or lines[i].startswith("! "))) or (  # Claude's shell mode
                glyph == "❯" and "↑" in lines[i - 1] and INPUT_MORE_RE.match(lines[i - 1]) and lines[i][:2] in ("", "  "))):
            j = i + 1
            while j < len(lines) and (not lines[j] or lines[j].startswith("  ")):
                j += 1
            if j < len(lines) and _is_rule(lines[j]):
                return i, j - 1
    return None


def _input_box_below(lines, end):
    """Claude's input box (see _input_box) somewhere below row `end`."""
    return _input_box(lines[end + 1:]) is not None


# Listed under the box: a background agent "  ● Agent(…)  in progress…", a running task "  ● [13:34:28] <command> running"
AGY_AGENT_ROW_RE = re.compile(r"^  ● (?:[^\s(]+\(|\[\d\d:\d\d:\d\d\] )")


def _agy_footer_only(rows):
    """Whether `rows`, those under agy's input box or a menu's hint, are just its footer (at most 3 rows) and
    its running background agents (any number, between rules). A dialog has 4 at least: title, 2 options, hint."""
    return len([r for r in rows if r and not _is_rule(r) and not AGY_AGENT_ROW_RE.match(r)]) <= 3


def _agent_box(lines, harness):
    """_input_box for Claude, Codex or agy. agy leaves its box above a menu it draws below: with more than
    its footer under it, it isn't in use, unless that is the slash list ("tab Complete")."""
    box = _input_box(lines, INPUT_GLYPH[harness])
    if box and harness == "agy":
        under = lines[box[1] + 2:]
        if not _agy_footer_only(under) and not any("tab Complete" in l for l in under):
            return None
    return box


CODEX_FOOTER_RE = re.compile(r"^  \S.* · [~/]")  # "  GPT-6-Astra low · /home/user/project · …", under the composer


def _codex_composer(lines):
    """Codex's composer: (first row, last row), or None. Between ─ rules, or (a terminal whose background it
    knows) a shaded block without them: the lowest "› " row, over the "<model> · <folder>" footer. With
    neither it may be a menu's highlighted row."""
    box = _agent_box(lines, "codex")
    if box:
        return box
    i = next((i for i in range(len(lines) - 1, -1, -1) if lines[i] == "›" or lines[i].startswith("› ")), None)
    if i is None or not (lines[i] in ("›", "› Ask Codex to do anything") or any(map(CODEX_FOOTER_RE.match, lines[i + 1:]))):
        return None
    end = i
    for j in range(i + 1, len(lines)):
        if lines[j].startswith("  ") and not CODEX_FOOTER_RE.match(lines[j]):
            end = j
        elif lines[j]:  # a blank row can be in the text; those after it aren't
            break
    return i, end


def _composer(lines, harness):
    """The rows of the agent's input box (first, last), or None."""
    return _codex_composer(lines) if harness == "codex" else _agent_box(lines, harness)


def _pi_editor(lines):
    """Whether pi's editor shows: the rows between the lowest two rules (its busy line is drawn in the upper
    one). A selector takes its place between the same rules, but starts with a blank row over its title."""
    rules = [i for i, l in enumerate(lines) if _is_rule(l) or PI_STATUS_RE.match(l)][-2:]
    if len(rules) < 2:
        return False
    rows = lines[rules[0] + 1:rules[1]]
    return bool(rows) and (bool(rows[0]) or not any(rows))


def _shows_input(lines, harness):
    """Whether the input box we know of this agent is on screen."""
    if harness == "pi":
        return _pi_editor(lines)
    return _composer(lines, harness) is not None


INPUT_GLYPH = {"claude": "❯", "codex": "›", "agy": ">"}
INPUT_MARGIN = {"claude": 6, "codex": 6, "agy": 4}  # how much narrower than its rules the box's text is


# Dim, bright black, a grey of the 256-colour ramp, or an RGB with equal parts below white
GREY_RE = re.compile(r"\x1b\[(?:[013];)*(?:2|90|38;5;(?:8|23[6-9]|24\d|250)|38;2;([4-9]\d|1\d\d|2[01]\d);\1;\1)m")


def parse_input(text, harness):
    """What the agent's input line holds (Claude's input box, Codex's composer, agy's input box; `text`
    with its colour codes): "" when empty, None when no input box shows (a menu or dialog in its place)
    or for other agents. Rows the agent wrapped (the next row's first word wouldn't have fitted in the
    rule's width less INPUT_MARGIN) are joined with a space, others with a newline. A dimmed or grey
    first row is a placeholder (Codex's "Ask Codex to do anything", agy's "Auto mode: …"): empty. The
    lowest box counts: agy draws a rule over each of your messages too ("> …"), above its input box."""
    glyph = INPUT_GLYPH.get(harness)
    if not glyph:
        return None
    raw = text.split("\n")
    lines = [ANSI_RE.sub("", r).replace(" ", " ").rstrip() for r in raw]
    box = _composer(lines, harness)
    if box is None:
        return None
    first, last = box
    if harness == "agy" and re.match(r"(?:\x1b\[[0-9;]*m)*?\x1b\[(?:[0-9;]*;)?1[;m]", raw[first]):
        return None  # a bold "> ": agy's echo of your message (its input box isn't on screen)
    m = re.match(r"(?:\x1b\[[0-9;]*m)*" + glyph + r"(?:\x1b\[[0-9;]*m)*[  ]((?:\x1b\[[0-9;]*m)*)", raw[first])
    if m and GREY_RE.search(m.group(1)) or (harness == "codex" and lines[first] == "› Ask Codex to do anything"):
        return ""
    width = len(lines[first - 1]) if _is_rule(lines[first - 1]) else len(ANSI_RE.sub("", raw[first]))
    rows = [l[2:] for l in lines[first:last + 1]]
    out = rows[0]
    for prev, row in zip(rows, rows[1:]):
        word = row.split()[0] if row.strip() else ""
        out += (" " if word and prev and len(prev) + 1 + len(word) > width - INPUT_MARGIN[harness] else "\n") + row
    # Claude's shell mode ("! " typed first): what is sent there runs as a command, so the "!" counts as text
    return ("! " + out).rstrip() if harness == "claude" and lines[first].startswith("!") else out.rstrip()


def input_hidden(text):
    """(rows above, rows below) of Claude's input that its box doesn't show; (0, 0): all of it is on screen."""
    lines = _normalize_screen(ANSI_RE.sub("", text))
    box = _input_box(lines)
    return tuple(int(m[1]) if m else 0 for m in (INPUT_MORE_RE.match(lines[k]) for k in (box[0] - 1, box[1] + 1))) if box else (0, 0)


def whole_input(held, part, messages):
    """The message (of `messages`, the newest first) that Claude put back in its input line, when the line shows
    only some rows of it (`part`) or a "[Pasted text #1 +120 lines]" in its place; None if none fits."""
    flat = lambda t: re.sub(r"\s+", "", t)
    if "[Image #" in held:
        return None
    pieces = [flat(x) for x in INPUT_LABEL_RE.split(held)]
    lines = [int(n or 0) for n in re.findall(r"\[Pasted text #\d+(?: \+(\d+) lines)?\]", held)]
    for m in messages:
        f = flat(m)
        if part and len(pieces) == 1 and len(pieces[0]) >= 20 and pieces[0] in f:
            return m
        if not part and len(pieces) == 2 and lines and f.startswith(pieces[0]) and f.endswith(pieces[1]) and \
                m.strip().count("\n") - held.strip().count("\n") == lines[0]:
            return m
    return None


def _menu_replaced(lines, start, end, harness="claude"):
    """Whether the menu at rows start..end is only text: the agent's input box is below it (or holds it: a
    draft "1. …"), or a newer menu is (its cursor, an option 1, a ▔ dialog), even one no parser knows."""
    box = _codex_composer(lines) if harness == "codex" else _input_box(lines)
    if box and box[1] >= start:
        return True
    cursor = re.compile(r"^ {0,4}›(?: |$)") if harness == "codex" else LIST_CURSOR_RE  # col 0 "❯ ": a queued message
    return any(cursor.match(l) or _is_rule(l, "▔") or (m := OPTION_RE.match(l)) and m.group(3) == "1"
               for l in lines[end + 1:])


def _is_live_menu(lines, start, end, harness="claude"):
    """A menu the agent is showing now, not a numbered list in the conversation.

    Claude Code echoes your earlier messages with a "❯ " prefix (Codex with "› "), so a message that
    starts with "1." and continues with "2.", "3." looks like a menu. A live menu replaces the input
    box and ends with an Esc hint ("Esc to cancel", "esc back"); an echoed message has the input box
    below it, and no such hint. Or it sits in a dialog drawn under a "▔▔▔" rule (Claude's /rewind,
    whose confirmation ends at "4. Never mind" with no hint): the nearest rule above it is that one.
    """
    if _menu_replaced(lines, start, end, harness):
        return False
    if any(re.search(r"\besc\b", l, re.I) and "interrupt" not in l.lower() for l in lines[end + 1:end + 9]):
        return True
    return next((_is_rule(l, "▔") for l in reversed(lines[:end]) if _is_rule(l) or _is_rule(l, "▔")), False)


def _split_preview(lines):
    """Claude's AskUserQuestion with previews draws the highlighted option's preview as a box to the
    right of the options ("❯ 1. Apple      ┌────┐", "  2. Banana     │ text │", …, "└────┘", then
    "Notes: press n to add notes" under it); a tall one is cut by a "├─── ✂ ─── 2 lines hidden ───┤"
    row, kept in the preview as "✂ 2 lines hidden". A narrow pane wraps that row ("├─── ✂ ─── 21 lines",
    "hidden ┤") and the Notes row. Returns (lines with that column cut off and preview-only
    rows dropped, the preview's text lines: [] for "No preview available", the option row the box starts
    on). The lowest box counts. No box: (lines, None, None)."""
    for i, line in enumerate(lines):
        if not OPTION_RE.match(line) or "┌" not in line:
            continue
        col = line.index("┌")
        if line[:col].strip() == "" or not line[:col].endswith("  "):
            continue
        out, preview = lines[:i], []
        j = i
        while j < len(lines):
            l = lines[j]
            right = l[col:] if len(l) > col else ""
            inner = right.strip()
            framed = bool(inner) and "─" <= inner[0] <= "╿"  # a box-drawing row
            if not framed and not inner.endswith(("┤", "│")):  # nor a wrapped row ending at the frame
                break
            left = l[:col].rstrip()
            if inner.startswith("│"):
                preview.append(inner.strip("│").rstrip())
            elif inner.startswith(("├", "─")) or not framed:  # a tall preview's cut: "├─── ✂ ─── 2 lines hidden ───┤"
                text = _squash(re.sub("[├┤│─]", " ", inner))
                if inner.startswith("├") or not preview:
                    preview.append(" " + text)
                else:  # the wrapped rest of the row above
                    preview[-1] = (preview[-1] + " " + text).rstrip()
            if left.strip():
                out.append(left)
            j += 1
            if inner.startswith("└"):
                break
        rest = lines[j:]
        n = next((k for k, l in enumerate(rest) if l.strip().startswith("Notes: press n")), None)
        if n is not None:  # under the box or the options; its wrapped rows start at the box's column too
            e = n + 1
            while e < len(rest) and rest[e].strip() and not rest[e][:col].strip():
                e += 1
            del rest[n:e]
        while preview and not preview[-1].strip():
            preview.pop()
        preview = [p[1:] if p.startswith(" ") else p for p in preview]
        if [p.strip() for p in preview] == ["No preview available"]:
            preview = []
        below, lower, at = _split_preview(rest)
        return (out + below, preview, i) if lower is None else (out + below, lower, len(out) + at)
    return lines, None, None


ASK_TAIL_BYTES = 8 * 1024 * 1024


def ask_question_input(path):
    """The input of the newest AskUserQuestion tool call in a Claude transcript ({"questions": [...]}),
    from its last ASK_TAIL_BYTES, or None."""
    try:
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            f.seek(max(0, size - ASK_TAIL_BYTES))
            data = f.read()
    except OSError:
        return None
    at = data.rfind(b'"name":"AskUserQuestion"')
    if at < 0:
        return None
    start, end = data.rfind(b"\n", 0, at) + 1, data.find(b"\n", at)
    try:
        obj = json.loads(data[start:end if end >= 0 else len(data)])
    except ValueError:
        return None
    # The line is whatever the file holds: check every level's type, so a record of an unexpected
    # shape gives None rather than an exception in the screen poll.
    msg = obj.get("message") if isinstance(obj, dict) else None
    content = msg.get("content") if isinstance(msg, dict) else None
    for b in content if isinstance(content, list) else []:
        if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion":
            return b.get("input") if isinstance(b.get("input"), dict) else None
    return None


def _squash(t):
    return re.sub(r"\s+", " ", t or "").strip()


def enrich_prompt(prompt, ask):
    """Fill a screen-parsed menu from the AskUserQuestion call it shows: the full question, the options'
    descriptions the screen lacks, and the highlighted option's whole preview as markdown
    (`previewMarkdown`). The screen shows the preview clipped at the pane's right edge and rendered;
    the call has all of it. Matched by option labels
    (in order) and the question's start; no match leaves the prompt as it was."""
    if not prompt or not isinstance(ask, dict):
        return prompt
    # `ask` comes from the transcript as written: any level may have an unexpected type. Anything
    # that isn't the documented shape (questions list, question dicts with a string question, options
    # list of dicts with string labels) is skipped, never trusted.
    questions = ask.get("questions")
    if not isinstance(questions, list):
        return prompt
    labels = [o["label"] for o in prompt["options"]]
    for q in questions:
        if not isinstance(q, dict) or not isinstance(q.get("options"), list):
            continue
        opts = [o for o in q["options"] if isinstance(o, dict)]
        if not opts or not all(isinstance(o.get("label"), str) for o in opts):
            continue
        if [_squash(o["label"]) for o in opts] != [_squash(l) for l in labels[:len(opts)]]:
            continue
        qtext = q.get("question") if isinstance(q.get("question"), str) else ""
        if prompt["question"] and not _squash(qtext).startswith(_squash(prompt["question"])[:40]):
            continue
        out = dict(prompt, question=qtext or prompt["question"])
        # the preview layout draws no option descriptions: take them from the call where the screen has none
        desc = [o.get("description") for o in opts]
        out["options"] = [dict(o, description=desc[i]) if not o.get("description") and i < len(desc)
                          and isinstance(desc[i], str) and desc[i].strip() else o
                          for i, o in enumerate(prompt["options"])]
        sel = next((i for i, o in enumerate(prompt["options"]) if o.get("selected")), None)
        preview = opts[sel].get("preview") if sel is not None and sel < len(opts) else None
        out.pop("preview", None)
        if isinstance(preview, str) and preview.strip():
            out["preview"], out["previewMarkdown"] = preview, True
        return out
    return prompt


ASKQ_NAV_ROWS = 30
ASKQ_NAV_RE = re.compile(r"^←.*[☐☒✔].*→$")


def _askq_nav_row(lines, start):
    """The row of AskUserQuestion's arrow-framed tab row ("← ☒ A  ✔ Submit →") within ASKQ_NAV_ROWS rows
    above row `start`, else None."""
    return next((k for k in range(start - 1, max(-1, start - 1 - ASKQ_NAV_ROWS), -1)
                 if ASKQ_NAV_RE.match(lines[k].strip())), None)


def menu_id(question, detail, options):
    """prompt.id: names a menu by what it asks, whatever is highlighted. `detail`: every row of it, also those
    the card leaves out, or two long commands with the same end would share an id."""
    return hashlib.md5(json.dumps([question, detail, [o["label"] for o in options]]).encode()).hexdigest()[:16]


def parse_prompt(text, harness="claude"):
    """The menu `harness` shows on screen, or None (always, for a pane with no agent: harness None).

    Returns {"id", "question", "detail", "options": [{"key", "label", "selected"}]}. Each agent's own
    parsers only: text in the shape of another agent's menu is just text."""
    lines = _normalize_screen(text)
    if harness == "claude":
        menu = parse_numbered(lines, harness) or parse_claude_list(lines)
    elif harness == "codex":
        menu = parse_numbered(lines, harness) or parse_codex_backtrack(lines) or parse_codex_resume(lines) \
            or parse_codex_popup(lines)
    else:
        menu = parse_agy_menu(lines) if harness == "agy" else parse_pi_menu(lines) if harness == "pi" else None
    if menu:
        menu.setdefault("id", menu_id(menu["question"], menu["detail"], menu["options"]))
    return menu


def _arrows(n):
    """The keys that pick the option n rows below the highlighted one (above, for n < 0)."""
    return ["Down"] * n + ["Up"] * -n + ["Enter"]


def parse_numbered(lines, harness):
    """Find a numbered menu (permission dialog etc.) of Claude or Codex on screen.

    A menu needs ≥2 consecutive numbered options with one marked by the agent's cursor (❯, Codex's ›); that
    marker is what separates it from an ordinary numbered list in its output. Uses the lowest menu on screen.
    """
    glyph = INPUT_GLYPH[harness]
    lines, preview, box_row = _split_preview(lines) if harness == "claude" else (lines, None, None)
    blocks, cur = [], None
    for i, line in enumerate(lines):
        m = OPTION_RE.match(line)
        if m and (cur is None or int(m.group(3)) == int(cur["options"][-1]["key"]) + 1):
            if cur is None:
                cur = {"start": i, "options": []}
            cur["options"].append({"key": m.group(3), "label": m.group(4).strip(),
                                   "selected": glyph in (m.group(2) or ""), "more": []})
            cur["end"] = i
        elif cur is not None and line.startswith(" " * 5) and line.strip():
            cur["options"][-1]["more"].append(line.strip())  # wrapped label, or AskUserQuestion's description
            cur["end"] = i
        else:
            if cur is not None:
                blocks.append(cur)
            cur = None
            if m:  # a "1." that doesn't continue the previous list starts a new one
                cur = {"start": i, "end": i, "options": [{"key": m.group(3), "label": m.group(4).strip(),
                                                          "selected": glyph in (m.group(2) or ""), "more": []}]}
    if cur is not None:
        blocks.append(cur)
    def askq(b):
        """Claude's AskUserQuestion: a preview box beside the options, or its "☐ header" tab row just
        above the question. A tall one can push its bottom rows ("Chat about this", the Esc hint) off
        the pane, so this layout with no input box below counts as live without the hint.

        Claude-style menus only (Codex's `›` cursor never draws this), and the tab row must sit within
        4 rows above the question's first row: a ☐/✔ todo or plan list higher up, over an echoed
        numbered message, is not a question. With several questions the tab row is framed by arrows
        ("← ☒ A  ☐ B  ✔ Submit →"), which no todo list draws: that one counts up to ASKQ_NAV_ROWS rows
        above, since the last step ("Review your answers", then Submit/Cancel) lists the answers
        between it and the options."""
        if harness == "codex":
            return False
        q = b["start"] - 1
        while q >= 0 and not lines[q].strip():
            q -= 1
        while q > 0 and lines[q].lstrip().startswith("│") and lines[q - 1].lstrip().startswith("│"):
            q -= 1  # a long question wraps onto several "│" rows: start from its first
        above = [l.strip() for l in lines[max(0, q - 4):max(0, q)]]
        return b["start"] == box_row or any(l.startswith(("☐", "☒", "✔")) for l in above) or \
            _askq_nav_row(lines, b["start"]) is not None
    blocks = [b for b in blocks if len(b["options"]) >= 2 and any(o["selected"] for o in b["options"])
              and (_is_live_menu(lines, b["start"], b["end"], harness)
                   or (askq(b) and not _menu_replaced(lines, b["start"], b["end"])))]
    if not blocks:
        return None
    b = blocks[-1]
    is_askq, boxed = askq(b), b["start"] == box_row  # a box beside some other numbered line is not this menu's
    for o in b["options"]:
        more = " ".join(o.pop("more"))
        if more and is_askq:  # AskUserQuestion draws each option's description under its label
            o["description"] = more
        elif more:  # wrapped option text
            o["label"] += " " + more
        if boxed:  # with previews a digit only moves the highlight: Enter picks it
            o["keys"] = [o["key"], "Enter"]
    # Codex marks the highlighted option with "›" and may not take a bare digit: pick by arrows + Enter.
    c = next(i for i, o in enumerate(b["options"]) if o["selected"])
    if harness == "codex":
        for i, o in enumerate(b["options"]):
            o["keys"] = _arrows(i - c)
            o["label"] = re.sub(r"\s{2,}", " — ", o["label"])
    else:  # Claude pads its columns ("Opus 5.5 ✔             For complex work…"): one separator wraps better
        for i, o in enumerate(b["options"]):
            o["label"] = re.sub(r"\s{2,}", " · ", o["label"])
            if len(o["key"]) > 1:  # typed, "10" is a 1 and then a 0
                o["keys"] = _arrows(i - c)

    # Question: first non-empty, non-rule line above the options. Detail: the lines between
    # the dialog's top rule and the question, minus dashed rules and tips.
    # `full`: all of the detail's rows, for the id.
    question, detail, j = "", [], b["start"] - 1
    while j >= 0 and not lines[j].strip():
        j -= 1
    if harness == "codex":
        # Codex dialogs have no top rule: their rows are indented, the conversation's start at column 0
        # ("• …", "› …") or are its "Worked for …" row. Question: the dialog's top row; detail: the rest
        # (up to 12 rows).
        # Two blank rows in a row are the gap above the dialog (one separates its own parts).
        rows, blanks = [], 0
        while j >= 0 and len(rows) < 30 and (not lines[j] or lines[j][0] == " ") and not re.match(r"\s*Worked for \d", lines[j]):
            if lines[j].strip():
                rows.insert(0, lines[j].strip())
                blanks = 0
            else:
                blanks += 1
                if blanks == 2:
                    break
            j -= 1
        # The command ("$ touch …", with its wrapped rows to the end) goes first: three detail rows
        # show on the card, and Environment/Reason would fill them.
        body = rows[1:]
        k = next((i for i, r in enumerate(body) if r.startswith("$ ")), 0)
        question, full = (rows[0], body[k:] + body[:k]) if rows else ("", [])
        detail = full[:12]
    elif j >= 0 and lines[j].lstrip().startswith("│"):
        # A long AskUserQuestion question wraps onto several rows, each drawn with a "│" bar.
        rows = []
        while j >= 0 and lines[j].lstrip().startswith("│"):
            rows.insert(0, lines[j].lstrip()[1:].strip())
            j -= 1
        question = " ".join(r for r in rows if r)
    elif j >= 0 and not _is_rule(lines[j].strip()) and not _is_rule(lines[j].strip(), "╌"):
        question = lines[j].strip()
        j -= 1
    while harness != "codex" and j >= 0 and not _is_rule(lines[j]) and not _is_rule(lines[j], "▔"):
        t = lines[j].strip()
        if t and not _is_rule(t, "╌") and not t.startswith("Tip:"):
            detail.insert(0, t)
        j -= 1
    if harness != "codex":
        full, detail = detail, detail[-8:]
    # A dialog under a ▔ rule whose row over the options is no question (/rewind's confirmation: "The
    # code will be unchanged."): the question is its title, the first row under the rule; the detail
    # the rows after it.
    top = next((k for k in range(b["start"] - 1, -1, -1) if _is_rule(lines[k]) or _is_rule(lines[k], "▔")), None)
    if harness != "codex" and top is not None and _is_rule(lines[top], "▔") and not question.endswith("?"):
        rows = [t for t in (l.strip() for l in lines[top + 1:b["start"]])
                if t and not _is_rule(t, "╌") and not t.startswith("Tip:")]
        if rows:
            question, full, detail = rows[0], rows[1:], rows[1:9]
    nav = None if harness == "codex" else _askq_nav_row(lines, b["start"])
    review = next((k for k in range(b["start"] - 1, nav, -1) if lines[k].strip() == "Review your answers"),
                  None) if nav is not None else None
    if review is not None:  # AskUserQuestion's last step: the answers above Submit / Cancel
        question = "Review your answers"
        full = detail = [r.strip().lstrip("│").strip() for r in lines[review + 1:b["start"]] if r.strip().lstrip("│").strip()]
    menu = {"id": menu_id(question, "\n".join(full), b["options"]), "question": question, "detail": "\n".join(detail),
            "options": b["options"]}
    if preview and boxed:
        menu["preview"] = "\n".join(preview)  # the highlighted option's preview (it follows ↑/↓)
    after = lines[b["end"] + 1:b["end"] + 9]
    if harness == "codex":
        # 0.179's /model: a "↓" row under a list that goes on below, and "enter select · esc back"
        if after and after[0].strip() in ("↓", "↑"):
            menu["detail"] = "\n".join(filter(None, [menu["detail"], f"{after[0].strip()} more in the screen view"]))
        if any("esc back" in l for l in after[:4]):
            menu["options"].append({"key": "Esc", "label": "Back", "selected": False, "keys": ["Escape"]})
        return menu
    # /rewind's confirmation warns under its options ("⚠ Restored files go back whole, …"): to the detail
    warn = next((k for k, l in enumerate(after[:3]) if l.strip().startswith("⚠")), None)
    if warn is not None:
        rows = []
        for l in after[warn:]:
            if not l.strip() or re.search(r"\besc\b", l, re.I):
                break
            rows.append(l.strip())
        menu["detail"] = "\n".join(filter(None, [menu["detail"], " ".join(rows)]))
    # to the end: the note Claude adds at Max effort pushes the hint row down, and its rows stay (blank) after
    return model_picker(menu, lines[b["end"] + 1:])


def parse_codex_backtrack(lines):
    """Codex's rewind (Esc Esc with an empty composer, codex-cli 0.179) is a mode, not a menu: your last
    message is highlighted and the footer reads "Browsing transcript · ↑↓/jk scroll · ←→/hl prompts ·
    ^t details · ↵ rewind · esc back". Its card picks with h and l (never ←: once the mode ends, ← on an
    empty composer opens the agents list), Enter rewinds, Esc leaves it."""
    if not any(l.lstrip().startswith("Browsing transcript · ") for l in [l for l in lines if l.strip()][-3:]):
        return None
    return {"question": "Rewind to a message",
            "detail": "Enter puts the highlighted message back in Codex's composer to edit; what came after it is dropped.",
            "options": [{"key": "⏎", "label": "Rewind to the highlighted message", "selected": True, "keys": ["Enter"]},
                        {"key": "h", "label": "Earlier message", "selected": False, "keys": ["h"]},
                        {"key": "l", "label": "Later message", "selected": False, "keys": ["l"]},
                        {"key": "Esc", "label": "Cancel", "selected": False, "keys": ["Escape"]}]}


def codex_backtrack_pick(text):
    """The message Codex's rewind mode highlights, from its screen with colour codes (`capture-pane -e`):
    the text it draws in reverse video ("› " + ESC[0;7m + the message), its rows joined. tmux sets an
    attribute once and carries it over the rows after it, so the state is followed across rows. None
    when it's off screen."""
    rev, out = False, []
    for row in text.split("\n"):
        got = []
        for part in re.split(r"(\x1b\[[0-9;:]*m)", row):
            m = SGR_RE.fullmatch(part)
            if not m:
                if rev:
                    got.append(part)
                continue
            ps, k = (m.group(1) or "0").split(";"), 0
            while k < len(ps):
                p = ps[k]
                if p in ("", "0", "27"):
                    rev = False
                elif p == "7":
                    rev = True
                elif p in ("38", "48", "58"):  # a colour: 5;n or 2;r;g;b follow
                    k += 2 if k + 1 < len(ps) and ps[k + 1] == "5" else 4
                k += 1
        t = ANSI_RE.sub("", "".join(got)).replace(" ", " ").strip()
        if t:
            out.append(t)
    return " ".join(out) or None


CODEX_RESUME_ROW_RE = re.compile(r"^  (› |  )(\S.*)$")


def parse_codex_resume(lines):
    """Codex's /resume picker (codex-cli 0.179): " Resume a previous session" at the top, a session per
    row ("  › 1s ago      Reply with charlie", the others indented 4) above a rule ending in its position
    ("──── 1 / 2 · 100% ─"), and an "enter resume … esc exit" footer. Options: each session (its last
    column the label, the others its description; arrows from the highlighted one, then Enter), then Esc."""
    rows = [l for l in lines if l.strip()]
    if not rows or rows[0].strip() != "Resume a previous session" or not any("enter resume" in l for l in rows[-3:]):
        return None
    end = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].startswith("───")), None)  # its rows end there
    if end is None:
        return None
    # a session has its age and title columns: a heading or a title's second row, one column, is no row to count
    items = [m for m in (CODEX_RESUME_ROW_RE.match(l) for l in lines[:end])
             if m and (m.group(1) == "› " or re.search(r"\S\s{2,}\S|^\d\S* ago$", m.group(2)))]
    sel = next((k for k, m in enumerate(items) if m.group(1) == "› "), None)
    if items and sel is None:  # the highlight is off screen: no way to count the arrows
        return None
    options = []
    for k, m in enumerate(items):
        cols = re.split(r"\s{2,}", m.group(2).strip())
        options.append({"key": "", "label": cols[-1], "selected": k == sel, "description": " · ".join(cols[:-1]),
                        "keys": _arrows(k - sel)})
    # the detail: "No sessions yet", a typed search, the position ("1 / 2 · 100%")
    detail = [l.strip() for l in lines[:end] if l.strip() and not CODEX_RESUME_ROW_RE.match(l) and not l.strip()
              .startswith(("Resume a previous session", "Filter:", "Type to search"))]
    question, at = "Resume a previous session", lines[end].strip("─ ")
    return {"id": menu_id(question, "\n".join(detail), options),  # without the position: it moves with the highlight
            "question": question, "detail": "\n".join(filter(None, detail + [at])),
            "options": options + [{"key": "Esc", "label": "Close", "selected": False, "keys": ["Escape"]}]}


CODEX_POPUP_ROW_RE = re.compile(r"^(› |  )(\S.*)$")


def parse_codex_popup(lines):
    """A Codex pop-up over its composer (codex-cli 0.179's start-up "Your 2026 Codex Recap"): a title, a
    blank row, its items ("› Watch now" highlighted, the others indented 2), a blank row and a hint row
    with "enter select" and "esc dismiss". Options: each item (arrows from the highlighted one, then
    Enter), then Esc."""
    h = next((i for i in range(len(lines) - 1, -1, -1)
              if "enter select" in lines[i] and "esc dismiss" in lines[i]), None)
    box = _codex_composer(lines)
    # live, its hint sits right on the composer (or its rule); text in the conversation has a blank row between
    if h is None or box is None or not (box[0] == h + 1 or box[0] == h + 2 and _is_rule(lines[h + 1])):
        return None
    end = h
    while end > 0 and not lines[end - 1].strip():
        end -= 1
    start = end
    while start > 0 and CODEX_POPUP_ROW_RE.match(lines[start - 1]):
        start -= 1
    items = [CODEX_POPUP_ROW_RE.match(l) for l in lines[start:end]]
    sel = next((k for k, m in enumerate(items) if m.group(1) == "› "), None)
    if sel is None:
        return None
    title = next((l.strip() for l in reversed(lines[:start]) if l.strip()), "")
    options = [{"key": "", "label": m.group(2).strip(), "selected": k == sel,
                "keys": _arrows(k - sel)} for k, m in enumerate(items)]
    return {"question": title, "detail": "", "options": options + [
        {"key": "Esc", "label": "Dismiss", "selected": False, "keys": ["Escape"]}]}


CLAUDE_EFFORT_RE = re.compile(r"^\s*\S\s+(\S.*?) effort(?: \(default\))?\s+←/→ to adjust$")


def model_picker(menu, rows):
    """Claude's /model (2.1.353) as a card that sets both the model and its effort before it closes: a model's
    digit picks it and closes the menu, so its option's keys only move the highlight there (none for the
    highlighted one); `effort` is the level, which ← and → move, and `apply` what ends it. Any other menu:
    as it was."""
    level = next((m[1] for m in map(CLAUDE_EFFORT_RE.match, rows) if m), None)
    if not level:
        return menu
    sel = next(i for i, o in enumerate(menu["options"]) if o["selected"])
    for i, o in enumerate(menu["options"]):
        o["keys"] = ["Down"] * (i - sel) if i > sel else ["Up"] * (sel - i)
    menu["effort"] = level
    menu["apply"] = [{"key": "⏎", "label": "Save as default", "selected": True, "keys": ["Enter"]}]
    if any("s to use this session only" in l for l in rows):
        menu["apply"].insert(0, {"key": "s", "label": "This session only", "selected": False, "keys": ["s"]})
    return menu


def with_effort(menu, rows):
    """agy's model menu's effort control, from the rows under its list: "Effort  ◂  ●━━◉──○──○  ▸" over a
    "low medium high xhigh" row (agy 1.6.1, ◉ the current level). The card gets the level first in its
    detail and two buttons, ← and →, which move it (no Enter: the menu stays open). No control: the menu
    as it was."""
    level = None
    for i, l in enumerate(rows):
        t = l.strip()
        if t.startswith("Effort") and "◂" in t and i + 1 < len(rows):
            marks, names = [c for c in t if c in "●◉○"], rows[i + 1].split()
            if "◉" in marks and len(names) == len(marks):
                level = names[marks.index("◉")]
        if level:
            break
    if not level:
        return menu
    menu["detail"] = "\n".join(filter(None, [f"Effort: {level}", menu["detail"]]))
    menu["options"] += [{"key": "←", "label": "Less effort", "selected": False, "keys": ["Left"]},
                        {"key": "→", "label": "More effort", "selected": False, "keys": ["Right"]}]
    return menu


LIST_CURSOR_RE = re.compile(r"^( {1,4})❯ (?=\S)")
LIST_MORE_RE = re.compile(r"^[↑↓] \d+ more$")  # a scrolled list's hint above or below its items


def parse_claude_list(lines):
    """Claude's unnumbered pickers (Claude Code 2.1.332): the trust prompt ("Accessing workspace:" over
    " ❯ No, exit" / "   Yes, I trust this folder"), /rewind's list of your messages and /resume's sessions. "❯ " at column
    1-4 marks the highlighted item and the others start 2 columns further in; echoed messages start at
    column 0, so they never match, and the list must be live (_is_live_menu). Items are single rows,
    unless blank rows separate them (/rewind): then an item's first row is its label and the rows right
    under it its description ("No code changes"). A long /rewind list scrolls: its "↑ 9 more" /
    "↓ 2 more" rows (LIST_MORE_RE) stand for the items off the list and go to the detail, never an
    option. Options get `keys`: the arrows from the highlighted item, then Enter. Question: the
    dialog's first row under its rule; detail: the rows after it."""
    c = next((i for i in range(len(lines) - 1, -1, -1) if LIST_CURSOR_RE.match(lines[i])), None)
    if c is None:
        return _empty_picker(lines)
    col = len(LIST_CURSOR_RE.match(lines[c]).group(1)) + 2

    def row(i):
        return 0 <= i < len(lines) and (i == c or (lines[i].startswith(" " * col) and lines[i][col:col + 1].strip()))

    def more(i):
        return bool(LIST_MORE_RE.match(lines[i].strip()))
    start = end = c
    while row(start - 1) or (row(start - 2) and not lines[start - 1].strip()):
        start -= 1 if row(start - 1) else 2
    # the "↓ 7 more" hint can sit two blank rows under the last item (the highlight mid-list)
    while row(end + 1) or (row(end + 2) and not lines[end + 1].strip()) or \
            (row(end + 3) and more(end + 3) and not (lines[end + 1] + lines[end + 2]).strip()):
        end += 1 if row(end + 1) else 2 if row(end + 2) else 3
    gaps = any(not lines[i].strip() for i in range(start, end + 1))
    if (gaps and c > start and lines[c - 1].strip() and not more(c - 1)) or not _is_live_menu(lines, start, end):
        return None  # the cursor inside a multi-row item: an unknown layout
    top = next((k for k in range(start - 1, -1, -1) if _is_rule(lines[k]) or _is_rule(lines[k], "▔")), None)

    def wrapped(i):  # the row's first word wouldn't have fitted on the row above: that label goes on here
        return top is not None and i not in (start, c) and \
            len(lines[i - 1]) + 1 + len(lines[i].split()[0]) > len(lines[top]) - 4
    items, hints = [], []
    for i in range(start, end + 1):
        if more(i):
            hints.append(lines[i].strip())
        elif not lines[i].strip():
            continue
        elif not gaps and wrapped(i) and items:
            items[-1][1] += " " + lines[i].strip()
        elif not gaps or i == start or not lines[i - 1].strip() or more(i - 1):
            items.append([i == c, lines[i][col:].strip()])
        else:
            items[-1].append(lines[i][col:].strip())
    if gaps:  # /resume heads its list with the folder's name, a row with no description; /rewind's (current) ends it
        items = [it for k, it in enumerate(items) if len(it) > 2 or it[0] or k == len(items) - 1]
    # One item is a list too in a dialog (under a ▔ rule): /resume with one other session in the folder
    if len(items) < (1 if top is not None and _is_rule(lines[top], "▔") else 2):
        return None
    sel = next(k for k, it in enumerate(items) if it[0])
    options = []
    for k, (selected, label, *desc) in enumerate(items):
        o = {"key": "", "label": label, "selected": selected, "keys": _arrows(k - sel)}
        if desc:
            o["description"] = " ".join(desc)
        options.append(o)
    above, j = [], start - 1
    while j >= 0 and not _is_rule(lines[j]) and not _is_rule(lines[j], "▔"):
        if lines[j].strip() and not lines[j].lstrip().startswith("⌕"):  # /resume's search box
            above.insert(0, lines[j].strip())
        j -= 1
    full, above = above, above[-8:]
    return {"id": menu_id("", "\n".join(full), options), "question": above[0] if above else "", "detail": "\n".join(above[1:] + hints), "options": options}


def _claude_dialog(lines):
    """The row of Claude's dialog (its ▔ rule) when nothing else is below it in place of the input box, else None."""
    top = max((i for i, l in enumerate(lines) if _is_rule(l, "▔")), default=None)
    return None if top is None or _input_box_below(lines, top) else top


def _empty_picker(lines):
    """A Claude picker with nothing to pick (Claude Code 2.1.353's /resume in a folder with no other
    session: "No sessions in this project yet" under its ⌕ search box, then "… · esc to close"): a card
    with one button, Esc, so it can be closed from the chat."""
    top = _claude_dialog(lines)
    rows = [l.strip() for l in lines[top + 1:] if l.strip()] if top is not None else []
    if not any(r.startswith("⌕") for r in rows) or not any(re.search(r"\besc to\b", r, re.I) for r in rows):
        return None
    body = [r for r in rows if not r.startswith("⌕") and not re.search(r"\besc to\b|\bctrl\+", r, re.I)]
    return {"question": body[0] if body else "", "detail": "\n".join(body[1:9]),
            "options": [{"key": "Esc", "label": "Close", "selected": False, "keys": ["Escape"]}]}


# Claude's rewind "Summarize from here" works inside its dialog: "✻ Summarizing…" over "esc to cancel"
DIALOG_BUSY_RE = re.compile(r"^\s*\S \S[^()]*…$")


def dialog_busy(lines):
    """Claude's busy row inside a dialog (DIALOG_BUSY_RE) without its glyph, else None."""
    top = _claude_dialog(lines)
    row = next((l for l in lines[top + 1:] if DIALOG_BUSY_RE.match(l)), None) if top is not None else None
    return row.strip().split(None, 1)[1] if row else None


AGY_BUSY_RE = re.compile(r"^[\u2800-\u28ff]\s{2}(\S.*)$")  # agy's braille spinner, 2 spaces, then its status
AGY_ITEM_RE = re.compile(r"^(?:> |  (?! ))(.*)$")
AGY_NUM_RE = re.compile(r"^(\d+)\.\s+(.*)$")
AGY_PAGE_RE = re.compile(r"^\[\d+-\d+ of \d+ items?\]$")  # a scrolled list's position, under its items


def parse_agy_menu(lines):
    """Find an agy menu on screen: an approval ("Run this command?" over "> 1. Yes, run command",
    "  2. …"), the trust prompt, /model, /rewind's picker (each message over its "    (5m ago)" row, the
    option's description, and a blank row; its "[8-12 of 12 items]" goes to the detail), /resume (the list starts under its "Type to search conversations..." box; the rows over that are its header). agy marks the highlighted item with "> " at column 0 (others
    are indented two spaces) and puts a hint row with "↑/↓ Navigate" under the list. Not the slash
    command list shown while you type (its hint has "tab Complete"), and not agy's echo of your
    messages ("> …", with no hint under them). A long numbered option wraps onto a row at column 0.
    Options carry `keys` (arrows from the highlighted one, then Enter). The question is the row just
    above the list, the detail the rows above that up to the rule (search boxes left out)."""
    hint = next((i for i in range(len(lines) - 1, -1, -1) if "↑/↓ Navigate" in lines[i]), None)
    if hint is None or "tab Complete" in lines[hint]:
        return None
    # agy draws inline: a menu you closed stays in its output, above its input box (">" between rules, a
    # few rows down once a draft wraps). A live one replaces that box or sits below it, with only a footer
    # under its hint: more than that is a newer dialog.
    if _input_box(lines[hint + 1:], ">") or not _agy_footer_only(lines[hint + 1:]):
        return None
    end = hint
    while end > 0 and not lines[end - 1].strip():
        end -= 1

    def num(i):  # a numbered row's number, else None
        m = AGY_NUM_RE.match(lines[i][2:]) if lines[i][:2] in ("> ", "  ") else None
        return int(m.group(1)) if m else None
    top = end
    while top > 0 and lines[top - 1].strip():
        top -= 1
    # a numbered row first: a command wrapped at its ">" starts a row like the cursor ("> now2.txt'")
    cur = next((i for i in range(end - 1, top - 1, -1) if lines[i].startswith("> ") and num(i)), None)
    if cur is None:
        cur = next((i for i in range(end - 1, max(-1, end - 40), -1) if lines[i].startswith("> ")), None)
    if cur is None:
        return None

    def search(t):  # /model's "Search:", /resume's "Type to search conversations...": the list starts under it
        return t == "Search:" or t.startswith("Type to search")

    def item(l):
        t = l.strip()
        return AGY_ITEM_RE.match(l) and t and not search(t) and "◂" not in l and t.strip("─") and not AGY_PAGE_RE.match(t)

    def sub(i):  # a spaced list's detail row under an item: "    (5m ago)"
        return 0 <= i < len(lines) and lines[i].startswith("    ") and lines[i].strip().strip("─")
    numbered = num(cur) is not None
    # /rewind's picker: each item a label row, a detail row under it, then a blank row
    spaced = sub(cur + 1) or (cur > 1 and not lines[cur - 1].strip() and sub(cur - 2))
    start = cur
    while numbered and num(start) > 1:  # up to option 1, past labels wrapped onto rows at column 0
        i = start - 1
        while i > 0 and num(i) is None and lines[i].strip() and not lines[i].startswith(" "):
            i -= 1
        if i < 0 or num(i) != num(start) - 1:
            break
        start = i
    while not numbered and start > 0 and (item(lines[start - 1])
                                          or spaced and (sub(start - 1) or not lines[start - 1].strip())):
        start -= 1
    rows = []  # [row index, label, detail rows]
    for i in range(start, end):
        l = lines[i]
        if item(l) and (not numbered or num(i)):
            if numbered and rows and num(i) != num(rows[-1][0]) + 1:
                return None  # another list begins: not one menu
            rows.append([i, l[2:].strip(), []])
        elif numbered and rows and l.strip() and not l.startswith(" "):
            rows[-1][1] += " " + l.strip()  # a wrapped label
        elif spaced and rows and sub(i):
            rows[-1][2].append(l.strip())  # a spaced item's detail: its description
        elif i > cur and not (spaced and not l.strip()):
            # under the list only its effort slider or page row, indented; else the live dialog is a newer one
            if any(r.strip() and (numbered or not r.startswith(" ")) for r in lines[i:end]):
                return None
            break
    if len(rows) < 2 or not numbered and not spaced and {1, 2} <= {num(i) for i, _, _ in rows}:  # numbered, its cursor unknown
        return None
    c = next((k for k, (i, _, _) in enumerate(rows) if i == cur), None)
    if c is None:  # the "> " row isn't a menu item (a slider row, a search box): no menu
        return None
    options = []
    for k, (_, label, desc) in enumerate(rows):
        m = AGY_NUM_RE.match(label) if numbered else None
        options.append({"key": m.group(1) if m else "", "label": re.sub(r"\s{2,}", " — ", m.group(2) if m else label),
                        "selected": k == c, "keys": _arrows(k - c)})
        if desc:
            options[-1]["description"] = " ".join(desc)
    above, j = [], start - 1
    while j >= 0 and not _is_rule(lines[j]):
        t = lines[j].strip()
        if t and not search(t) and t.strip("─"):
            above.insert(0, t)
        j -= 1
    mid = menu_id("", "\n".join(above), options)  # without the page and the effort: they change under the highlight
    above = above[-8:]
    page = [t for t in (l.strip() for l in lines[start:end]) if AGY_PAGE_RE.match(t)]  # "[8-12 of 12 items]"
    # A heading a blank row apart from the list is a title, maybe over a subtitle (1.6.1's Esc Esc picker:
    # "Rewind Conversation (chat only)" / "Workspace and artifact files are left untouched."): the title
    # is the question. Rows right on the list ("Run this command?") are the question themselves.
    titled = not lines[rows[0][0] - 1].strip()
    question = (above.pop(0) if titled else above.pop()) if above else ""
    return with_effort({"id": mid, "question": question, "detail": "\n".join(above + page), "options": options}, lines[cur:hint])


CLAUDE_QUEUED_RE = re.compile(r"^\s*⎿\s+Queued\b")


def claude_pending(plain):
    """Claude's queued messages as its screen shows them, top to bottom, only their first row: the
    "❯ <text>" blocks, a blank row between them, up from the "⎿  Queued · ctrl+x ctrl+s to send now" row,
    which only the last one has. A message just delivered can sit right above them and look the same, so
    the list may start with some that aren't queued."""
    end = next((i for i in range(len(plain) - 1, 0, -1) if CLAUDE_QUEUED_RE.match(plain[i])), None)
    out = []
    while end:
        top = end
        while top > 0 and plain[top - 1].strip():
            top -= 1
        if not plain[top].lstrip().startswith("❯"):
            break
        out.insert(0, plain[top].lstrip()[1:].strip())
        end = top - 1
    return out


AGY_QUEUED_RE = re.compile(r"^\s*▸ (.*) \(alt\+m to send immediately\)\s*$")


def agy_pending(plain):
    """agy's messages typed while it works, from its screen (plain rows): (first row, texts). agy
    draws each as "▸ <text> (alt+m to send immediately)" above its input box and writes it to the
    transcript only when it delivers it. (len(plain), []) when there are none."""
    idx = [i for i, r in enumerate(plain) if AGY_QUEUED_RE.match(r)]
    return (idx[0], [AGY_QUEUED_RE.match(plain[i]).group(1).strip() for i in idx]) if idx else (len(plain), [])


def agy_live_block(text, last_user):
    """While agy works, the part of its screen for the turn in progress, with colours: the rows
    below your last message's echo ("> <text>", _live_start) and its busy row ("⣾  Generating..."). agy writes a reply to its transcript only when
    the reply is complete. None when agy isn't busy or the block is empty."""
    return agy_live(text, last_user)[0]


def agy_live(text, last_user):
    """agy_live_block, and whether its start is anchored on your message's echo (_live_start)."""
    lines = text.split("\n")
    plain = [ANSI_RE.sub("", l).replace("\u00a0", " ").rstrip() for l in lines]
    busy = next((i for i in range(len(plain) - 1, -1, -1) if AGY_BUSY_RE.match(plain[i])), None)
    if busy is None:
        return None, False
    start, anchored = _live_start(plain, busy, last_user, "> ")
    while start < busy and not plain[start].strip():
        start += 1
    end = busy
    while end > start and not plain[end - 1].strip():
        end -= 1
    return (_sgr_at(lines, start) + "\n".join(lines[start:end]), anchored) if end > start else (None, False)


PI_PAGE_RE = re.compile(r"^\s*\(\d+/\d+\)$")


def parse_pi_menu(lines):
    """Find a pi selector (/model, /thinking, /settings, extension dialogs) on screen.

    pi marks the highlighted item with "→ " at the start of the line (items are indented two
    spaces otherwise, "✓" marks the current value) and puts a key-hint footer such as
    "Enter to select · … · Escape/Ctrl+C to cancel" a few lines below the list. Items have no
    numbers, so each option carries `keys`: the arrow presses from the highlighted item, then Enter.
    Long lists scroll ("(1/32)"); only the visible items are offered.
    """
    cursors = [i for i, l in enumerate(lines) if l.startswith("→ ")]
    if not cursors:
        return None
    c = cursors[-1]

    def is_item(l):
        return (l.startswith("→ ") or l.startswith("  ")) and l.strip() and not PI_PAGE_RE.match(l)

    start, end = c, c
    while start > 0 and is_item(lines[start - 1]):
        start -= 1
    while end + 1 < len(lines) and is_item(lines[end + 1]):
        end += 1
    hint = next((i for i in range(end + 1, min(len(lines), end + 8)) if "Enter" in lines[i] and "·" in lines[i]), None)
    # No key-hint footer: an arrow in ordinary output, not a menu. A live one takes the editor's place, with
    # one rule under its hint.
    if hint is None or _pi_editor(lines) or any(map(_is_rule, lines[end + 1:hint])) \
            or sum(map(_is_rule, lines[hint + 1:])) > 1:
        return None

    options = []
    for i in range(start, end + 1):
        label = re.sub(r"^(→\s*)?(✓\s*)?", "", lines[i].strip())
        label = re.sub(r"\s{2,}", " — ", label)
        options.append({"key": "", "label": label, "selected": i == c, "keys": _arrows(i - c)})

    # Question and detail: the text between the rule above and the list, minus pi's "> " filter line.
    above = []
    j = start - 1
    while j >= 0 and not _is_rule(lines[j]):
        t = lines[j].strip()
        if t and t != ">" and not t.startswith("> "):
            above.insert(0, t)
        j -= 1
    full, above = above, above[-8:]
    return {"id": menu_id("", "\n".join(full), options), "question": above[0] if above else "", "detail": "\n".join(above[1:]), "options": options}


# pi draws its busy indicator inside the rule above the editor: "── ⠧ Working ──────",
# "── ⠋ Compacting context... (Esc to cancel) ──", "Retrying (1/3) in 5s...", "Summarizing branch...".
# its spinner glyph is no letter or digit: Codex's /resume picker draws "──── 1 / 2 · 100% ─"
PI_STATUS_RE = re.compile(r"^─{2,} ([^\w\s]) (.*?)(?: ─+)?$")


PI_PENDING_HINT_RE = re.compile(r"^\s*↳ .* to edit all queued messages\s*$")
PI_PENDING_RE = re.compile(r"^\s?(Steering|Follow-up): (.*)$")


def pi_pending(plain):
    """pi's messages typed while it works, from its screen (plain rows): (first row of the block,
    texts). pi keeps them out of its session file until it takes them in, and draws each as one
    truncated row, "Steering: …" or "Follow-up: …", above a "↳ <key> to edit all queued messages" row.
    (len(plain), []) when there are none."""
    for i in range(len(plain) - 1, -1, -1):
        if PI_PENDING_HINT_RE.match(plain[i]):
            texts, j = [], i - 1
            while j >= 0 and PI_PENDING_RE.match(plain[j]):
                texts.insert(0, PI_PENDING_RE.match(plain[j]).group(2).rstrip())
                j -= 1
            return (j + 1, texts) if texts else (len(plain), [])
    return len(plain), []


LEAD_RE = re.compile(r"^((?:\x1b\[[0-?]*[ -/]*[@-~]|\s)*)")
BULLET_RE = re.compile(r"^(\s*)(?:[-*•]\s+)?([-*•]|\d+[.)])\s+")  # also "• 1. ": a Codex reply's first item


def _rstrip_ansi(row):
    """A row without its trailing blanks, keeping any colour codes that end it."""
    m = re.search(r"((?:\s|\x1b\[[0-?]*[ -/]*[@-~])*)$", row)
    tail = m.group(1) if m else ""
    return row[:len(row) - len(tail)] + "".join(re.findall(r"\x1b\[[0-?]*[ -/]*[@-~]", tail))


BOX_CHARS = "│┃|├┤┼┌┐└┘─━═╭╮╰╯"


def _boxy(plain):
    """A table or box row: starts or ends with a box/table char, or is mostly such chars."""
    t = plain.strip()
    if not t:
        return False
    if t[0] in BOX_CHARS or t[-1] in BOX_CHARS:
        return True
    chars = t.replace(" ", "")
    return sum(c in BOX_CHARS for c in chars) * 2 > len(chars)


def _no_join(prev_plain, plain):
    """Rows that are never joined, however long: table and box rows (pi draws them at full width
    and a cell's text may happen to fit the wrap rule), a code fence, and a row ending like code
    (`{ } ; ) ]`), where a long line followed by an indented one is code, not wrapped prose."""
    return (_boxy(prev_plain) or _boxy(plain) or plain.lstrip().startswith("```")
            or prev_plain.rstrip()[-1:] in ("{", "}", ";", ")", "]"))


REFLOW_MARGIN = {"pi": 2, "codex": 0, "agy": 3}  # columns of the pane width each agent's text never uses


def pi_reflow(rows, width, margin=2):
    """Join rows that pi wrapped itself (hard line breaks at the pane width) back into one line each,
    so the phone can wrap them at its own width. A row was wrapped when the next row's first word
    would not have fitted after it within the agent's text width (the pane width less `margin`,
    REFLOW_MARGIN: pi pads 1 column on each side, agy wraps 3 short, Codex uses the full width), and
    the next row continues at the same indent, or under a list item's text (Codex: one column short
    of it for items 10 and up). A row that starts a list item is never joined, nor are table/box
    rows, code fences and code-like row ends (_no_join)."""
    avail = max(10, width - margin)
    out, prev_plain = [], None
    for row in rows:
        plain = ANSI_RE.sub("", row).replace("\u00a0", " ").rstrip()
        if out and prev_plain and plain.strip() and not _no_join(prev_plain, plain) and not BULLET_RE.match(plain):
            ind_prev = len(prev_plain) - len(prev_plain.lstrip())
            bullet = BULLET_RE.match(prev_plain)
            ind_next = len(plain) - len(plain.lstrip())
            cont_indent = ind_next == ind_prev or (bullet and ind_prev < ind_next <= len(bullet.group(0)))
            first = plain.split()[0]
            if cont_indent and len(prev_plain) + 1 + len(first) > avail:
                lead = LEAD_RE.match(row).group(1)
                kept_codes = "".join(re.findall(r"\x1b\[[0-?]*[ -/]*[@-~]", lead))
                out[-1] = _rstrip_ansi(out[-1]) + " " + kept_codes + row[len(lead):]
                prev_plain = plain  # whether this row was wrapped too depends on its own width
                continue
        out.append(row)
        prev_plain = plain
    return out


PI_GAP_ROW = " …"  # between rows kept from before and a window that overlaps none of them


def pi_merge_live(acc, window, start=0, top=3):
    """Grow `acc` (the turn so far, as screen rows) with the current screen `window` of the turn.
    Returns (acc, start): `start` is where `window` now begins in acc; pass it back next time.

    pi shows only the bottom of a long turn, and only that bottom changes: new rows arrive there,
    and pi redraws the block it is still writing (markdown styling a span once it closes, a table
    once its rows are in), so those rows can change text, not just grow. Rows that scrolled off
    the top are final. So the merge finds how far the screen scrolled since the last poll by
    matching the new window's top `top` rows against the previous window (acc[start:]): equal, or
    the old row a prefix of the new one. Everything from that point on is replaced by the new window.
    Smallest scroll first. If the top rows don't line up exactly, 2 of 3 agreeing will do. No
    match at all (a burst scrolled past a whole window): the window goes after acc behind a gap
    row (PI_GAP_ROW); nothing is dropped."""
    if not acc:
        return list(window), 0
    if not window:
        return list(acc), start
    start = min(max(0, start), len(acc))
    plain = lambda rows: [ANSI_RE.sub("", r).rstrip() for r in rows]
    prev, w = plain(acc[start:]), plain(window)
    agree = lambda x, y: x == y or (x != "" and y.startswith(x))
    for strict in (True, False):
        for shift in range(len(prev)):
            k = min(top, len(prev) - shift, len(w))
            hits = sum(agree(prev[shift + i], w[i]) for i in range(k))
            if (strict and hits == k) or (not strict and k >= 3 and hits >= k - 1):
                return _splice(acc[:start + shift], window), start + shift
    return _splice(acc, [PI_GAP_ROW] + list(window)), len(acc) + 1


def _splice(kept, window):
    """kept + window. A window's colours start from the defaults (the live blocks carry their own,
    _sgr_at), so after kept rows that set any, it starts with a reset."""
    window = list(window)
    if window and any("\x1b[" in r for r in kept):
        window[0] = "\x1b[0m" + window[0]
    return kept + window


def pi_live_rows(text, last_user):
    """pi_live_block's rows (with colours), or None when pi isn't busy."""
    block = pi_live_block(text, last_user)
    return block.split("\n") if block is not None else None


def pi_live_block(text, last_user):
    """While pi works, the part of its screen for the turn in progress, with colours.

    pi writes an assistant message to its session file only when the message is complete, so the
    reasoning and reply it is streaming exist only on screen until then. The block is the rows
    between your last message (found by its first line; the top of the screen if it has scrolled
    away) and pi's busy line ("── ⠧ Working ──"). None when pi isn't busy.
    """
    lines = text.split("\n")
    plain = [ANSI_RE.sub("", l).replace("\u00a0", " ").rstrip() for l in lines]
    busy = None
    for i in range(len(plain) - 1, -1, -1):
        m = PI_STATUS_RE.match(plain[i])
        if m and m.group(2).strip("─ "):
            busy = i
            break
    if busy is None:
        return None
    start = 0
    first = (last_user or "").strip().split("\n")[0].strip()[:60]
    if first:
        for i in range(busy - 1, -1, -1):
            if first in plain[i]:
                start = i + 1
                while start < busy and plain[start].strip() and plain[start].strip() in last_user:
                    start += 1  # the rest of a message that wrapped onto more rows
                break
    while start < busy and not plain[start].strip():
        start += 1
    end = min(busy, pi_pending(plain[:busy])[0])  # pending messages aren't part of the turn
    while end > start and not plain[end - 1].strip():
        end -= 1
    return _sgr_at(lines, start) + "\n".join(lines[start:end]) if end > start else None


def parse_intro(text, harness):
    """What a fresh agent's screen says about the session, for the chat view before any message:
    {"agent", "version", "details": [...], "status": [...]}, or None.

    Claude: the row with "Claude Code v<version>" (beside its logo) and the two rows under it at the
    same column (model and plan; folder); a narrow pane (45 columns) puts that row above the logo and
    the model, plan and folder on three rows beside it. Plus the status rows under its input box.
    pi: its footer under the editor (folder; context use, then model • thinking level)."""
    lines = [ANSI_RE.sub("", l).replace("\u00a0", " ").rstrip() for l in text.split("\n")]
    if harness == "claude":
        for i, l in enumerate(lines):
            m = re.search(r"Claude Code v(\S+)", l)
            if not m:
                continue
            col = l.index("Claude Code")
            details = []
            for r in lines[i + 1:i + 4]:  # beside the logo: 2 rows; a narrow pane stacks the title above it: 3
                if not r[col:].strip():
                    break
                details.append(r[col:].strip())
            status = []
            for j in range(len(lines) - 2, 0, -1):  # the input box: ❯ between two rules
                if (lines[j] == "❯" or lines[j].startswith("❯ ")) and _is_rule(lines[j - 1]) and _is_rule(lines[j + 1]):
                    status = [re.sub(r"\s*\([^)]*to cycle\)", "", r).strip() for r in lines[j + 2:] if r.strip()]
                    break
            return {"agent": "Claude Code", "version": m.group(1), "details": details, "status": status}
        return None
    if harness == "pi":
        last_rule = max((i for i, l in enumerate(lines) if _is_rule(l.strip())), default=None)
        if last_rule is None:
            return None
        rows = [r.strip() for r in lines[last_rule + 1:] if r.strip()]
        details = [part for r in reversed(rows) for part in re.split(r"\s{2,}", r) if part]
        return {"agent": "pi", "version": None, "details": details, "status": []} if details else None
    if harness == "codex":  # ">_ OpenAI Codex (v0.172.0)", the folder under it; "<Model> <effort> · <folder>" under the input
        for i, l in enumerate(lines):
            m = re.search(r">_ OpenAI Codex \(v([^)\s]+)\)", l)
            if not m:
                continue
            details = [r.strip() for r in lines[i + 1:i + 2] if r.strip()]
            box = max((j for j, r in enumerate(lines) if r.startswith("› ")), default=None)
            under = [r.strip() for r in lines[box + 1:] if r.strip()] if box is not None else []
            model = next((r for r in under if " · " in r), None)  # not a draft wrapped under the box
            status = [model.split(" · ")[0]] if model else []
            return {"agent": "Codex", "version": m.group(1), "details": details, "status": status}
    if harness == "agy":  # "Antigravity CLI 1.5.8", then account, model, folder; "mode · model · effort" bottom right
        for i, l in enumerate(lines):
            m = re.search(r"Antigravity CLI v?(\d\S*)", l)
            if not m:
                continue
            col = l.index("Antigravity CLI")  # a wide pane draws the logo beside the text: read its column only
            details = []
            for n, r in enumerate(lines[i + 1:]):
                t = r[col:].strip()
                if not t:
                    break
                if n > 0 and "@" not in t:  # the Google account row (right under the version) stays off the card
                    details.append(t)
            last = next((r for r in reversed(lines) if r.strip()), "")
            parts = re.split(r"\s{2,}", last.strip())
            status = [parts[-1]] if len(parts) > 1 else []
            return {"agent": "Antigravity", "version": m.group(1), "details": details, "status": status}
    return None


CODEX_QUEUED_RE = re.compile(r"^\s*• (Queued follow-up inputs|Messages to be submitted after next tool call\b.*)$")
# Codex's busy row: "• Working (3s • esc to interrupt) · 1 background terminal running · …", its verb
# whatever it is doing. Not a footer's "· esc to interrupt" (Claude 2.1.332) nor agy's "Tip: Press esc to
# interrupt generation." under its own busy row, nor Codex's steer block "(press esc to interrupt and …)".
CODEX_BUSY_RE = re.compile(r"\(\d[^()]*\besc to interrupt\)")


def codex_pending(plain):
    """Codex's messages typed while it works, from its screen (plain rows): (first row of the first
    block, texts). Steering messages (Enter) come first: "• Messages to be submitted after next tool
    call (press esc to …)"; then the queued ones (Tab): "• Queued follow-up inputs", ending with
    "    shift+← edit last queued message". Each block has a "  ↳ <text>" row per message (wrapped onto
    deeper-indented rows). They reach the rollout only when Codex takes them in.
    (len(plain), []) when there are none."""
    first, texts = len(plain), []
    for i, row in enumerate(plain):
        if not CODEX_QUEUED_RE.match(row):
            continue
        block = []
        for r in plain[i + 1:]:
            if r.lstrip().startswith("↳ "):
                block.append(r.lstrip()[2:].strip())
            elif block and r.startswith("    ") and r.strip() and "edit last queued message" not in r:
                block[-1] += " " + r.strip()
            else:
                break
        if block:
            first, texts = min(first, i), texts + block
    return first, texts


def _live_start(plain, end, last_user, marker, newest=False):
    """Where an agent's turn in progress starts on screen (Codex, agy): (row, anchored).

    Just below the echo of your last message, a row starting with `marker` whose text begins that
    message (whitespace squashed, image marks dropped: a long first word wraps the echo early; a
    trailing "…" dropped: Codex pins a one-row copy, cut short, at the top once the echo scrolled
    away), and the rows it wrapped onto. With no such row (a message not in the session file yet, an
    image on its own): below the lowest echo; with none at all, the top of the screen, past the
    wrapped rows of an echo whose first row scrolled away. Only rows above `end` count. Markdown
    markers (* ` _ ~) don't count: Codex draws your **bold** and `code` styled, without them.
    `anchored`: that echo is on screen below the top row (which may be Codex's pinned copy), so the
    screen holds the whole turn. `newest` (Codex): an echo below the one matched is a message newer than
    the session file has yet (it's read a moment after Codex draws it): below that one, and its rows."""
    echoes = [i for i in range(end - 1, -1, -1) if plain[i].startswith(marker)]
    flat = lambda t: _squash(re.sub(r"[*`_~]", "", t or ""))
    u = flat(last_user)

    def begins(i):
        r = flat(IMAGE_MARK_RE.sub("", plain[i][len(marker):])).removesuffix("…").rstrip()
        return bool(r) and u.startswith(r)
    hit = next((i for i in echoes if begins(i)), None)
    if newest and hit is not None and echoes[0] > hit:
        start = echoes[0] + 1
        while start < end and plain[start].strip():
            start += 1  # the rest of that message: up to the blank row under it
        return start, True
    anchored = hit is not None and hit > 0
    if hit is None:
        hit = echoes[0] if echoes else -1
    start = hit + 1
    while start < end and (r := flat(plain[start])) and r in u:
        start += 1  # the rest of a message that wrapped onto more rows
    return start, anchored


SGR_RE = re.compile(r"\x1b\[([0-9;:]*)m")


def _sgr_at(lines, i):
    """The colour codes in effect at the start of row `i` of a `capture-pane -e` screen, from the last
    full reset on ("" for the defaults). tmux writes an attribute once and carries it over the rows
    after it, so a block cut out at row i needs them to keep its colours, and to take on none of
    whatever is drawn before it in the app."""
    codes = []
    for m in SGR_RE.finditer("\n".join(lines[:i])):
        p = m.group(1)
        codes = [] if p in ("", "0") else [m.group(0)] if p.startswith("0;") else codes + [m.group(0)]
    return "".join(codes)


def codex_live_block(text, last_user):
    """While Codex works, the part of its screen for the turn in progress, with colours: the rows
    below your last message's echo (_live_start) and the first of its "Working" row, its queued-messages block and its input box (the bottom
    "› " row). Codex writes a reply to its rollout only when the reply is complete; call this only
    while the turn is open (codex_turn_open). None when the block is empty."""
    return codex_live(text, last_user)[0]


def codex_live(text, last_user):
    """codex_live_block, and whether its start is anchored on your message's echo (_live_start)."""
    lines = text.split("\n")
    plain = [ANSI_RE.sub("", l).replace(" ", " ").rstrip() for l in lines]
    box = max((i for i, r in enumerate(plain) if r.startswith("›")), default=len(plain))
    end = min([box, codex_pending(plain[:box])[0]] + [i for i in range(box) if CODEX_BUSY_RE.search(plain[i])])
    start, anchored = _live_start(plain, end, last_user, "›", newest=True)
    while start < end and not plain[start].strip():
        start += 1
    while end > start and (not plain[end - 1].strip() or _is_rule(plain[end - 1])):  # 0.177: a rule above the input box
        end -= 1
    return (_sgr_at(lines, start) + "\n".join(lines[start:end]), anchored) if end > start else (None, False)


def parse_status(text, harness=None):
    """The agent's busy line, without its spinner glyph: Claude's "Pondering… (12s · …)" or pi's
    "Working" / "Compacting context... (…)". None when the screen shows no busy indicator."""
    for line in reversed(_normalize_screen(text)):
        if WORKING_RE.match(line):
            return line.strip().split(None, 1)[1] if len(line.split()) > 1 else line.strip()
        m = PI_STATUS_RE.match(line) if harness in (None, "pi") else None
        if m and m.group(2).strip("─ "):
            return m.group(2).strip()
        m = AGY_BUSY_RE.match(line) if harness == "agy" else None
        if m:  # agy: "⣾  Generating...", "⢿  Running command...", or its thought summary
            return m.group(1).strip()
        if harness in (None, "codex") and CODEX_BUSY_RE.search(line):  # Codex: "• Working (3s • esc to interrupt) · 1 background …"
            text = line.strip()
            if len(text) > 2 and not text[0].isalnum() and text[1] == " ":
                text = text[2:]
            return text.split(" · ")[0].strip()
    return dialog_busy(_normalize_screen(text)) if harness in (None, "claude") else None


def classify_screen_state(text, harness="claude"):
    """Classify Claude's state from screen text, checked in this order:

    - A numbered menu with a ❯ cursor (permission dialog) → waiting
    - The spinner line "<glyph> <Verb>… (Ns" or "esc to interrupt" → working.
      The input box stays visible while Claude works, so this must come before idle.
    - A dialog drawn under a "▔▔▔" rule in place of the input box (2.1.332: the Settings dialog of
      /cost, /status, /config; /rewind's is a menu, caught above) → waiting, as Claude's own sessions
      record says ("waiting", "dialog open"): it holds the agent until you close it. With a busy row in
      it ("✻ Summarizing…", rewind's "Summarize from here") → working.
    - Input box (_input_box: ❯ and the rows its text goes on to, between two ─ rules) → idle
    - Otherwise → unknown

    pi, Codex and agy: a menu → waiting, the busy row → working, the input box (_shows_input) → idle, else unknown.

    Claude draws the input box's ❯ followed by U+00A0 (NO-BREAK SPACE). _normalize_screen turns that
    into a plain space, so here it reads like a menu cursor's "❯ "; the two are told apart by the rules
    around the input box and the menu checks in parse_prompt, not by the space.
    """
    normalized = _normalize_screen(text)

    if parse_prompt(text, harness) is not None:
        return "waiting"

    if harness in ("pi", "codex", "agy"):  # a menu we can't read must not look idle: only a known input box does
        return "working" if parse_status(text, harness) else "idle" if _shows_input(normalized, harness) else "unknown"

    if "esc to interrupt" in text.lower() or any(WORKING_RE.match(l) for l in normalized):
        return "working"

    if _claude_dialog(normalized) is not None:
        return "working" if dialog_busy(normalized) else "waiting"

    return "idle" if _input_box(normalized) is not None else "unknown"


# ---------------------------------------------------------------------------
# Pane listing
# ---------------------------------------------------------------------------

# The format string for tmux list-panes
PANE_FORMAT = "#{pane_id}\t#{session_name}\t#{window_index}\t#{window_name}\t#{pane_index}\t#{pane_title}\t#{pane_current_path}\t#{pane_current_command}\t#{?#{&&:#{window_active},#{pane_active}},1,0}\t#{pane_width}\t#{pane_height}\t#{pane_pid}\t#{window_activity}"


# tmux's answer when no server is running (no socket, or a stale one): there are no panes.
NO_SERVER_RE = re.compile(r"no server running|error connecting to .*\((No such file or directory|Connection refused)\)")


class PaneListError(RuntimeError):
    """tmux couldn't list the panes (a timeout, a stuck server). Not the same as having none: the app
    drops every pin and unread record of panes missing from a list, so a failed listing must never
    be sent as an empty one."""


SESSION_GONE_RE = re.compile(r"can't find session")


def list_sessions():
    """The tmux server's sessions: [{"name", "windows", "attached", "created"}]; [] with no server."""
    try:
        raw = tmux_run("list-sessions", "-F", "#{session_name}\t#{session_windows}\t#{session_attached}\t#{session_created}")
    except RuntimeError as e:
        if NO_SERVER_RE.search(str(e)):
            return []
        raise
    out = []
    for line in raw.splitlines():
        parts = line.split("\t")
        if len(parts) == 4:
            num = lambda x: int(x) if x.isdigit() else 0
            out.append({"name": parts[0], "windows": num(parts[1]), "attached": num(parts[2]), "created": num(parts[3])})
    return out


def list_panes(session=None):
    """List tmux panes, returning a list of pane dicts: every session's, or only `session`'s.
    [] when no tmux server is running or that session doesn't exist (any more); PaneListError when
    the listing failed for any other reason."""
    args = ("list-panes", "-s", "-t", tmux_arg(f"={session}")) if session else ("list-panes", "-a")
    try:
        raw = tmux_run(*args, "-F", PANE_FORMAT)
    except RuntimeError as e:
        if NO_SERVER_RE.search(str(e)) or (session and SESSION_GONE_RE.search(str(e))):
            return []
        raise PaneListError(f"listing panes failed: {e}") from e

    registry = load_registry()
    pi_registry = load_registry("pi")
    procs = proc_snapshot()
    rows = {}  # by pane id: a window linked into several sessions (or a session group) is listed in each
    for line in raw.splitlines():
        parts = line.split("\t")
        if len(parts) >= 12:
            rows.setdefault(parts[0], parts)
    tops = {}  # pane id -> its agent's (pid, name)
    for pane_id, parts in rows.items():
        pid = int(parts[11]) if parts[11].isdigit() else 0
        tops[pane_id] = find_agent_process(pid, procs) if pid else (None, None)
    pi_files = share_pi_files([pid for pid, name in tops.values() if name == "pi"], pi_registry)
    _listing.screens = capture_screens([i for i, (_, name) in tops.items() if name or rows[i][7] == "claude"])
    try:
        return _list_rows(rows, tops, registry, pi_registry, pi_files, procs)
    finally:
        _listing.screens = {}


def _list_rows(rows, tops, registry, pi_registry, pi_files, procs):
    """list_panes' second half: the pane dicts for tmux's `rows`."""
    panes = []
    for pane_id, parts in rows.items():
        pane_pid = int(parts[11]) if parts[11].isdigit() else 0
        pane_cwd = parts[6]
        pane_cmd = parts[7]

        # Determine Claude info
        claude_info = None
        agent_pid = None
        top_pid, top = tops[pane_id]
        if pane_cmd == "claude" or top == "claude":
            agent_pid = pane_pid if procs[1].get(pane_pid) == "claude" else find_named_process(pane_pid, "claude", procs)
            claude_info = find_claude_session(pane_id, pane_pid, pane_cwd, registry, procs)
            if claude_info is None and pane_cmd == "claude":
                # Command is claude but no session found
                claude_info = {
                    "sessionId": None,
                    "name": None,
                    "transcript": False,
                    "state": get_state_from_screen(pane_id),
                }
        else:
            pi_pid, codex_pid, agy_pid = (top_pid if top == n else None for n in ("pi", "codex", "antigravity"))
            agent_pid = top_pid
            if pi_pid:
                claude_info = find_pi_session(pi_pid, pi_registry, pane_id, pi_files)
            elif codex_pid:
                claude_info = find_codex_session(codex_pid, pane_id, procs)
            elif agy_pid:
                claude_info = find_agy_session(agy_pid, pane_id)

        pane = {
            "id": pane_id,
            "session": parts[1],
            "window": int(parts[2]) if parts[2].isdigit() else 0,
            "windowName": parts[3],
            "index": int(parts[4]) if parts[4].isdigit() else 0,
            "title": parts[5],
            "cwd": pane_cwd,
            "cmd": pane_cmd,
            "active": parts[8] == "1",
            "width": int(parts[9]) if parts[9].isdigit() else 80,
            "height": int(parts[10]) if parts[10].isdigit() else 24,
            # tmux has no per-pane activity time; the window's seeds panes the agent hasn't
            # seen yet. Server._merge_activity replaces it with the agent's own time.
            "activity": int(parts[12]) if len(parts) > 12 and parts[12].isdigit() else 0,
            "claude": claude_info,
        }
        # An agent in an sbx sandbox: the pane's cwd is where sbx was launched; sbx gives the
        # processes it starts SBX_WORKSPACE (for an encrypted sandbox, its decrypted mount point).
        # Only that variable is read, and only its last component is sent.
        ws = proc_env(agent_pid, {"SBX_WORKSPACE"}).get("SBX_WORKSPACE") if agent_pid else None
        if ws:
            pane["workspace"] = os.path.basename(os.path.normpath(ws))
        panes.append(pane)

    return finish_panes(panes)


def finish_panes(panes):
    """One file per pane (one_pane_per_transcript), then the private keys go: a pane matched by a
    fallback (newest file here, start times), not exactly, is marked `guessed` for the app."""
    one_pane_per_transcript(panes)
    for p in panes:
        info = p["claude"] or {}
        if info.get("sessionId") and not info.get("_exact"):
            info["guessed"] = True  # a fallback pick (newest file here, start times): the app marks it
        for k in ("_exact", "_pid"):
            info.pop(k, None)
    return panes


def _file_started(path):
    """When a session file was started: the first top-level `timestamp` in its first lines (Claude,
    pi's header and Codex's session_meta all carry one), else its mtime. Unix seconds (float).

    Linux has no file creation time in os.stat; ctime moves with every write, so it can't stand in."""
    try:
        with open(path, "rb") as f:
            for _ in range(20):
                line = f.readline(1 << 20)
                if not line:
                    break
                if b'"timestamp"' not in line:
                    continue
                try:
                    ts = json.loads(line).get("timestamp")
                    return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
                except (ValueError, AttributeError, TypeError):
                    continue
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def one_pane_per_transcript(panes):
    """Give each session file to one pane only.

    The fallback lookups (newest file in a pi/Codex/Claude session directory since the process
    started, or the newest Claude transcript with the pane's cwd) can hand two agents that share a
    directory the same file, and the chat view then shows one conversation in both panes. Within a
    group of panes resolved to one file:
    - an exact match (`_exact`: Claude's sessions record, or the Clatter registry) is authoritative:
      those keep it and every guessed pane loses;
    - otherwise the file goes to the pane whose agent process started most recently at or before
      the file was started (first timestamp in the file, 1 s slack): an agent can only write a file
      after it started, and an agent started earlier would have been writing its own file already.
      If every process started after the file, the earliest; unknown start times come last; ties go
      to the lower pane id, so the choice is the same every poll.
    The others get the screen view: no sessionId, name or transcript, and state from the screen.
    Two or more exact matches to one file are two live agents writing one session (one resumed
    another's while it ran): each keeps it, and `shared` lists the other panes' ids.
    """
    groups = {}
    for p in panes:
        info = p.get("claude")
        if not info or not info.get("transcript") or not info.get("sessionId"):
            continue
        path = find_transcript(info["sessionId"])
        if not path:
            continue
        try:  # the file itself, not its path: a sandbox's /proc/<pid>/root/... may name a host path
            st = os.stat(path)
        except OSError:
            continue
        groups.setdefault((st.st_dev, st.st_ino), (path, []))[1].append(p)
    for path, group in groups.values():
        if len(group) < 2:
            continue
        guessed = [p for p in group if not p["claude"].get("_exact")]
        if len(guessed) < len(group):
            losers = guessed
            exact = [p for p in group if p["claude"].get("_exact")]
            for p in exact if len(exact) > 1 else []:
                p["claude"]["shared"] = sorted(q["id"] for q in exact if q is not p)
        else:
            created = _file_started(path)

            def num(p):
                return int(p["id"].lstrip("%")) if p["id"].lstrip("%").isdigit() else 0
            starts = {p["id"]: (_proc_start_time(p["claude"]["_pid"]) if p["claude"].get("_pid") else None)
                      for p in group}
            known = [p for p in group if starts[p["id"]] is not None]
            before = [p for p in known if starts[p["id"]] <= created + 1]
            if before:
                winner = max(before, key=lambda p: (starts[p["id"]], -num(p)))
            elif known:
                winner = min(known, key=lambda p: (starts[p["id"]], num(p)))
            else:
                winner = min(group, key=num)
            losers = [p for p in group if p is not winner]
        for p in losers:
            info = p["claude"]
            info.update(sessionId=None, name=None, transcript=False,
                        state=get_state_from_screen(p["id"], info.get("harness", "claude")))


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------

# CSI (colours, cursor) and OSC (e.g. OSC 8 hyperlinks, which capture-pane -e keeps: ESC ] … BEL or ESC \)
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


SNAP_INFO = ("#{cursor_x},#{cursor_y},#{pane_width},#{pane_height},#{alternate_on},#{history_size},"
             "#{history_limit},#{mouse_any_flag}#{mouse_standard_flag}#{mouse_button_flag},#{pane_current_command}")


def snapshot_pane(pane_id, scrollback=0, history=0):
    """Capture a pane's screen, cursor, size and scrollback count in one tmux invocation.

    The commands are chained with `;`, and tmux runs a command list without processing pane output
    in between, so `historySize` counts exactly the lines above the captured text. As separate
    processes, output arriving between them made the count disagree with the text, and the
    scrollback sent from it gained or lost lines.
    With `history` > 0 the same invocation also captures that many lines of scrollback just above
    the screen (`historyText`), for _emit_screen.
    """
    mark = f"<<<tdroid {os.urandom(4).hex()}>>>"  # unguessable, so pane text can't fake it
    args = ["display-message", "-p", "-t", pane_id, f"{mark} {SNAP_INFO}", ";"]
    if history > 0:
        args += ["capture-pane", "-p", "-e", "-J", "-t", pane_id, "-S", f"-{history}", "-E", "-1", ";",
                 "display-message", "-p", "-t", pane_id, mark, ";"]
    args += ["capture-pane", "-p", "-e", "-J", "-t", pane_id]
    if scrollback > 0:
        args += ["-S", f"-{scrollback}"]
    out = tmux_run(*args)
    first, _, rest = out.partition("\n")
    if not first.startswith(mark + " "):
        raise RuntimeError("unexpected tmux output for a snapshot")
    hist_text = None
    if history > 0:
        hist_text, sep, rest = rest.partition(mark + "\n")
        if not sep:
            raise RuntimeError("unexpected tmux output for a snapshot")
    text = rest
    parts = first[len(mark) + 1:].strip().split(",", 8)
    cx, cy, w, h = 0, 0, 80, 24
    alt, hist, limit, mouse = False, 0, 0, False
    if len(parts) >= 4:
        cx, cy, w, h = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
    if len(parts) >= 7:
        alt, hist, limit = parts[4] == "1", int(parts[5] or 0), int(parts[6] or 0)
    if len(parts) >= 8:
        mouse = "1" in parts[7]

    return {
        "text": text,
        "width": w,
        "height": h,
        "cursor": {"x": cx, "y": cy},
        "prompt": parse_prompt(ANSI_RE.sub("", text)),
        "status": parse_status(ANSI_RE.sub("", text), "claude"),
        "alt": alt,
        "mouse": mouse,
        "historySize": hist,
        "historyLimit": limit,
        "cmd": parts[8] if len(parts) > 8 else "",
        **({"historyText": hist_text} if hist_text is not None else {}),
    }


HISTORY_SEND = 500  # scrollback lines sent on open (and on a resync)


# ---------------------------------------------------------------------------
# Zoom while viewed: the open pane fills its window, so a full-screen program draws more rows
# ---------------------------------------------------------------------------

ZOOM_OPT = "@tdroid-zoom"  # window option: "<pane we zoomed> <pane active before> <0|1 zoomed before> <owner pid>"


def _window_zoom_state(win):
    """(zoomed, active pane id) of a window."""
    zoomed, active = False, None
    for line in tmux_run("list-panes", "-t", win, "-F", "#{window_zoomed_flag} #{pane_active} #{pane_id}").splitlines():
        z, a, pid = line.split()
        zoomed = z == "1"
        if a == "1":
            active = pid
    return zoomed, active


def _zoom_record(win):
    parts = tmux_run("show-options", "-wqv", "-t", win, ZOOM_OPT).split()
    if len(parts) != 4:
        return None
    return {"pane": parts[0], "prev": parts[1], "was_zoomed": parts[2] == "1", "owner": int(parts[3]) if parts[3].isdigit() else 0}


def _type_command(pane_id, cmd):
    """Run `cmd` in a new pane by typing it into the pane's shell, as the user would. Handing it to
    tmux instead runs it without the user's shell setup: the tmux server's PATH had no ~/.local/bin,
    so `claude` wasn't found, exited at once and took the pane with it. A typed command also leaves
    the shell there when it ends.

    A multi-line `cmd` is typed as is, so each line runs as its own command when the shell reads it.
    A bracketed paste would not keep them together: the new pane's shell hasn't started yet when this
    runs, so it hasn't asked for bracketed paste, and tmux adds the paste markers only for a program
    that has; the lines would arrive unbracketed and run one by one all the same."""
    if pane_id and isinstance(cmd, str) and cmd.strip():
        tmux_run("send-keys", "-t", pane_id, "-l", "--", tmux_arg(cmd.strip()))
        tmux_run("send-keys", "-t", pane_id, "Enter")


def _type_command_reply(pane_id, cmd):
    """The reply fields for a new pane: its id, plus `warning` when typing `cmd` into it failed. The
    pane exists either way, so an error reply would invite a retry that makes a second pane."""
    try:
        _type_command(pane_id, cmd)
    except RuntimeError as e:
        return {"pane": pane_id, "warning": f"the pane was created, but typing its command failed: {e}"}
    return {"pane": pane_id}


def zoom_for_view(pane_id):
    """Zoom `pane_id` to fill its window and remember what the window looked like, on the window
    itself, so a helper that takes over after a reconnect restores the original state rather than
    its predecessor's zoom. Returns the window id, or None when nothing was done (a one-pane window,
    or the user had already zoomed this pane themselves)."""
    parts = tmux_run("display-message", "-p", "-t", pane_id, "#{window_id} #{window_panes}").split()
    if len(parts) != 2:  # the pane is gone (e.g. its command exited at once): nothing to zoom
        return None
    win, npanes = parts
    if int(npanes) < 2:
        return None
    zoomed, active = _window_zoom_state(win)
    rec = _zoom_record(win)
    if rec:  # an earlier tdroid zoom on this window: keep the state it saved
        prev, was_zoomed = rec["prev"], rec["was_zoomed"]
    elif zoomed and active == pane_id:
        return None
    else:
        prev, was_zoomed = active, zoomed
    if not (zoomed and active == pane_id):
        if zoomed:
            tmux_run("resize-pane", "-Z", "-t", active)  # undo the other pane's zoom first
        tmux_run("resize-pane", "-Z", "-t", pane_id)
    tmux_run("set-option", "-w", "-t", win, ZOOM_OPT, f"{pane_id} {prev} {int(bool(was_zoomed))} {os.getpid()}")
    return win


def unzoom_after_view(win, owner=None):
    """Put back what zoom_for_view changed, if the zoom is still ours (`owner`: this helper's pid,
    None = any). A user who unzoomed or moved to another pane since keeps their change."""
    rec = _zoom_record(win)
    if not rec or (owner is not None and rec["owner"] != owner):
        return
    tmux_run("set-option", "-wu", "-t", win, ZOOM_OPT)
    zoomed, active = _window_zoom_state(win)
    if not zoomed or active != rec["pane"]:
        return
    tmux_run("resize-pane", "-Z", "-t", rec["pane"])
    if rec["prev"] != rec["pane"]:
        try:
            tmux_run("select-pane", "-t", rec["prev"])
            if rec["was_zoomed"]:
                tmux_run("resize-pane", "-Z", "-t", rec["prev"])
        except RuntimeError:
            pass  # that pane is gone


def unzoom_orphans():
    """Undo zooms left by helpers that died without restoring (killed, crashed)."""
    try:
        lines = tmux_run("list-windows", "-a", "-F", "#{window_id} #{" + ZOOM_OPT + "}").splitlines()
    except RuntimeError:
        return
    for line in lines:
        parts = line.split()
        if len(parts) != 5 or not parts[4].isdigit():
            continue
        try:
            os.kill(int(parts[4]), 0)
            continue  # owner alive
        except ProcessLookupError:
            pass
        except OSError:
            continue
        try:
            unzoom_after_view(parts[0])
        except RuntimeError:
            pass


# ---------------------------------------------------------------------------
# Transcript normalization
# ---------------------------------------------------------------------------

TOOL_SUMMARIES = {
    "Bash": lambda inp: inp.get("command", "")[:100],
    "Read": lambda inp: inp.get("file_path", ""),
    "Write": lambda inp: inp.get("file_path", ""),
    "Edit": lambda inp: inp.get("file_path", ""),
    "Grep": lambda inp: inp.get("pattern", ""),
    "Glob": lambda inp: inp.get("pattern", ""),
    "Agent": lambda inp: inp.get("description", "") or inp.get("prompt", "")[:80],
    "WebSearch": lambda inp: inp.get("query", ""),
    "WebFetch": lambda inp: inp.get("url", ""),
}


def tool_summary(name, inp):
    """Generate a one-line summary for a tool_use block."""
    fn = TOOL_SUMMARIES.get(name)
    if fn:
        try:
            return fn(inp)[:200]
        except (TypeError, AttributeError):
            pass
    # Generic: first string value
    if isinstance(inp, dict):
        for v in inp.values():
            if isinstance(v, str) and v:
                return v[:200]
    return ""


def truncate(s, limit):
    """Truncate a string to `limit` characters (not bytes), appending "…" if it was cut."""
    if s is None:
        return None, False
    if not isinstance(s, str):
        s = str(s)
    if len(s) <= limit:
        return s, False
    return s[:limit] + "…", True


SLASH_NAME_RE = re.compile(r"<command-name>\s*(.*?)\s*</command-name>", re.S)
SLASH_ARGS_RE = re.compile(r"<command-args>(.*)</command-args>", re.S)
# A whole command record: nothing but tagged fields; only the arguments may hold a "<" themselves.
SLASH_RECORD_RE = re.compile(r"\s*(?=<command-)(?:<([a-z-]+)>[^<]*</\1>\s*)*(?:<command-args>.*</command-args>\s*)?", re.S)
# Session commands stay hidden: /clear starts the new file, whose chat must stay empty for the intro card.
SLASH_HIDDEN = {"/clear", "/new", "/resume", "/exit", "/quit"}


def slash_command(text):
    """A slash command as typed ("/review src/a.py") from the record Claude Code writes for it:
    `<command-message>…</command-message><command-name>/review</command-name><command-args>src/a.py
    </command-args>`. None for any other text (a prompt that quotes such tags too) and for SLASH_HIDDEN.
    The skill's expansion comes after it as a meta record."""
    if not isinstance(text, str) or not SLASH_RECORD_RE.fullmatch(text):
        return None
    name = SLASH_NAME_RE.search(text)
    if not name or not name.group(1):
        return None
    if name.group(1) in SLASH_HIDDEN:
        return None
    args = SLASH_ARGS_RE.search(text)
    return f"{name.group(1)} {args.group(1).strip() if args else ''}".strip()


BASH_INPUT_RE = re.compile(r"\s*<bash-input>(.*?)</bash-input>\s*", re.S)
BASH_OUTPUT_RE = re.compile(r"\s*<bash-stdout>(.*?)</bash-stdout>\s*(?:<bash-stderr>(.*?)</bash-stderr>\s*)?", re.S)


def bash_output(text):
    """What a command typed as `! cmd` in Claude printed (stdout, then stderr) from the record after it, else None."""
    m = BASH_OUTPUT_RE.fullmatch(text)
    return "\n".join(filter(None, (ANSI_RE.sub("", p or "").strip("\n") for p in m.groups()))) if m else None


def is_system_injected(text):
    """Check if a user text string is system-injected."""
    if not isinstance(text, str):
        return False
    stripped = text.strip()
    if stripped.startswith("<system-reminder>"):
        return True
    if SLASH_RECORD_RE.fullmatch(stripped) or stripped.startswith("<local-command-"):
        return True
    return False


# Tool calls a normalizer remembers, so their results can be attached. Each holds up to 12 KB of
# input/output, and a long-running helper follows transcripts for hours: the oldest are dropped.
# A result for a dropped call is simply not shown.
TOOL_KEEP = 300


IMAGE_MARK_RE = re.compile(r"\[Image #\d+\]")
CLAUDE_INTERRUPTS = ("[Request interrupted by user]", "[Request interrupted by user for tool use]")
# Claude Code wraps pasted text in its prompt: <pasted_content id="158c">\n…\n</pasted_content id="158c">
PASTED_TAG_RE = re.compile(r'\n?</pasted_content id="[0-9a-fA-F]+">|<pasted_content id="[0-9a-fA-F]+">\n?')


def clean_user_text(text):
    """A user message as typed: Claude's pasted-content wrapper tags removed (with the blank edges
    they leave)."""
    if "pasted_content" not in text:
        return text
    return PASTED_TAG_RE.sub("", text).strip()


def image_from_transcript(path, image_id):
    """The base64 data and media type of a pasted image, by id `<entry uuid>:<block index>` (as in a
    message's `images`), from a Claude transcript. Searches the file from the end for the entry."""
    if isinstance(normalizer_for(path), AgyNormalizer):
        return agy_image(path, image_id)
    uid, _, idx = image_id.rpartition(":")
    if not uid or not idx.isdigit() or not re.fullmatch(r"[0-9a-fA-F-]{8,64}", uid):
        raise ValueError("bad image id")
    if isinstance(normalizer_for(path), CodexNormalizer):
        return codex_image(path, uid, int(idx))
    import mmap
    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        at = mm.rfind(f'"uuid":"{uid}"'.encode())
        if at < 0:
            raise ValueError("image not found")
        start = mm.rfind(b"\n", 0, at) + 1
        end = mm.find(b"\n", at)
        obj = json.loads(mm[start:end if end >= 0 else len(mm)])
    blocks = (obj.get("message") or {}).get("content")
    if obj.get("type") == "attachment":
        blocks = (obj.get("attachment") or {}).get("prompt")
    block = blocks[int(idx)] if isinstance(blocks, list) and int(idx) < len(blocks) else None
    src = (block or {}).get("source") or {}
    if not isinstance(block, dict) or block.get("type") != "image" or src.get("type") != "base64":
        raise ValueError("image not found")
    return src.get("data", ""), src.get("media_type", "image/png")


# ---------------------------------------------------------------------------
# Files that agents link to (the `file` op)
# ---------------------------------------------------------------------------

FILE_CHUNK = 256 * 1024  # bytes per `file` reply: small, so screen events get through between a save's chunks
FILE_MAX = 50 * 1024 * 1024  # bigger files are refused (the app saves files to the phone in chunks, up to this)
FILE_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
FILE_LINE_RE = re.compile(r":(\d+)(?::\d+)?$")  # notes.py:12, notes.py:12:5
# An editor's open-file URI (Codex's file_opener setting): vscode://file/<abs path>[:line[:col]]
EDITOR_LINK_RE = re.compile(r"^(?:vscode|vscode-insiders|cursor|windsurf)://file(?=/)", re.I)


def resolve_file_link(target, base):
    """(absolute path, line or None) for a link target as agents write it: `file://` (percent-decoded,
    host ignored), an editor's `vscode://file/…` (also cursor, windsurf), `sandbox:/…`, absolute, `~`, or relative to
    folder `base`. A `#fragment` is dropped (`#L12`, `#L12-L20`, `#L12C3` give the line), and so is a
    `:12` or `:12:5` line suffix."""
    t = EDITOR_LINK_RE.sub("file://", target.strip(), 1)
    if t[:8].lower() == "sandbox:":  # ChatGPT's download links, which Codex writes too: sandbox:/abs/path
        t = t[8:]
    if t[:5].lower() == "file:":
        u = urllib.parse.urlsplit(t)
        t, frag = urllib.parse.unquote(u.path), u.fragment
    else:
        t, _, frag = t.partition("#")
    m = re.match(r"L(\d+)", frag)
    line = int(m.group(1)) if m else None
    m = FILE_LINE_RE.search(t)
    if m:
        t, line = t[:m.start()], line or int(m.group(1))
    if not t:
        raise ValueError("no path in the link")
    return os.path.normpath(os.path.join(base, os.path.expanduser(t))), line


def file_kind(path, head):
    """"image" by extension; else "markdown" (.md) or "text" when the file's first bytes `head` are
    UTF-8 with no NUL, else "other" (the app saves those to the phone)."""
    ext = os.path.splitext(path)[1].lower()
    if ext in FILE_IMAGE_EXTS:
        return "image"
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head)  # not final: a character cut at the end is fine
    except UnicodeDecodeError:
        return "other"
    if b"\0" in head:
        return "other"
    return "markdown" if ext in (".md", ".markdown") else "text"


def read_file_chunk(path, offset=0):
    """(kind, size, bytes) of a regular file: up to FILE_CHUNK bytes from `offset`. ValueError with
    the reason (without the path) for a missing, unreadable, too big or not regular file."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        raise ValueError("not found")
    except OSError as e:
        raise ValueError(f"can't read it ({e.strerror})")
    if stat.S_ISDIR(st.st_mode):
        raise ValueError("it is a folder")
    if not stat.S_ISREG(st.st_mode):  # a FIFO or device would block or never end
        raise ValueError("not a regular file")
    if st.st_size > FILE_MAX:
        raise ValueError(f"too big ({st.st_size} bytes, max {FILE_MAX})")
    try:
        with open(path, "rb") as f:
            head = f.read(8192)
            f.seek(offset)
            data = f.read(FILE_CHUNK)
    except OSError as e:
        raise ValueError(f"can't read it ({e.strerror})")
    return file_kind(path, head), st.st_size, data


def pane_agent_folder(pane_id):
    """(folder, pid): what links in pane `pane_id` are relative to, the working directory of its agent
    (Claude, pi, Codex, agy: the session's folder), else the pane's current path. `pid` is that agent
    (None without one, or when its folder can't be read): its files are read as it sees them (proc_view)."""
    out = tmux_run("display-message", "-p", "-t", pane_id, "#{pane_pid}\t#{pane_current_path}")
    ppid, _, cwd = out.rstrip("\n").partition("\t")
    pid = find_agent_process(int(ppid), proc_snapshot())[0] if ppid.isdigit() else None
    if pid:
        try:
            return os.readlink(f"/proc/{pid}/cwd"), pid
        except OSError:
            pass
    return cwd, None


def _prompt_text(prompt):
    """A queued prompt as text: a string, or content blocks (text kept, each image as a marker)."""
    if isinstance(prompt, str):
        return prompt.strip()
    parts = []
    for b in prompt if isinstance(prompt, list) else []:
        if isinstance(b, dict) and b.get("type") == "text" and (b.get("text") or "").strip():
            parts.append(b["text"].strip())
        elif isinstance(b, dict) and b.get("type") == "image":
            parts.append("[image]")
    return "\n\n".join(parts)


# "Set model to `Opus 5.6` and saved as your default …", "… for this session only with `xhigh` effort"
SET_MODEL_RE = re.compile(r"Set model to `?(.+?)(?: \(default\))?`?(?= and saved| for this session|</|$)")


class TranscriptNormalizer:
    """Reads a Claude transcript .jsonl file and produces normalized messages."""

    def __init__(self, path):
        self.path = path
        self._tool_messages = {}  # tool_use_id -> message dict (for upsert)
        self._titles = {"custom-title": None, "agent-name": None, "ai-title": None}
        # Conversation tree: entries point at their parent. A rewind (Claude /rewind or an edited
        # message, pi /tree) continues from an older entry; the old branch stays in the file.
        self._parents = {}   # entry uuid -> parent uuid
        self._order = []     # main-chain entry uuids in file order
        self._side = set()   # sidechain (subagent) entries, always shown
        self._reply_ids = {}  # Claude entry uuid -> the message.id of the reply it is part of (its tool results too)
        self.branched = False  # set when a new prompt continued from an older entry
        # (leaf, cut): a Claude rewind seen on screen (rewind_to) ends the branch at `cut` while `leaf`
        # is still the newest entry; cut "" leaves no message
        self.head = None
        self._user_texts = {}  # entry uuid -> your message's text (main chain, newest 500), for rewind_to
        self.last_user = None  # text of the newest user message (anchors pi's live block)
        self.tail_more = False  # set by read_tail(): older messages exist than it returned
        self.queued = []  # Claude: messages typed while it works, not yet delivered (queue-operation lines)
        self.model = None   # the newest model and effort/thinking level the file records (see _note_model)
        self.effort = None
        self.line_errors = []  # exceptions from lines that failed to normalize in the last read (skipped)
        self._ino = None  # the file read_tail read: another one moved over it is reloaded
        self.end_limit = None  # read_tail/read_before: only the file's first end_limit bytes (a Codex base segment)

    def note_entry(self, uuid, parent, sidechain=False, prompt=False):
        """Record an entry's place in the tree. A prompt whose parent is not the newest main-chain
        entry is a rewind (in a real transcript, prompts otherwise always follow the previous line):
        `branched` tells the follower to reload the active branch.

        The parent need not be one this normalizer has seen: after read_tail() only the window's
        entries are known, and a rewind to a message further back points outside it. A prompt with
        no parent, or the first main-chain entry seen, is never a rewind. Any new entry after a rewind
        seen on screen (`head`) reloads too: the follower sent the cut branch."""
        if sidechain:
            self._side.add(uuid)
        else:
            if (prompt and parent and self._order and parent != self._order[-1]) or self._branch_end() != (
                    self._order[-1] if self._order else None):
                self.branched = True
            self._order.append(uuid)
        self._parents[uuid] = parent

    def _branch_end(self):
        """The entry the current branch ends at: the newest, or the cut of a rewind seen on screen."""
        if self.head and self._order and self._order[-1] == self.head[0]:
            return self.head[1]
        return self._order[-1] if self._order else None

    def rewind_to(self, text):
        """Claude's rewind ("Restore conversation", Claude Code 2.1.353) goes back to before one of your
        messages and puts its text back in the input line, writing nothing to the transcript. Given the
        input line's text: the newest message on the current branch with that text (spaces ignored, as
        Claude wraps it) cuts the branch at its parent (`head`). Returns that message's text, else None."""
        key = "".join(text.split())
        u, seen = self._branch_end(), set()
        while key and u and u not in seen:
            seen.add(u)
            if "".join(self._user_texts.get(u, "").split()) == key:
                self.head = (self._order[-1], self._parents.get(u) or "")
                return self._user_texts[u]
            u = self._parents.get(u)
        return None

    def active(self, messages):
        """Only the messages on the current branch: ancestors of the newest entry, or of a rewind's cut
        (plus sidechains and anything not in the tree). A Claude reply with parallel tool calls is one
        entry per block, and goes on from the result written last: the calls after that result's own
        aren't ancestors, so a reply with one entry on the branch is on it whole."""
        if not self._order:
            return messages
        act, u = set(), self._branch_end()
        while u and u not in act:
            act.add(u)
            u = self._parents.get(u)
        replies = {self._reply_ids[u] for u in act if u in self._reply_ids}
        return [m for m in messages
                if m.get("entry") not in self._parents or m["entry"] in act or m["entry"] in self._side
                or self._reply_ids.get(m["entry"]) in replies]

    def _queue_op(self, op, content):
        # No content: a /command or an image; Claude doesn't record its text (None: filled from the screen)
        text = clean_user_text(_prompt_text(content)) if content is not None else None
        # Claude's own notices (a finished agent, a paused watch) wait in the same queue, but the user's
        # messages go first, and a "dequeue" doesn't name what it took: with the notices kept out, it is the
        # oldest message (right for 3873 of 3908 recorded deliveries; with them in, 1181 were wrong).
        if text is not None and text.startswith("<task-notification>"):
            return
        if op == "enqueue":
            self.queued = (self.queued + [text])[-20:]
        elif op == "dequeue":
            self.queued = self.queued[1:]
        elif op == "popAll":  # ↑ on Claude's empty input box took them all back for editing
            self.queued = []
        elif op == "remove":
            q = list(self.queued)
            if text in q:
                q.remove(text)
            elif None in q:  # queued without its text
                q.remove(None)
            elif q:
                q.pop(0)
            self.queued = q

    def get_name(self):
        """Return the session name from title lines."""
        # Priority: custom-title > agent-name > ai-title
        if self._titles["custom-title"]:
            return self._titles["custom-title"]
        if self._titles["agent-name"]:
            return self._titles["agent-name"]
        if self._titles["ai-title"]:
            return self._titles["ai-title"]
        return None

    def _safe_normalize(self, raw_line):
        """normalize_line(), but a line that raises is skipped and its exception kept in
        `line_errors` for the caller to report. A complete line normalizes the same way every time,
        so retrying it would stall the reader on that line for good."""
        try:
            return self.normalize_line(raw_line)
        except Exception as e:
            self.line_errors = (self.line_errors + [e])[-5:]
            return [], []

    def normalize_line(self, raw_line):
        """Parse a single JSONL line and return a list of normalized messages.

        Returns an empty list for lines that should be skipped.
        May also return tool messages that were updated (upserted) by a tool_result.
        """
        line = raw_line.strip()
        if not line:
            return [], []

        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            return [], []
        if not isinstance(obj, dict):
            return [], []
        return self.normalize_obj_tagged(obj)

    def normalize_obj_tagged(self, obj):
        """normalize_obj(), with each new message tagged with the entry it came from."""
        msgs, tools = self.normalize_obj(obj)
        for m in msgs:
            m.setdefault("entry", obj.get("uuid", ""))
            if m["role"] == "user" and m["kind"] == "text" and (m.get("text") or m.get("images")):
                m["text"] = clean_user_text(m["text"])
                self.last_user = m["text"]  # "" for an image on its own
                if m["text"] and not m.get("sidechain"):
                    self._user_texts[m["entry"]] = m["text"]
                    if len(self._user_texts) > 500:
                        del self._user_texts[next(iter(self._user_texts))]
        return msgs, tools

    def _note_model(self, model, effort):
        if isinstance(model, str) and model and not model.startswith("<"):  # "<synthetic>": Claude's own notes
            self.model = model
        if isinstance(effort, str) and effort:
            self.effort = effort

    def _note_set_model(self, obj):
        """Claude's /model and /effort count at once, not from the next reply: what they print is in the file."""
        text = obj.get("content") or (obj.get("message") if isinstance(obj.get("message"), dict) else {}).get("content")
        if not isinstance(text, str) or not text.startswith("<local-command-stdout>Set "):
            return
        text = ANSI_RE.sub("", text[len("<local-command-stdout>"):])
        m = SET_MODEL_RE.match(text)
        if m:  # an effort it doesn't name can differ from the last model's: none is shown until the next reply
            effort = re.search(r"`?(\w+)`? effort\b", text)
            self.model, self.effort = m[1], effort[1] if effort else None
        elif m := re.match(r"Set effort level to `?(\w+)", text):
            self.effort = m[1]

    def normalize_obj(self, obj):
        """normalize_line() for an already parsed Claude transcript record."""
        line_type = obj.get("type")
        if line_type == "assistant" and obj.get("uuid"):  # raw Claude: message.model, and the turn's effort
            model = obj["message"].get("model") if isinstance(obj.get("message"), dict) else None
            self._note_model(model, obj.get("effort"))
            if isinstance(model, str) and model and not model.startswith("<") and "effort" not in obj:
                # Model and effort describe the same (newest) record: a newer record without an effort
                # key must not pair its model with an older record's effort.
                self.effort = None
        elif line_type in ("user", "system"):
            self._note_set_model(obj)
        if obj.get("uuid") and "parentUuid" in obj:  # raw Claude lines; translated pi/Codex records have none
            content = (obj.get("message") or {}).get("content") if isinstance(obj.get("message"), dict) else None
            prompt = line_type == "user" and not obj.get("isMeta") and (
                isinstance(content, str) or any(isinstance(b, dict) and b.get("type") == "text" for b in content or []))
            # A compaction's boundary (no parentUuid, logicalParentUuid) branches like a prompt: rewind's
            # "Summarize from here" summarizes from an older message, so its boundary continues from there
            prompt = prompt or (not obj.get("parentUuid") and bool(obj.get("logicalParentUuid")))
            self.note_entry(obj["uuid"], obj.get("parentUuid") or obj.get("logicalParentUuid"),
                            bool(obj.get("isSidechain")), prompt)
            reply = obj["message"].get("id") if line_type == "assistant" and isinstance(obj.get("message"), dict) else \
                self._reply_ids.get(obj.get("parentUuid")) if isinstance(content, list) and any(
                    isinstance(b, dict) and b.get("type") == "tool_result" for b in content) else None
            if reply:
                self._reply_ids[obj["uuid"]] = reply

        # Title lines: update state but don't produce messages
        if line_type == "custom-title":
            val = obj.get("customTitle")
            if val:
                self._titles["custom-title"] = val
            return [], []
        if line_type == "agent-name":
            val = obj.get("agentName")
            if val:
                self._titles["agent-name"] = val
            return [], []
        if line_type == "ai-title":
            val = obj.get("aiTitle")
            if val:
                self._titles["ai-title"] = val
            return [], []

        # Messages typed while Claude works: queued (shown as pending until delivered). A message
        # taken in mid-turn is written as a queued_command attachment; one sent at the end of the
        # turn ("dequeue") becomes an ordinary user line.
        if line_type == "queue-operation":
            self._queue_op(obj.get("operation"), obj.get("content"))
            return [], []
        if line_type == "attachment":
            a = obj.get("attachment")
            a = a if isinstance(a, dict) else {}
            origin = a.get("origin")
            if a.get("type") == "queued_command" and (a.get("humanTurn") or (isinstance(origin, dict) and origin.get("kind") == "human")):
                prompt, uid = a.get("prompt"), obj.get("uuid", "")
                images = [f"{uid}:{i}" for i, b in enumerate(prompt) if isinstance(b, dict) and b.get("type") == "image"] \
                    if isinstance(prompt, list) else []
                text = _prompt_text([b for b in prompt if not (isinstance(b, dict) and b.get("type") == "image")]
                                    if isinstance(prompt, list) else prompt)
                if images:
                    text = IMAGE_MARK_RE.sub("", text).strip()
                if text or images:
                    m = {"uuid": uid, "t": obj.get("timestamp", ""), "role": "user", "kind": "text",
                         "text": text, "sidechain": bool(obj.get("isSidechain")), "tool": None}
                    if images:
                        m["images"] = images
                    return [m], []
            return [], []

        # Only process user and assistant lines
        if line_type not in ("user", "assistant"):
            return [], []

        # Skip isMeta user lines
        if line_type == "user" and obj.get("isMeta") is True:
            return [], []

        if line_type == "user" and obj.get("promptSource") == "queued":  # delivered: it can't be waiting any more
            text = clean_user_text(_prompt_text((obj.get("message") or {}).get("content")))
            if text in self.queued:
                self.queued = list(self.queued)
                self.queued.remove(text)

        uuid = obj.get("uuid", "")
        timestamp = obj.get("timestamp", "")
        is_sidechain = obj.get("isSidechain", False)
        message = obj.get("message", {})
        content = message.get("content") if isinstance(message, dict) else None

        results = []
        updated_tools = []

        if line_type == "assistant" and isinstance(content, list):
            for idx, block in enumerate(content):
                # One line can carry several blocks; each needs its own id for upserts.
                bid = uuid if idx == 0 else f"{uuid}:{idx}"
                if not isinstance(block, dict):
                    continue
                block_type = block.get("type")
                if block_type == "text":
                    results.append({
                        "uuid": bid,
                        "t": timestamp,
                        "role": "assistant",
                        "kind": "text",
                        "text": block.get("text", ""),
                        "sidechain": bool(is_sidechain),
                        "tool": None,
                    })
                elif block_type == "thinking":
                    if not (block.get("thinking") or "").strip():
                        continue  # thinking stored only as a signature: nothing to show
                    results.append({
                        "uuid": bid + ":thinking",
                        "t": timestamp,
                        "role": "assistant",
                        "kind": "thinking",
                        "text": block.get("thinking", ""),
                        "sidechain": bool(is_sidechain),
                        "tool": None,
                    })
                elif block_type == "tool_use":
                    tool_id = block.get("id", "")
                    tool_name = block.get("name", "")
                    tool_input = block.get("input", {})
                    input_str, input_trunc = truncate(
                        json.dumps(tool_input, indent=2, ensure_ascii=False) if tool_input else "",
                        4096
                    )
                    msg = {
                        "uuid": tool_id,
                        "t": timestamp,
                        "role": "tool",
                        "kind": "tool",
                        "text": "",
                        "sidechain": bool(is_sidechain),
                        "tool": {
                            "name": tool_name,
                            "summary": tool_summary(tool_name, tool_input),
                            "input": input_str,
                            "output": None,
                            "error": False,
                            "truncated": bool(input_trunc),
                        },
                    }
                    self._tool_messages[tool_id] = msg
                    if len(self._tool_messages) > TOOL_KEEP:  # oldest first (insertion order)
                        del self._tool_messages[next(iter(self._tool_messages))]
                    results.append(msg)

        elif line_type == "user":
            if obj.get("isCompactSummary"):  # /compact's summary, shown in Claude's transcript view only
                return [{"uuid": uuid, "t": timestamp, "role": "system", "kind": "notice", "text": "Conversation compacted",
                         "sidechain": bool(is_sidechain), "tool": None}], []
            if isinstance(content, str):
                content = slash_command(content) or content  # a typed /command shows as typed
                out = bash_output(content)
                if out is not None:  # a card of its own, closed: `! cmd` is the bubble before it
                    shown, cut = truncate(out, 8192)
                    return [{"uuid": uuid, "t": timestamp, "role": "tool", "kind": "tool", "text": "", "sidechain": bool(is_sidechain),
                             "tool": {"name": "Output", "summary": next((l.strip() for l in out.split("\n") if l.strip()), "(none)")[:200],
                                      "input": "", "output": shown, "error": False, "truncated": bool(cut)}}], []
                cmd = BASH_INPUT_RE.fullmatch(content)
                content = f"! {cmd[1].strip()}" if cmd else content
                if not is_system_injected(content):
                    results.append({
                        "uuid": uuid,
                        "t": timestamp,
                        "role": "user",
                        "kind": "text",
                        "text": content,
                        "sidechain": bool(is_sidechain),
                        "tool": None,
                    })
            elif isinstance(content, list):
                # A prompt's text blocks and pasted images make one message. Claude's "[Image #N]"
                # placeholders go; the images are listed by id (`<entry uuid>:<block index>`) for the
                # `image` op to fetch.
                texts, images = [], []
                for idx, block in enumerate(content):
                    if not isinstance(block, dict):
                        continue
                    bt = slash_command(block.get("text")) or block.get("text", "") if block.get("type") == "text" else ""
                    if block.get("type") == "text" and not is_system_injected(bt):
                        texts.append(bt)
                    elif block.get("type") == "image":
                        images.append(f"{uuid}:{idx}")
                text = IMAGE_MARK_RE.sub("", "\n\n".join(texts)).strip() if images else "\n\n".join(texts)
                if texts or images:
                    m = {"uuid": uuid, "t": timestamp, "role": "user", "kind": "text", "text": text,
                         "sidechain": bool(is_sidechain), "tool": None}
                    if images:
                        m["images"] = images
                    results.append(m)
                for idx, block in enumerate(content):
                    block_type = block.get("type") if isinstance(block, dict) else None
                    if block_type == "tool_result":
                        tool_use_id = block.get("tool_use_id", "")
                        is_error = block.get("is_error", False)
                        # Extract output text
                        result_content = block.get("content", "")
                        if isinstance(result_content, list):
                            # Array of blocks — extract text blocks
                            texts = []
                            for rb in result_content:
                                if isinstance(rb, dict) and rb.get("type") == "text":
                                    texts.append(rb.get("text", ""))
                            output_text = "\n".join(texts)
                        elif isinstance(result_content, str):
                            output_text = result_content
                        else:
                            output_text = str(result_content) if result_content else ""

                        output_str, output_trunc = truncate(output_text, 8192)

                        # Upsert the matching tool message
                        if tool_use_id in self._tool_messages:
                            tm = self._tool_messages[tool_use_id]
                            if tm["tool"]:
                                tm["tool"]["output"] = output_str
                                tm["tool"]["error"] = bool(is_error)
                                if output_trunc:
                                    tm["tool"]["truncated"] = True
                            updated_tools.append(tm)

        if "parentUuid" in obj:  # raw Claude: its interrupt markers are written as your own message
            for m in results:
                if m["role"] == "user" and not m.get("images") and m["text"].strip() in CLAUDE_INTERRUPTS:
                    m.update(role="system", kind="notice", text="Interrupted")
        return results, updated_tools

    def _adopt(self, norm):
        """read_tail: take over a subclass's own reading state from the normalizer that read the tail."""

    def _size(self, f):
        size = os.fstat(f.fileno()).st_size
        return size if self.end_limit is None else min(size, self.end_limit)

    def read_tail(self, count=50):
        """Read the last ~count messages, reading backwards from the end in 64 KB chunks.

        Returns (messages, end_offset). end_offset is the byte just past the last complete
        line; pass it to read_forward_from() so nothing is skipped or read twice.
        A trailing partial line (Claude mid-write) is left for the forward reader.
        Messages are in chronological order. Afterwards `tail_more` says whether older messages
        exist than the ones returned: the backward read stopped short of the file's start, or
        more than `count` messages were collected.
        """
        self.tail_more = False
        if not os.path.isfile(self.path):
            return [], 0
        with open(self.path, "rb") as f:
            self._ino = os.fstat(f.fileno()).st_ino
            end = _line_start_before(f, self._size(f))
            start = end
            chunk = 64 * 1024
            norm = type(self)(self.path)
            messages = []
            leaf, cut = self.head or (None, None)
            # back to a rewind's cut too, while it holds (its leaf still the newest entry)
            while start > 0 and (len(messages) < count or (cut and norm._order[-1:] == [leaf] and cut not in norm._parents)):
                start = _line_start_before(f, max(0, start - chunk))
                # Re-normalize everything collected so far, in forward order, so tool
                # results pair with tool calls that sit in an earlier chunk.
                norm = type(self)(self.path)
                messages = []
                for line in _lines_between(f, start, end):
                    msgs, _ = norm._safe_normalize(line.decode(errors="replace"))
                    messages.extend(msgs)
                chunk *= 2
        self._tool_messages = norm._tool_messages
        self._titles.update(norm._titles)
        self._parents, self._order, self._side = norm._parents, norm._order, norm._side
        self._reply_ids = norm._reply_ids
        self._user_texts = norm._user_texts
        norm.head = self.head
        self.last_user = norm.last_user
        self.queued = norm.queued
        self.model, self.effort = norm.model, norm.effort
        self.line_errors = norm.line_errors
        self._adopt(norm)
        messages = norm.active(messages)
        self.tail_more = start > 0 or len(messages) > count
        return messages[-count:], end

    def read_forward_from(self, offset):
        """Read complete lines appended since offset.

        Returns (messages, updated_tools, new_offset). A trailing partial line is left
        for the next call (new_offset stops at the last newline).
        """
        self.line_errors = []
        if not os.path.isfile(self.path):
            return [], [], offset
        with open(self.path, "rb") as f:
            st = os.fstat(f.fileno())
            size = st.st_size
            # rewritten shorter (agy compacts its transcript), or replaced: the caller reloads
            # shortcut: one rewritten in place no shorter isn't noticed; compare contents if an agent turns out to do that
            if size < offset or self._ino not in (None, st.st_ino):
                self.branched = True
            if size <= offset:
                return [], [], offset
            f.seek(offset)
            data = f.read(size - offset)
        cut = data.rfind(b"\n") + 1
        if cut == 0:
            return [], [], offset
        new_messages = []
        updated_tools = []
        for line in data[:cut].splitlines():
            msgs, tools = self._safe_normalize(line.decode(errors="replace"))
            new_messages.extend(msgs)
            updated_tools.extend(tools)
        return new_messages, updated_tools, offset + cut

    def read_before(self, before_uuid, limit=50):
        """Read `limit` messages chronologically before the message with `before_uuid`.

        Returns (messages, more).

        Reads backwards from the end like read_tail(), widening the window until it holds
        before_uuid with more than `limit` messages ahead of it (or reaches the file's start),
        so a page near the end doesn't parse the whole file. Restricting the branch filter to a
        window is exact: parents are always written before their children, so the current
        branch's chain, once it leaves the window, never comes back into it. (A reply the window's
        start cuts through may miss calls, but only ahead of the window's first message on the branch,
        so never inside a page.)
        Not found: the last `limit` messages (this reads the whole file).
        """
        if not os.path.isfile(self.path):
            return [], False
        with open(self.path, "rb") as f:
            end = _line_start_before(f, self._size(f))
            start = end
            chunk = 64 * 1024
            while True:
                start = _line_start_before(f, max(0, start - chunk))
                norm = type(self)(self.path)
                window = []
                for line in _lines_between(f, start, end):
                    msgs, _ = norm._safe_normalize(line.decode(errors="replace"))
                    window.extend(msgs)
                norm.head = self.head
                window = norm.active(window)
                idx = next((i for i, m in enumerate(window) if m["uuid"] == before_uuid), None)
                if start == 0 or (idx is not None and idx > limit):
                    break
                chunk *= 2

        if idx is None:
            return window[-limit:], len(window) > limit
        first = max(0, idx - limit)
        return window[first:idx], first > 0


def _pi_text(content):
    """pi content (a string or text/image blocks) as Claude-style content."""
    if isinstance(content, str):
        return content
    return [b for b in content if isinstance(b, dict) and b.get("type") == "text"] if isinstance(content, list) else ""


# pi's built-in tool names, mapped to Claude's so tool summaries work.
PI_TOOL_NAMES = {"bash": "Bash", "read": "Read", "write": "Write", "edit": "Edit", "grep": "Grep",
                 "find": "Glob", "ls": "Glob"}


def pi_to_claude(obj):
    """Translate one pi session entry into the Claude transcript records it corresponds to.

    pi `message` entries hold user / assistant / toolResult / bashExecution / custom messages;
    content blocks are text, thinking, toolCall and image. Everything else (system prompts,
    model changes, usage, labels, compaction bookkeeping) has nothing for the chat view.
    """
    t = obj.get("type")
    base = {"uuid": obj.get("id", ""), "timestamp": obj.get("timestamp", "")}
    if t == "session_info":
        return [{"type": "custom-title", "customTitle": obj.get("name")}] if obj.get("name") else []
    if t == "custom_message" and obj.get("display"):
        return [{**base, "type": "user", "message": {"role": "user", "content": _pi_text(obj.get("content"))}}]
    if t != "message":
        return []
    m = obj.get("message")
    if not isinstance(m, dict):
        return []
    role = m.get("role")
    if role == "user":
        return [{**base, "type": "user", "message": {"role": "user", "content": _pi_text(m.get("content"))}}]
    if role == "custom" and m.get("display"):
        return [{**base, "type": "user", "message": {"role": "user", "content": _pi_text(m.get("content"))}}]
    if role == "assistant":
        blocks = []
        for b in m.get("content") or []:
            if not isinstance(b, dict):
                continue
            if b.get("type") in ("text", "thinking"):
                blocks.append(b)
            elif b.get("type") == "toolCall":
                name = b.get("name", "")
                blocks.append({"type": "tool_use", "id": b.get("id", ""), "name": PI_TOOL_NAMES.get(name, name),
                               "input": b.get("arguments") or {}})
        if m.get("stopReason") in ("error", "aborted") and m.get("errorMessage"):
            blocks.append({"type": "text", "text": f"⚠ {m['errorMessage']}"})
        return [{**base, "type": "assistant", "message": {"role": "assistant", "content": blocks}}] if blocks else []
    if role == "toolResult":
        return [{**base, "type": "user", "message": {"role": "user", "content": [{
            "type": "tool_result", "tool_use_id": m.get("toolCallId", ""),
            "content": _pi_text(m.get("content")), "is_error": bool(m.get("isError"))}]}}]
    if role == "bashExecution":  # a `!command` the user ran: a Bash card with its output
        tid = obj.get("id", "") + ":bash"
        out = m.get("output") or ""
        if m.get("exitCode") not in (0, None):
            out += f"\n(exit {m['exitCode']})"
        return [
            {**base, "type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": m.get("command", "")}}]}},
            {**base, "uuid": base["uuid"] + ":out", "type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": out,
                 "is_error": m.get("exitCode") not in (0, None)}]}},
        ]
    return []


def _codex_texts(content):
    return "\n".join(c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("text"))


def _codex_card(base, iid, name, inp, out, err):
    """A Codex tool call as Claude records: the tool_use and its tool_result."""
    return [
        {**base, "type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": iid, "name": name, "input": inp}]}},
        {**base, "uuid": iid + ":out", "type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": iid, "content": out, "is_error": err}]}},
    ]


def codex_to_claude(obj):
    """Translate one record of a paginated-history Codex rollout (session_meta `history_mode`
    "paginated", or none: before 0.172) into the Claude transcript records it corresponds to.

    Only `event_msg` / `item_completed` items are used: they are what Codex's own interface shows
    (UserMessage, AgentMessage, Reasoning summaries, CommandExecution, FileChange, McpToolCall,
    WebSearch, ContextCompaction). The model-level `response_item` records repeat them with prompts
    and tool plumbing. Checked against codex-cli 0.172 and 0.177.
    """
    if obj.get("type") != "event_msg":
        return []
    p = obj.get("payload") or {}
    if p.get("type") != "item_completed":
        return []
    it = p.get("item") or {}
    kind, iid = it.get("type"), it.get("id", "")
    base = {"uuid": iid, "timestamp": obj.get("timestamp", "")}
    if kind == "ContextCompaction":  # /compact, or Codex compacting on its own: a notice
        return [{**base, "type": "user", "isCompactSummary": True, "message": {"role": "user", "content": ""}}]
    if kind == "UserMessage":
        content = it.get("content") if isinstance(it.get("content"), list) else []
        if any(isinstance(c, dict) and c.get("type") == "local_image" for c in content):
            # One block per content entry, so an image's id (`<item id>:<index>`) indexes the item's
            # content (codex_image looks it up there).
            blocks = [{"type": "text", "text": c.get("text") or ""} if isinstance(c, dict) and c.get("type") == "text"
                      else {"type": "image"} if isinstance(c, dict) and c.get("type") == "local_image"
                      else {"type": "other"} for c in content]
            return [{**base, "type": "user", "message": {"role": "user", "content": blocks}}]
        text = _codex_texts(content)
        return [{**base, "type": "user", "message": {"role": "user", "content": text}}] if text else []
    if kind == "AgentMessage":
        text = _codex_texts(it.get("content"))
        return [{**base, "type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}] if text else []
    if kind == "Reasoning":
        text = "\n".join(t for t in it.get("summary_text") or [] if isinstance(t, str))
        return [{**base, "type": "assistant", "message": {"role": "assistant", "content": [{"type": "thinking", "thinking": text}]}}] if text.strip() else []
    if kind == "CommandExecution":
        cmd = it.get("command") or []
        cmd = cmd[2] if len(cmd) == 3 and cmd[1] in ("-lc", "-c") else " ".join(map(str, cmd)) if isinstance(cmd, list) else str(cmd)
        name, inp = "Bash", {"command": cmd}
        out = it.get("aggregated_output") or ""
        err = it.get("exit_code") not in (0, None) or it.get("status") == "failed"
        if it.get("exit_code") not in (0, None):
            out += f"\n(exit {it['exit_code']})"
    elif kind == "FileChange":
        changes = it.get("changes")
        paths = [c.get("path") for c in changes if isinstance(c, dict) and c.get("path")] if isinstance(changes, list) \
            else list(changes) if isinstance(changes, dict) else []
        name, inp = "Edit", {"file_path": ", ".join(paths), "changes": changes}
        out, err = it.get("status") or "", it.get("status") == "failed"
    elif kind == "McpToolCall":
        name = ".".join(x for x in (it.get("server"), it.get("tool")) if x) or "MCP"
        inp = it.get("arguments") if isinstance(it.get("arguments"), dict) else {"arguments": it.get("arguments")}
        res = it.get("result")
        out, err = (res if isinstance(res, str) else json.dumps(res, ensure_ascii=False) if res is not None else ""), bool(it.get("error"))
    elif kind == "WebSearch":
        name, inp, out, err = "WebSearch", {"query": it.get("query", "")}, "", False
    else:
        return []
    return _codex_card(base, iid, name, inp, out, err)


def _codex_line_id(line):
    """A message id for a legacy rollout record, which has none of its own: from the line itself (a
    rollout only grows, so the same line always gets the same id). Hex, as image ids require."""
    return hashlib.sha1(line.strip().encode()).hexdigest()[:24]


def codex_legacy_to_claude(obj, uid):
    """Translate one record of a legacy-history Codex rollout (session_meta `history_mode` "legacy")
    into the Claude records it corresponds to.

    Codex 0.177 still writes this format for a thread whose client asked for it (the app-server's
    historyMode; seen: a thread Claude Code's Codex plugin started). It has no item_completed items: its
    event_msg records are what Codex shows. user_message (text; its `local_images` and `images` are
    the images, whose data is in the model-level message just before it), agent_message,
    agent_reasoning, mcp_tool_call_end, web_search_end, patch_apply_end, context_compacted. Commands
    have no records of their own here; CodexNormalizer reads them from the exec scripts. `uid`: the
    message id (_codex_line_id). Checked against codex-cli 0.177.
    """
    if obj.get("type") != "event_msg":
        return []
    p = obj.get("payload") or {}
    t = p.get("type")
    base = {"uuid": uid, "timestamp": obj.get("timestamp", "")}
    text = p.get("message") if t in ("user_message", "agent_message") else p.get("text")
    text = text if isinstance(text, str) else ""
    if t == "user_message":
        n = sum(len(p[k]) for k in ("local_images", "images") if isinstance(p.get(k), list))
        content = [{"type": "image"} for _ in range(n)] + [{"type": "text", "text": text}] if n else text
        return [{**base, "type": "user", "message": {"role": "user", "content": content}}] if text or n else []
    if t == "agent_message":
        return [{**base, "type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}] if text else []
    if t == "agent_reasoning":
        return [{**base, "type": "assistant", "message": {"role": "assistant", "content": [{"type": "thinking", "thinking": text}]}}]
    if t == "context_compacted":
        return [{**base, "type": "user", "isCompactSummary": True, "message": {"role": "user", "content": ""}}]
    iid = p.get("call_id") if isinstance(p.get("call_id"), str) and p.get("call_id") else uid
    if t == "mcp_tool_call_end":
        inv = p.get("invocation") if isinstance(p.get("invocation"), dict) else {}
        name = ".".join(x for x in (inv.get("server"), inv.get("tool")) if isinstance(x, str) and x) or "MCP"
        inp = inv.get("arguments") if isinstance(inv.get("arguments"), dict) else {"arguments": inv.get("arguments")}
        res = p.get("result") if isinstance(p.get("result"), dict) else {}
        ok = res.get("Ok") if isinstance(res.get("Ok"), dict) else None
        if ok is not None:
            out = "\n".join(c.get("text", "") for c in ok.get("content") or [] if isinstance(c, dict) and c.get("type") == "text")
            err = bool(ok.get("isError"))
        else:
            out, err = str(res.get("Err", "")), True
    elif t == "web_search_end":  # action: search {query | queries}, open_page {url}, find_in_page {url, pattern}
        a = p.get("action") if isinstance(p.get("action"), dict) else {}
        query = p.get("query") or a.get("query") or "; ".join(q for q in a.get("queries") or [] if isinstance(q, str))
        name, inp = ("WebSearch", {"query": query}) if query or not a.get("url") else \
            ("WebFetch", {"url": a["url"], **({"pattern": a["pattern"]} if a.get("pattern") else {})})
        out, err = "", False
    elif t == "patch_apply_end":
        changes = p.get("changes") if isinstance(p.get("changes"), dict) else {}
        adds = all(isinstance(c, dict) and c.get("type") == "add" for c in changes.values())
        name, inp = "Write" if changes and adds else "Edit", {"file_path": ", ".join(changes), "changes": changes}
        err = p.get("success") is False
        out = (p.get("stderr") if err else p.get("stdout")) or ""
    else:
        return []
    return _codex_card(base, iid, name, inp, out, err)


def _codex_script_text(out):
    """An exec script's result (a custom_tool_call_output's, or its `wait` call's) as a card's output:
    (text, failed). A list holds a header ("Script completed|failed|terminated\\nWall time …\\nOutput:"),
    then an input_text per text() call; an exec_command result is a JSON chunk ({"chunk_id", "output",
    "exit_code"…}), shown as its output, with "(exit N)" when it failed. A string: the script ended
    without one ("aborted by user after 7.8s")."""
    if isinstance(out, str):
        return out, True
    texts = [c["text"] for c in out if isinstance(c, dict) and isinstance(c.get("text"), str)] if isinstance(out, list) else []
    failed = False
    if texts and texts[0].startswith("Script "):
        failed, texts = not texts[0].startswith("Script completed"), texts[1:]
    parts = []
    for t in texts:
        try:
            j = json.loads(t) if t.startswith("{") else None
        except ValueError:
            j = None
        if isinstance(j, dict) and "chunk_id" in j and isinstance(j.get("output"), str):
            code = j.get("exit_code")
            parts.append(j["output"].rstrip("\n") + (f"\n(exit {code})" if code not in (0, None) else ""))
            failed = failed or code not in (0, None)
        elif t.strip() != "{}":  # apply_patch's result
            parts.append(t)
    return "\n".join(p for p in parts if p), failed


def codex_segment_file(near, seg_id):
    """The rollout file of thread or segment `seg_id`: a thread's first file is
    rollout-<time>-<thread>.jsonl, a later segment rollout-<time>-<thread>_<segment>.jsonl. Looked for
    beside `near`, then in every date folder of the sessions directory `near` is in."""
    if not re.fullmatch(r"[0-9A-Za-z-]{8,64}", seg_id):
        return None
    pat = f"rollout-*[-_]{seg_id}.jsonl"
    hits = glob.glob(os.path.join(glob.escape(os.path.dirname(near)), pat))
    if not hits and "/sessions/" in near:
        root = near[:near.rindex("/sessions/") + len("/sessions")]
        hits = glob.glob(os.path.join(glob.escape(root), "*", "*", "*", pat))
    return sorted(hits)[0] if hits else None


def _codex_image_record(mm, stop, uid, idx):
    """(start of the line, n) for image `idx` of the user message with id `uid` in a mapped rollout:
    the line holding it and which input_image of the model-level message before it is its data.
    A paginated rollout: the UserMessage item `uid`, whose content[idx] is a local_image (the n-th).
    A legacy one: the user_message whose line has that id (_codex_line_id); its images come first,
    so idx is n. (None, 0) when not in this file."""
    at = mm.rfind(f'"id":"{uid}"'.encode(), 0, stop)
    if at >= 0:
        start = mm.rfind(b"\n", 0, at) + 1
        end = mm.find(b"\n", at)
        rec = json.loads(mm[start:end if end >= 0 else len(mm)])
        item = (rec.get("payload") or {}).get("item") if isinstance(rec, dict) else None
        item = item if isinstance(item, dict) else {}
        content = item.get("content") if isinstance(item.get("content"), list) else []
        if item.get("type") != "UserMessage" or idx >= len(content) or not isinstance(content[idx], dict) \
                or content[idx].get("type") != "local_image":
            raise ValueError("image not found")
        return start, sum(1 for c in content[:idx] if isinstance(c, dict) and c.get("type") == "local_image")
    while (at := mm.rfind(b'"type":"user_message"', 0, stop)) >= 0:
        start = mm.rfind(b"\n", 0, at) + 1
        end = mm.find(b"\n", at)
        line = mm[start:end if end >= 0 else len(mm)].decode(errors="replace")
        if _codex_line_id(line) == uid:
            p = json.loads(line).get("payload") or {}
            if idx >= sum(len(p[k]) for k in ("local_images", "images") if isinstance(p.get(k), list)):
                raise ValueError("image not found")
            return start, idx
        stop = start
    return None, 0


def codex_image(path, uid, idx):
    """(base64 data, media type) of image `idx` of Codex user message `uid`, from the rollout `path`
    or a segment it continues (_codex_image_record finds it). The message holds only the image's
    path (never read); the data is in the model-level user message written just before it, as its
    n-th input_image data URL."""
    import mmap
    for seg, cap in reversed(CodexNormalizer(path)._chain()):
        with open(seg, "rb") as f:
            if os.fstat(f.fileno()).st_size == 0:
                continue
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                stop = len(mm) if cap is None else min(cap, len(mm))
                start, n = _codex_image_record(mm, stop, uid, idx)
                if start is None:
                    continue
                for _ in range(20):  # the lines before the item, newest first
                    if start == 0:
                        break
                    end, start = start - 1, mm.rfind(b"\n", 0, start - 1) + 1
                    if b'"input_image"' not in mm[start:end]:
                        continue
                    rec = json.loads(mm[start:end])
                    p = rec.get("payload") if isinstance(rec, dict) and isinstance(rec.get("payload"), dict) else {}
                    urls = [c.get("image_url") for c in p.get("content") or []
                            if isinstance(c, dict) and c.get("type") == "input_image"]
                    m = re.match(r"data:([\w.+/-]+);base64,(.*)", urls[n] if n < len(urls) and isinstance(urls[n], str) else "", re.S)
                    if p.get("role") == "user" and m:
                        return m.group(2), m.group(1)
                raise ValueError("image not found")
    raise ValueError("image not found")


class CodexNormalizer(TranscriptNormalizer):
    """TranscriptNormalizer for Codex rollout files. Two formats, by the file's session_meta
    `history_mode`: paginated (and older files without one) is read from its item_completed items
    (codex_to_claude), legacy from its event_msg records (codex_legacy_to_claude). One source per
    kind, so nothing shows twice: the model-level response_item messages (which repeat your text and
    the replies, and carry developer and system text) are never shown.

    A rewind or fork starts a new segment file whose session_meta `history_base` names the segment it
    continues (`thread_id`: a thread or segment id) and how much of it (`end_byte_offset`); that one
    may continue another. read_tail and read_before read through this chain (_chain).

    Commands run in an exec script (a `custom_tool_call` "exec", written when it starts; its result is
    the `custom_tool_call_output`). Paginated: Codex writes each command only once it completes (an
    item_completed CommandExecution) and hides it on screen while it runs, so the script's commands
    are shown as running cards (output None) until a CommandExecution with the same command fills
    them. Legacy: there are no CommandExecution records; a script that runs commands is one Bash
    card, filled by the script's result. Either way "Script running with cell ID <cell>" is no result:
    the script yielded and goes on; a `wait` function_call on that cell gets the result later. An
    interrupted turn (`turn_aborted`) is a notice, "Interrupted"; a compaction, "Conversation
    compacted"."""

    KEEP = ('"item_completed"', '"turn_context"', '"thread_settings_applied"', '"turn_aborted"', '"custom_tool_call',
            '"function_call', '"user_message"', '"agent_message"', '"agent_reasoning"', '"mcp_tool_call_end"',
            '"web_search_end"', '"patch_apply_end"', '"context_compacted"')

    def __init__(self, path):
        super().__init__(path)
        self.legacy = _codex_meta(path).get("history_mode") == "legacy"
        self._running = []  # paginated: [(call id, command, card uuid)]: commands a script started, not completed yet
        self._cells = {}  # cell id -> the exec call that yielded it ("Script running with cell ID …")
        self._waits = {}  # wait call id -> the exec call it waits on

    def _adopt(self, norm):
        self._running, self._cells, self._waits = norm._running, norm._cells, norm._waits

    def _chain(self):
        """[(path, byte limit)], oldest first: the segments this file continues, then the file itself
        (limit None)."""
        out, path, limit = [], self.path, None
        while path and len(out) < 64 and all(path != p for p, _ in out):
            out.insert(0, (path, limit))
            base = _codex_meta(path).get("history_base")
            tid = base.get("thread_id") if isinstance(base, dict) else None
            limit = base.get("end_byte_offset") if isinstance(base, dict) else None
            path = codex_segment_file(path, tid) if isinstance(tid, str) and isinstance(limit, int) else None
        return out

    def read_tail(self, count=50):
        chain = self._chain()
        if len(chain) == 1:
            return super().read_tail(count)
        parts, have, more = [], 0, False  # (normalizer, messages, end offset), newest segment first
        for i, (path, limit) in enumerate(reversed(chain)):
            n = CodexNormalizer(path)
            n.end_limit = limit
            msgs, end = TranscriptNormalizer.read_tail(n, count - have)
            parts.append((n, msgs, end))
            have += len(msgs)
            if n.tail_more or have >= count:
                more = n.tail_more or i + 1 < len(chain)
                break
        newest = parts[0][0]
        self._tool_messages = newest._tool_messages
        self._adopt(newest)
        self.last_user = next((n.last_user for n, _, _ in parts if n.last_user), None)
        self.model, self.effort = next(((n.model, n.effort) for n, _, _ in parts if n.model), (None, None))
        self.line_errors = [e for n, _, _ in parts for e in n.line_errors][-5:]
        self.tail_more = more
        return [m for _, msgs, _ in reversed(parts) for m in msgs][-count:], parts[0][2]

    def read_before(self, before_uuid, limit=50):
        chain = self._chain()
        if len(chain) == 1:
            return super().read_before(before_uuid, limit)
        older, found = [], False
        for path, cap in reversed(chain):
            n, msgs = CodexNormalizer(path), []
            with open(path, "rb") as f:
                size = os.fstat(f.fileno()).st_size
                for line in _lines_between(f, 0, _line_start_before(f, size if cap is None else min(cap, size))):
                    msgs.extend(n._safe_normalize(line.decode(errors="replace"))[0])
            if not found:
                idx = next((i for i, m in enumerate(msgs) if m["uuid"] == before_uuid), None)
                if idx is None:
                    continue
                found, msgs = True, msgs[:idx]
            older = msgs + older
            if len(older) > limit:
                break
        return older[-limit:], len(older) > limit

    def normalize_line(self, raw_line):
        line = raw_line.strip()
        if not line or not any(k in line for k in self.KEEP):  # skip the many other records before parsing
            return [], []
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            return [], []
        if not isinstance(obj, dict):
            return [], []
        p = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
        if obj.get("type") == "turn_context":  # each turn's model and effort
            self._note_model(p.get("model"), p.get("effort"))
            if not p.get("effort"):
                self.effort = None  # a model without effort levels: not the previous turn's
            return [], []
        if p.get("type") == "thread_settings_applied" and isinstance(p.get("thread_settings"), dict):
            s = p["thread_settings"]  # /model mid-session, before the next turn starts
            self._note_model(s.get("model"), s.get("reasoning_effort"))
            return [], []
        if p.get("type") == "turn_aborted":
            uid = f"{p.get('turn_id') or obj.get('timestamp', '')}:aborted"
            return [{"uuid": uid, "entry": uid, "t": obj.get("timestamp", ""), "role": "system", "kind": "notice",
                     "text": "Interrupted", "sidechain": False, "tool": None}], []
        ts, cid, kind = obj.get("timestamp", ""), p.get("call_id"), p.get("type")
        if kind == "custom_tool_call":
            cmds = [c for c in (_js_string(lit) for lit in CODEX_EXEC_RE.findall(p.get("input") or "")) if isinstance(c, str)] \
                if isinstance(p.get("input"), str) else []
            if self.legacy:  # no CommandExecution records follow: one card for the script, filled by its result
                recs = [{"uuid": cid, "timestamp": ts, "type": "assistant", "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "id": cid, "name": "Bash", "input": {"command": "\n".join(cmds)}}]}}] if cmds else []
            else:
                recs = []
                for n, cmd in enumerate(cmds):
                    tid = f"{cid}:{n}"
                    self._running = (self._running + [(cid, cmd, tid)])[-20:]
                    recs.append({"uuid": tid, "timestamp": ts, "type": "assistant", "message": {"role": "assistant", "content": [
                        {"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": cmd}}]}})
        elif kind == "function_call" and p.get("name") == "wait":  # waits on a yielded exec script: its result is the script's
            try:
                cell = json.loads(p.get("arguments") or "{}").get("cell_id")
            except (ValueError, AttributeError):
                cell = None
            if cell in self._cells:
                self._waits = dict(list(self._waits.items())[-50:] + [(cid, self._cells[cell])])
            recs = []
        elif kind == "custom_tool_call_output" or (kind == "function_call_output" and cid in self._waits):
            recs = self._script_result(self._waits.get(cid, cid), p.get("output"), ts)
        elif kind == "function_call" and self.legacy:  # another tool the model called directly (clock.sleep, …)
            try:
                args = json.loads(p.get("arguments") or "{}")
            except ValueError:
                args = p.get("arguments")
            name = ".".join(x for x in (p.get("namespace"), p.get("name")) if isinstance(x, str) and x) or "tool"
            recs = [{"uuid": cid, "timestamp": ts, "type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": cid, "name": name, "input": args if isinstance(args, dict) else {"arguments": args}}]}}]
        elif kind == "function_call_output" and self.legacy:
            out = p.get("output")
            text = out if isinstance(out, str) else "\n".join(
                c.get("text", "") for c in out if isinstance(c, dict) and isinstance(c.get("text"), str)) if isinstance(out, list) else ""
            recs = [{"uuid": f"{cid}:out", "timestamp": ts, "type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": cid, "content": text, "is_error": False}]}}]
        elif self.legacy:
            recs = codex_legacy_to_claude(obj, _codex_line_id(line))
        else:
            recs = codex_to_claude(obj)
            use = recs[0]["message"]["content"][0] if len(recs) == 2 else {}
            started = [r for r in self._running if r[1] == use["input"].get("command")] if use.get("name") == "Bash" else []
            if started:  # the running card gets this result; no second card. An aborted run (its card an error) last
                started = min(started, key=lambda r: ((self._tool_messages.get(r[2]) or {}).get("tool") or {}).get("error", False))
                self._running.remove(started)
                recs[1]["message"]["content"][0]["tool_use_id"] = started[2]
                recs = recs[1:]
        msgs, tools = [], []
        for rec in recs:
            m, t = self.normalize_obj_tagged(rec)
            msgs.extend(m)
            tools.extend(t)
        return msgs, tools

    def _script_result(self, call, out, ts):
        """Claude records for the result of exec script `call` (its custom_tool_call_output, or the
        output of a `wait` on it). "Script running with cell ID <cell>": the script yielded (a steer
        came in, or yield_time_ms passed) and goes on running: no result yet; a wait on that cell will
        have it. Legacy: the script's card gets the result. Paginated: the commands' CommandExecutions
        fill their cards; a script that ended without completing ("aborted by user after 7.8s",
        "Script failed") marks its cards still running as errors, and they stay listed as running,
        since an interrupted command often completes later and still fills its card."""
        head = out if isinstance(out, str) else next(
            (c["text"] for c in out if isinstance(c, dict) and isinstance(c.get("text"), str)), "") if isinstance(out, list) else ""
        m = re.match(r"Script running with cell ID (\S+)", head)
        if m:
            self._cells = dict(list(self._cells.items())[-50:] + [(m.group(1), call)])
            return []
        text, failed = _codex_script_text(out)
        if self.legacy:
            return [{"uuid": f"{call}:out", "timestamp": ts, "type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": call, "content": text, "is_error": failed}]}}]
        if not isinstance(out, str) and (not head.startswith("Script ") or head.startswith("Script completed")):
            return []
        return [{"uuid": tid + ":out", "timestamp": ts, "type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tid, "content": text, "is_error": True}]}}
            for c, _, tid in self._running if c == call]


# A command in Codex's exec script: tools.exec_command({cmd:"<JS string>", …}), double- or single-quoted.
# shortcut: a template-literal cmd isn't read: no running card (paginated: it still gets its card when it
# completes; legacy: the script gets no card). Upgrade if Codex's scripts start using them.
CODEX_EXEC_RE = re.compile(r'''exec_command\(\s*\{\s*["']?cmd["']?\s*:\s*("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*')''')


def _js_string(lit):
    """The value of a JavaScript string literal, double- (as JSON) or single-quoted; None if unreadable."""
    if lit.startswith("'"):
        lit = '"' + re.sub(r'\\(.)|"', lambda m: '\\"' if m.group(0) == '"' else "'" if m.group(1) == "'" else m.group(0),
                           lit[1:-1]) + '"'
    try:
        return json.loads(lit)
    except ValueError:
        return None


AGY_TOOLS = {"run_command": ("Bash", "CommandLine", "command"), "read_file": ("Read", "Path", "file_path"),
             "write_file": ("Write", "Path", "file_path"), "edit_file": ("Edit", "Path", "file_path")}
# shortcut: only the tools seen in agy 1.5.8 tests are mapped to Claude's cards; others keep their name
# and get the generic summary (their first string argument). Map more as they show up.
AGY_STAMP_RE = re.compile(r"^(?:(?:Created|Completed) At: [^\n]*\n)+")
AGY_REQUEST_RE = re.compile(r"<USER_REQUEST>\n?(.*?)\n?</USER_REQUEST>", re.S)
AGY_MODEL_RE = re.compile(r"changed setting `Model Selection` from .*? to (.+?)\. ")
AGY_EXIT_RE = re.compile(r"^Command exited with code (-?\d+)\.", re.M)
AGY_IMAGE_RE = re.compile(r"s(\d+)(?:\.(\d+))?:(\d+)")
AGY_TASK_RE = re.compile(r"running as a background task with task id: (\S+)")
AGY_SENDER_RE = re.compile(r"^\[Message\] [^\n]*?\bsender=(\S+)[^\n]*\n?", re.M)


def agy_uid(obj):
    """A step's message id: `s<step index>.<its created_at, digits only>`. After /rewind agy reuses step
    indexes (the new step 36 follows the abandoned 97), so the index alone isn't unique."""
    stamp = re.sub(r"\D", "", obj["created_at"]) if isinstance(obj.get("created_at"), str) else ""
    return f"s{obj['step_index']}" + (f".{stamp}" if stamp else "")


def agy_footer(plain):
    """(model, effort) from agy's footer, the right end of its bottom row: "auto · Gemini 4 Neon · medium"
    (mode · model · effort; no mode while a menu is up; effort None if it shows none). None when the
    bottom row isn't one (agy has exited, it is still starting)."""
    last = next((r for r in reversed(plain) if r.strip()), "")
    parts = re.split(r"\s{2,}", last.strip())[-1].split(" · ")
    mode = r"[a-z]+(?:-[a-z]+)*"  # auto, plan, default, accept-edits
    had_mode = len(parts) > 1 and re.fullmatch(mode, parts[0]) is not None
    if had_mode:
        parts = parts[1:]
    # Later segments ("1 task(s) running") are ignored; a lone model counts only after a mode.
    if (len(parts) < 2 and not had_mode) or re.fullmatch(mode, parts[0]) or "…" in parts[0] \
            or not re.search(r"[A-Z0-9]", parts[0]):
        return None
    return parts[0], parts[1] if len(parts) > 1 and re.fullmatch(r"[a-z]+", parts[1]) else None


def agy_db_max(path):
    """The newest step index in the conversation database of an agy transcript at `path`
    (<data>/brain/<id>/.system_generated/logs/transcript_full.jsonl → <data>/conversations/<id>.db),
    read-only (agy has it open); -1 when it has no steps, None when it can't be read."""
    import sqlite3
    from urllib.parse import quote
    conv = os.path.dirname(os.path.dirname(os.path.dirname(path)))
    db = os.path.join(os.path.dirname(os.path.dirname(conv)), "conversations", os.path.basename(conv) + ".db")
    if not os.path.isfile(db):
        return None
    try:
        c = sqlite3.connect(f"file:{quote(db)}?mode=ro", uri=True, timeout=0.5)
        try:
            n = c.execute("SELECT max(idx) FROM steps").fetchone()[0]
        finally:
            c.close()
    except sqlite3.Error:
        return None
    return -1 if n is None else n


def agy_media(obj):
    """A USER_INPUT step's images: its `media` entries with a string uri and an image/* mime_type."""
    media = obj.get("media") if isinstance(obj.get("media"), list) else []
    return [x for x in media if isinstance(x, dict) and isinstance(x.get("uri"), str)
            and isinstance(x.get("mime_type"), str) and x["mime_type"].startswith("image/")]


class AgyNormalizer(TranscriptNormalizer):
    """TranscriptNormalizer for agy's transcript_full.jsonl: one record per step (`step_index`).

    USER_INPUT is your message (the text inside <USER_REQUEST>; `media` are its images; a
    <USER_SETTINGS_CHANGE> for `Model Selection` gives the model and effort). PLANNER_RESPONSE is a
    reply: `thinking`, `content` and `tool_calls` (no ids: each gets `s<step>:call<n>`). The steps after
    it (GENERIC and the like, empty or not) are those calls' results, in order. A call whose result
    says RUNNING went to the background (task id `<conversation>/task-<step>`): its card stays running
    until a SYSTEM_MESSAGE from that task (`sender=<task id>`) fills it in. Other SYSTEM_MESSAGE steps
    are agy's own notes and are skipped. Calls with no result when your next message comes (you
    pressed Esc on the approval: agy writes nothing for them) are marked cancelled. Checked against
    agy 1.5.8.

    /rewind leaves the abandoned steps in the file and appends the new ones, from your new message
    on, reusing their indexes (… 96, 97, 36, 37). The current branch is a stack of steps: a message
    whose index is at or below its top, or any step whose index is on it already, pops the steps it
    replaces (`branched`). Any other step just goes on top, so one written late (a lower index, not on
    the stack yet) is never taken for a rewind. agy writes a rewind only with the next step, but cuts
    its database at once: db_cut."""

    def __init__(self, path):
        super().__init__(path)
        self._calls = []  # (id, card name) of the last reply's tool calls still waiting for a result
        self._branch = []  # (step index, id) of the current branch's steps, oldest first
        self._tasks = {}  # background task id -> (id, card name) of its call, until the task reports

    def _adopt(self, norm):
        self._calls = norm._calls  # a pane opened mid-command: its result comes in the forward read
        self._branch = norm._branch
        self._tasks = norm._tasks

    def db_cut(self, floor=None):
        """agy's rewind (Esc Esc's chat-only picker, /rewind) cuts its conversation database's `steps`
        table to the steps it keeps at once, but writes the transcript only with your next message. When
        the database's newest step is older than the current branch's: end the branch there (`head`, as
        for Claude's rewind) and return True. A cut further back than the steps read so far reads the
        whole file to find that step. `floor`: the database's newest step when the picker opened; with
        none, or a database not below it, nothing is cut (it lags its transcript at times, unrewound)."""
        top = self._branch[-1][0] if self._branch else None
        n = agy_db_max(self.path)
        # only a database that dropped below its value when the rewind picker opened (`floor`) is a rewind
        if n is None or top is None or floor is None or n >= top or n >= floor:
            return False
        steps = self._branch
        if steps[0][0] > n:  # read_tail's window may start after the cut
            full = type(self)(self.path)
            with open(self.path, errors="replace") as f:
                for line in f:
                    full._safe_normalize(line)
            steps = full._branch
        cut = next((u for i, u in reversed(steps) if i <= n), "")
        self.head = (self._order[-1], cut)
        return True

    def normalize_line(self, raw_line):
        line = raw_line.strip()
        if not line:
            return [], []
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            return [], []
        if not isinstance(obj, dict) or not isinstance(obj.get("step_index"), int):
            return [], []
        uid, popped, idx = agy_uid(obj), False, obj["step_index"]
        # A step whose index is already on the branch reuses it: a rewind. Seen on agy 1.6.1: a background
        # task's report (SYSTEM_MESSAGE) came first after a rewind, under the abandoned turn's index.
        reused = bool(self._branch) and idx <= self._branch[-1][0] and any(i == idx for i, _ in self._branch)
        while (obj.get("type") == "USER_INPUT" or reused) and self._branch and self._branch[-1][0] >= idx:
            self._branch.pop()
            popped = True
        # set here, not by note_entry: a rewind further back than read_tail's window has no parent in it
        self.branched = self.branched or popped
        self.note_entry(uid, self._branch[-1][1] if self._branch else None)
        self._branch.append((obj["step_index"], uid))
        msgs, tools = [], []
        for rec in self._to_claude(obj):
            m, t = self.normalize_obj_tagged(rec)
            msgs.extend(m)
            tools.extend(t)
        return msgs, tools

    def _to_claude(self, obj):
        kind, content = obj.get("type"), obj.get("content") if isinstance(obj.get("content"), str) else ""
        uid = agy_uid(obj)
        base = {"uuid": uid, "timestamp": obj.get("created_at", "")}
        if kind == "USER_INPUT":
            # shortcut: agy records nothing for an approval closed with Esc, so a call still waiting
            # when your next message comes is taken as cancelled. Read agy's own record if it gets one.
            done = [{"uuid": f"{tid}:cancelled", "timestamp": base["timestamp"], "type": "user", "message": {
                "role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "is_error": True,
                                             "content": "Cancelled (no result before your next message)"}]}}
                    for tid, _ in self._calls]
            self._calls = []
            m = AGY_MODEL_RE.search(content)
            if m:
                mm = re.match(r"^(.*?) \((\w+)\)$", m.group(1))
                self._note_model(mm.group(1) if mm else m.group(1), mm.group(2).lower() if mm else None)
                if not mm:
                    self.effort = None
            req = AGY_REQUEST_RE.search(content)
            text = req.group(1) if req else content
            media = agy_media(obj)
            if media:  # block 0 the text, block k the k-th image (agy_image)
                content = [{"type": "text", "text": text}] + [{"type": "image"} for _ in media]
                return done + [{**base, "type": "user", "message": {"role": "user", "content": content}}]
            return done + ([{**base, "type": "user", "message": {"role": "user", "content": text}}] if text.strip() else [])
        if kind == "PLANNER_RESPONSE":
            blocks = []
            if isinstance(obj.get("thinking"), str) and obj["thinking"].strip():
                blocks.append({"type": "thinking", "thinking": obj["thinking"]})
            if content.strip():
                blocks.append({"type": "text", "text": content})
            self._calls = []
            for n, call in enumerate(obj.get("tool_calls") or []):
                if not isinstance(call, dict):
                    continue
                args = call.get("args") if isinstance(call.get("args"), dict) else {}
                name, src, dst = AGY_TOOLS.get(call.get("name"), (call.get("name") or "tool", None, None))
                inp = {dst if k == src else k: v for k, v in args.items()}  # CommandLine → command, in place
                tid = f"{uid}:call{n}"  # not "<uuid>:<n>": a reply's text block can have that id
                blocks.append({"type": "tool_use", "id": tid, "name": name, "input": inp})
                self._calls.append((tid, name))
            return [{**base, "type": "assistant", "message": {"role": "assistant", "content": blocks}}] if blocks else []
        if kind == "SYSTEM_MESSAGE":  # a background task's report fills its card; agy's other notes are skipped
            m = AGY_SENDER_RE.search(content)
            if not m or m.group(1) not in self._tasks:
                return []
            tid, name = self._tasks.pop(m.group(1))
            # shortcut: the report's layout under its "[Message] … sender=…" header is unseen; the rows
            # under the header are shown, else the header. Trim it once a real report has been read.
            body = content[m.end():].split("</SYSTEM_MESSAGE>")[0].replace("\r", "").strip() or m.group(0).strip()
            code = AGY_EXIT_RE.search(body) if name == "Bash" else None
            return [{**base, "type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": body, "is_error": bool(code and code.group(1) != "0")}]}}]
        out = AGY_STAMP_RE.sub("", content)
        err = "ERROR" in (kind or "") or obj.get("status") == "ERROR"
        if self._calls and obj.get("status") == "RUNNING":  # went to the background: its card stays running
            call, task = self._calls.pop(0), AGY_TASK_RE.search(out)
            if task:
                self._tasks = dict(list(self._tasks.items())[-19:] + [(task.group(1), call)])
            return []
        if self._calls:  # an empty result still answers its call, or the later ones shift a card
            tid, name = self._calls.pop(0)
            code = AGY_EXIT_RE.search(out) if name == "Bash" else None  # agy has no error status for these
            err = err or bool(code and code.group(1) != "0")
            return [{**base, "type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": out, "is_error": err}]}}]
        return [{**base, "type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "⚠ " + out}]}}] if err and out.strip() else []


def agy_image(path, image_id):
    """(base64 data, media type) of image k of an agy step's message, id `<step id>:<k>` (agy_uid; k
    from 1). Without the id's time part, the newest step with that index (the current branch's). Read
    from the conversation's own .user_uploaded folder, by the file name in the step's `media` uri
    only: no other path is ever opened."""
    import base64
    m = AGY_IMAGE_RE.fullmatch(image_id)
    if not m or int(m.group(3)) < 1:
        raise ValueError("bad image id")
    step, k = int(m.group(1)), int(m.group(3))
    media, key = [], re.compile(rb'"step_index"\s*:\s*%d\b' % step)
    with open(path, "rb") as f:
        for raw in f:
            if not key.search(raw):
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("step_index") == step and (
                    m.group(2) is None or agy_uid(obj) == image_id.rpartition(":")[0]):
                media = agy_media(obj)  # numbered as the normalizer numbers them; the last match wins
    item = media[k - 1] if k <= len(media) else {}
    name = os.path.basename(item.get("uri", ""))
    if not re.fullmatch(r"[\w-][\w.-]*", name):
        raise ValueError("image not found")
    conv_dir = os.path.dirname(os.path.dirname(os.path.dirname(path)))  # brain/<id>/.system_generated/logs/…
    up = os.path.join(conv_dir, ".user_uploaded")
    if os.path.islink(up):
        raise ValueError("image not found")
    fd = os.open(os.path.join(up, name), os.O_RDONLY | os.O_NOFOLLOW)  # a symlink there is refused
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("image not found")
        if st.st_size > IMAGE_MAX:
            raise ValueError("image too large")
        return base64.b64encode(f.read()).decode(), item["mime_type"]


class PiNormalizer(TranscriptNormalizer):
    """TranscriptNormalizer for pi session files: each entry is translated by pi_to_claude().

    Entries are shown in file order. pi sessions are trees (/tree branches append to the same
    file); like Claude's, only the current branch is shown (see TranscriptNormalizer.active).
    """

    def normalize_line(self, raw_line):
        line = raw_line.strip()
        if not line:
            return [], []
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            return [], []
        if not isinstance(obj, dict):
            return [], []
        kind = obj.get("type")
        if kind == "model_change":
            self._note_model(obj.get("modelId"), None)
        elif kind == "thinking_level_change":
            self._note_model(None, obj.get("thinkingLevel"))
        elif kind == "message" and isinstance(obj.get("message"), dict) and obj["message"].get("role") == "assistant":
            self._note_model(obj["message"].get("model"), obj["message"].get("thinkingLevel"))
        if obj.get("id") and obj.get("type") != "session":
            m = obj.get("message")
            self.note_entry(obj["id"], obj.get("parentId"),
                            prompt=obj.get("type") == "message" and isinstance(m, dict) and m.get("role") == "user")
        msgs, tools = [], []
        for rec in pi_to_claude(obj):
            m, t = self.normalize_obj_tagged(rec)
            msgs.extend(m)
            tools.extend(t)
        return msgs, tools


_normalizer_kind = {}  # path -> TranscriptNormalizer subclass


def normalizer_for(path):
    """A normalizer for a transcript, by its first line: a pi session header (PiNormalizer), a Codex
    session_meta (CodexNormalizer), an agy step (AgyNormalizer), else Claude's."""
    cls = _normalizer_kind.get(path)
    if cls is None:
        try:
            with open(path, "rb") as f:
                first = f.readline()
        except OSError:
            first = b""
        try:
            head = json.loads(first)
            cls = AgyNormalizer if "step_index" in head else \
                {"session": PiNormalizer, "session_meta": CodexNormalizer}.get(head.get("type"), TranscriptNormalizer)
        except (ValueError, AttributeError, TypeError):
            cls = TranscriptNormalizer
        if first.endswith(b"\n"):  # decided from a complete header line: remember it
            _normalizer_kind[path] = cls
    return cls(path)


def _rewind_heads():
    try:
        with open(REWIND_FILE) as f:
            heads = json.load(f)
        return heads if isinstance(heads, dict) else {}
    except (OSError, ValueError):
        return {}


def rewind_head(path):
    """A Claude transcript's rewind seen on screen (TranscriptNormalizer.head), kept in REWIND_FILE: the
    helper restarts with every connection, and Claude writes nothing until the next prompt."""
    h = _rewind_heads().get(path)
    return tuple(h) if isinstance(h, list) and len(h) == 2 else None


def save_rewind_head(path, head):
    heads = _rewind_heads()
    heads.pop(path, None)
    heads[path] = list(head)
    tmp = f"{REWIND_FILE}.{os.getpid()}"
    try:
        os.makedirs(os.path.dirname(REWIND_FILE), exist_ok=True)
        with open(tmp, "w") as f:
            json.dump(dict(list(heads.items())[-50:]), f)
        os.replace(tmp, REWIND_FILE)
    except OSError as e:  # only a new helper loses it: the open chat is cut either way
        log(f"rewind file: {e}")


def _lines_between(f, start, end):
    """The lines of an open binary file from offset `start` (a line start) up to `end` (a line start),
    one at a time, without their newlines: a window of several MB isn't held as one bytes object."""
    f.seek(start)
    pos = start
    while pos < end:
        line = f.readline(end - pos)
        if not line:
            break
        pos += len(line)
        yield line.rstrip(b"\n")


def _line_start_before(f, pos):
    """Largest offset <= pos that starts a line: 0, or just past a newline."""
    while pos > 0:
        lo = max(0, pos - 64 * 1024)
        f.seek(lo)
        nl = f.read(pos - lo).rfind(b"\n")
        if nl >= 0:
            return lo + nl + 1
        pos = lo
    return 0


def _snippet(text, term, width=160):
    i = text.lower().find(term)
    start = max(0, i - width // 3) if i >= 0 else 0
    s = " ".join(text[start:start + width].split())
    return ("…" if start > 0 else "") + s + ("…" if start + width < len(text) else "")


def search_transcript(path, query, keep=3):
    """Messages in one transcript containing every word of query (case-insensitive), as the chat
    shows them: each line goes through the session's normalizer (so a Codex rollout is read with the
    whole rewind/fork chain it continues, and agy's steps are understood), only the current branch
    (as the chat: messages a Claude/pi rewind or an agy /rewind left behind don't count), and only
    your messages and the replies' text (not tool calls, thinking or notices).

    Returns (match count, the last `keep` matches as {role, text} snippets). Raw lines are
    byte-filtered before JSON parsing, so a non-matching 15 MB transcript costs one pass. One with
    matches is read once more, every line normalized, for its branches (TranscriptNormalizer.active).
    The filter uses each word's ASCII letters, digits, "_", "." and "-" only: JSON may escape the rest
    (\\", \\\\, \\u0026), other letters don't fold as bytes, and "! cmd" is the chat's own. A query with none of
    them parses every line.
    """
    terms = [t for t in query.lower().split() if t]
    if not terms:
        return 0, []
    terms_b = [run.encode() for t in terms for run in re.findall(r"[a-z0-9_.-]+", t)]
    norm = normalizer_for(path)
    chain = norm._chain() if isinstance(norm, CodexNormalizer) else [(path, None)]
    hits = []
    for seg, cap in chain:
        with open(seg, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            for raw in _lines_between(f, 0, size if cap is None else _line_start_before(f, min(cap, size))):
                if not all(t in raw.lower() for t in terms_b):
                    continue
                for m in norm._safe_normalize(raw.decode(errors="replace"))[0]:
                    text = m.get("text") or ""
                    if m["role"] in ("user", "assistant") and m["kind"] == "text" and all(t in text.lower() for t in terms):
                        hits.append({"entry": m.get("entry"), "role": m["role"], "text": _snippet(text, terms[0])})
    if hits and not isinstance(norm, CodexNormalizer):  # a Codex rewind starts a new file: its chain is the branch
        tree = type(norm)(path)
        tree.head = rewind_head(path)  # one seen on screen cuts the chat too
        with open(path, "rb") as f:
            for raw in f:
                tree._safe_normalize(raw.decode(errors="replace"))
        hits = tree.active(hits)
    return len(hits), [{"role": h["role"], "text": h["text"]} for h in hits[-keep:]]


def normalize_transcript_file(path, count=50):
    """Convenience: normalize a transcript file and return the last N messages."""
    norm = normalizer_for(path)
    # Full forward pass to get proper tool upserts
    all_messages = []
    with open(path) as f:
        for line in f:
            msgs, _ = norm.normalize_line(line)
            all_messages.extend(msgs)

    if count and len(all_messages) > count:
        all_messages = all_messages[-count:]

    return all_messages, norm


# ---------------------------------------------------------------------------
# Unread sweep
# ---------------------------------------------------------------------------

class UnreadSweeper:
    """Polls pane content hashes to detect activity changes.

    Also tracks whether each pane is on the alternate screen (htop, vim, less, pi), where a
    redraw is not news: sweep() reports "alt" when a pane enters or leaves it, "redraw" for a
    change while on it, and "change" for a change on the normal screen.
    """

    def __init__(self):
        self._hashes = {}  # pane_id -> hash
        self.alt = {}      # pane_id -> on the alternate screen
        self.seen = {}     # pane_id -> when the hash was taken (Unix s), to merge saved activity
        # Markers carry a per-sweeper nonce, so a pane that prints "<<<%3 0>>>" can't pass for one.
        self._nonce = os.urandom(4).hex()
        self._marker_re = re.compile(r"^<<<" + self._nonce + r" (%\d+) ([01])>>>$")

    def hash_of(self, pane_id):
        return self._hashes.get(pane_id)

    def sweep(self, pane_ids):
        """Sweep panes for content changes. Returns a list of (pane_id, time, kind)."""
        if not pane_ids:
            return []

        # Batch up to 40 panes per tmux invocation
        changed = []
        for batch_start in range(0, len(pane_ids), 40):
            batch = pane_ids[batch_start:batch_start + 40]
            changed.extend(self._sweep_batch(batch))

        return changed

    def _sweep_batch(self, pane_ids):
        """Sweep a batch of panes with one chained tmux command list.

        Each pane's chunk is its capture followed by a marker line naming it, so a marker means that
        pane's capture went through. tmux stops a `;` list at the first failing command (a pane that
        closed since the last listing), so a missing marker means the panes after it were never run:
        the batch is re-run from the pane after the failing one until every pane has been tried.
        """
        changed = []
        now = int(time.time())
        remaining = list(pane_ids)
        while remaining:
            args = []
            for pid in remaining:
                args.extend([
                    "capture-pane", "-p", "-J", "-t", pid, "-S", "-5",
                    ";",
                    "display-message", "-p", "-t", pid, f"<<<{self._nonce} {pid} #{{alternate_on}}>>>",
                    ";",
                ])
            args.pop()  # the trailing ";"
            try:
                output = tmux_run(*args, check=False)
            except RuntimeError:
                return changed
            seen, lines = set(), []
            for line in output.splitlines():
                m = self._marker_re.match(line)
                if m:
                    seen.add(m.group(1))
                    self._check_pane(m.group(1), m.group(2) == "1", lines, changed, now)
                    lines = []
                else:
                    lines.append(line)
            # Panes run in order: the first one without a marker is where tmux stopped.
            first_missing = next((i for i, p in enumerate(remaining) if p not in seen), None)
            if first_missing is None:
                break
            remaining = remaining[first_missing + 1:]
        return changed

    SIG_LINES = 8

    def _check_pane(self, pane_id, alt, lines, changed, now):
        """Check if a pane's content or screen mode changed.

        Only the last SIG_LINES non-blank lines count, joined where the terminal wrapped them and
        without trailing blanks: a resize (another client attaching, a zoom) reflows and re-pads a
        shell's screen without anything new on it, and must not move the pane up."""
        content = "\n".join([l.rstrip() for l in lines if l.strip()][-self.SIG_LINES:])
        h = hashlib.md5(content.encode()).hexdigest()
        old = self._hashes.get(pane_id)
        old_alt = self.alt.get(pane_id)
        self._hashes[pane_id] = h
        self.alt[pane_id] = alt
        self.seen[pane_id] = now
        if old is None:
            return
        if alt != old_alt:
            changed.append((pane_id, now, "alt"))
        elif old != h:
            changed.append((pane_id, now, "redraw" if alt else "change"))


def _iso_to_epoch(s):
    try:
        return int(datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except (ValueError, AttributeError):
        return 0


class TranscriptActivity:
    """When each Claude transcript last got a message the chat view shows, read incrementally."""

    def __init__(self):
        self._files = {}  # path -> [normalizer, offset, last_time]

    def latest(self, path):
        """Return (time, changed). The first call for a path reads the newest message's timestamp;
        later calls read only appended lines, and any new message or tool result counts as now.
        A file rewritten shorter, or first seen before its first line was complete (its format is
        unknown until then), is read afresh: changed if its newest message is newer."""
        st = self._files.get(path)
        norm, offset, t = st or (None, 0, 0)
        try:
            size = os.path.getsize(path)
            if norm is None or size < offset:
                norm = normalizer_for(path)
                if path not in _normalizer_kind:
                    self._files[path] = [None, 0, t]
                    return t, False
                msgs, offset = norm.read_tail(count=1)
                new = max((_iso_to_epoch(m.get("t") or "") for m in msgs), default=0)
                self._files[path] = [norm, offset, new]
                return new, st is not None and new > t
            if size == offset:
                return t, False
            msgs, tools, st[1] = norm.read_forward_from(offset)
        except OSError:
            return t, False
        if msgs or tools:
            st[2] = int(time.time())
            return st[2], True
        return t, False

    def prune(self, keep_paths):
        """Forget transcripts no current pane uses (each holds a normalizer and its tool calls)."""
        for path in list(self._files):
            if path not in keep_paths:
                del self._files[path]


# ---------------------------------------------------------------------------
# Protocol server
# ---------------------------------------------------------------------------

class Server:
    """The serve protocol loop."""

    def __init__(self, stdin=None, stdout=None):
        self._installed = installed_file()
        self._last_use = time.monotonic()  # the last request that wasn't a ping
        self._stdin = stdin or sys.stdin
        self._stdout = stdout or sys.stdout
        self._lock = threading.Lock()        # serializes stdout writes
        self._file_lock = threading.Lock()   # guards _file_reads, the `file` op's threads in flight
        self._file_reads = 0
        # Guards the open-pane state below. The request thread changes it on open/close/mode;
        # the poll thread reads it. Holding it across a poll means a poll can never emit one
        # pane's screen or messages tagged with another pane's id.
        self._open_lock = threading.Lock()
        self._running = True
        self._mode = "foreground"
        self._open_pane = None
        self._open_cmd = None  # the open pane's foreground command at its last screen poll
        self._panes_due = False  # list the panes at the next poll: the open pane's agent just left the foreground
        self._panes_cache = []  # Last known pane list (for change detection)
        self._panes_known = True  # False until a listing succeeds, when the first one failed
        self._panes_failing = False  # the last listing failed (reported once per run of failures)
        self._zoomed_win = None  # window this helper zoomed for the open pane
        self._queued_sent = None  # last `queued` list sent for the open pane
        self._claude_screen_queue = []  # Claude's queued messages as its screen shows them (claude_pending)
        self._rewind_armed = False  # the open Claude pane showed its rewind dialog since its input box last did
        self._rewind_check_until = 0  # monotonic: until then, look for the cut of an agy or Codex rewind just closed
        # agy's database newest step when its rewind picker opened: a cut must go below it. agy's database can
        # lag its transcript by a whole exchange with no rewind (seen 2026-12-20: 709 vs 714), so a lower
        # number alone proves nothing.
        self._agy_db_floor = None
        self._session_sent = None  # last (model, effort) sent for the open pane
        self._agy_footer = None  # the open agy pane's (model, effort) from its screen (agy_footer)
        self._pane_transcript = {}  # pane id -> transcript path its activity was last read from
        self._ask_cache = (None, None, -float("inf"), None)  # (path, size, monotonic read time, AskUserQuestion input)
        self._pi_acc, self._pi_acc_key = [], None  # pi's live turn so far (see _pi_live)
        self._pi_start = 0  # where pi's last screen window begins in _pi_acc
        self._sweeper = UnreadSweeper()

        # Screen polling state
        self._screen_hash = None
        self._hist = None         # history_size last accounted for in screen events (open pane)
        self._hist_reset_t = -float("inf")  # time.monotonic() of the last historyReset
        self._screen_interval = 0.5  # Adaptive: 100ms to 1s (SCREEN_FAIL_INTERVAL while capture fails)
        self._screen_failing = False  # the open pane's last capture failed (reported once)
        self._last_screen_change = 0
        self._last_send_time = 0

        # Transcript state (for the open Claude pane)
        self._transcript_norm = None
        self._transcript_offset = 0
        self._transcript_path = None
        self._chat_empty = False  # its session file has no chat messages yet (/clear's new file): show the intro

        # Activity tracking (what the inbox sorts by; see _do_sweep and _check_claude_activity)
        self._pane_activity = {}  # pane_id -> unix timestamp
        self._bursts = {}         # pane_id -> [start, last_change] of the current run of changes
        self._session = None      # the tmux session this helper works on (op `session`); None: all
        self._live = set()        # panes changing constantly, no longer bumped
        self._transcripts = TranscriptActivity()
        self._transcript_paths = {}  # sessionId -> transcript path
        self._claude_tracked = set()  # panes whose activity comes from their transcript
        self._saved_activity = {}  # from ACTIVITY_FILE, for seeding
        self._last_save = -float("inf")  # time.monotonic() of the last save
        self._save_lock = threading.Lock()  # the poll thread and the exiting main thread both save
        self._server_start = ""  # tmux #{start_time} of the server the activity above belongs to

        # State tracking (for Claude panes)
        self._pane_states = {}  # pane_id -> last_state
        self._states_fresh = False  # _panes_cache was refreshed since the last _check_states

        self._error_times = {}  # poll step name -> when its last `error` event went out
        self._errors_sent = set()  # "<where>: <error>" already reported by _report_distinct

    def emit(self, obj):
        """Write a JSON line to stdout."""
        with self._lock:
            try:
                line = whole_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
                self._stdout.write(line + "\n")
                self._stdout.flush()
            except (BrokenPipeError, OSError):
                self._running = False

    def emit_event(self, name, **fields):
        """Emit an event."""
        self.emit({"ev": name, **fields})

    def reply(self, req_id, **fields):
        """Send a success reply."""
        self.emit({"id": req_id, "ok": True, **fields})

    def reply_error(self, req_id, error):
        """Send an error reply."""
        self.emit({"id": req_id, "ok": False, "error": str(error)})

    def run(self):
        """Main loop."""
        # Send hello
        hostname = platform.node().split(".")[0]
        try:
            tmux_version = tmux_run("-V").strip().replace("tmux ", "")
        except RuntimeError:
            tmux_version = "unknown"

        self.emit_event("hello", agent="tdroid-agent", version=VERSION,
                        proto=PROTO, host=hostname, tmux=tmux_version, ops=list(self._ops()))

        # Send initial panes. A failed listing sends no `panes` event (an empty one would make the
        # app drop this server's pins and unread marks): the error goes out and the 5 s refresh
        # sends the list once tmux answers.
        try:
            self._panes_cache = list_panes(self._session)
        except PaneListError as e:
            self._panes_cache, self._panes_known, self._panes_failing = [], False, True
            self._send_error("list_panes", e)
        self._init_activity()
        self._merge_activity(self._panes_cache)
        if self._panes_known:
            self._emit_panes(self._panes_cache)

        # Start background threads
        poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        poll_thread.start()
        # Intervals (idle timeout, poll cadences, back-offs) use the monotonic clock, so a wall-clock
        # step (NTP, a manual change) can't fire or stall them. Times sent to the app stay wall-clock.
        self._last_request = time.monotonic()
        if IDLE_TIMEOUT > 0:
            threading.Thread(target=self._idle_watchdog, daemon=True).start()

        # Read stdin for requests, to its end even when stdout is already closed (a dropped link closes
        # both, in any order): a message still in the pipe has to reach its pane
        try:
            for raw_line in self._stdin:
                raw_line = raw_line.strip()
                if not raw_line:
                    continue
                self._last_request = time.monotonic()
                self._handle_request(raw_line)
        except (EOFError, KeyboardInterrupt):
            pass

        self._running = False
        self._drain_inputs(DRAIN_TIMEOUT)
        self._zoom_restore()
        self._save_activity(force=True)
        log("stdin closed, exiting")

    def _idle_watchdog(self):
        """Separate thread, so it still fires when the poll thread is blocked writing to a dead pipe."""
        while True:
            time.sleep(min(5, IDLE_TIMEOUT))
            if time.monotonic() - self._last_request > IDLE_TIMEOUT:
                log(f"no request for {IDLE_TIMEOUT:.0f}s, exiting")
                self._leave()
            if time.monotonic() - self._last_use > UPDATE_QUIET and installed_file() not in (self._installed, None):
                log("a new helper is installed, exiting")  # the app reconnects, and so starts it
                self._leave()

    def _leave(self):
        """Exit now, from any thread (idle timeout, a signal), once the queued input has gone out."""
        self._drain_inputs(DRAIN_TIMEOUT)
        self._zoom_restore()
        os._exit(0)

    def _init_activity(self):
        """Seed activity at startup.

        Claude panes with a transcript: the newest message's time. Other panes: the time saved by
        the previous agent run if the pane looks the same (same screen, or still full-screen).
        A pane whose screen changed meanwhile gets tmux's window_activity, but only when it is alone
        in its window: that time is per window and moves on any output, so a sibling pane's spinner
        or redraw would date an idle shell "now". A shared-window pane keeps its saved time. Panes
        never seen before start at window_activity (in _merge_activity).
        """
        self._load_activity()
        self._sweeper.sweep([p["id"] for p in self._panes_cache])  # baseline hashes, no events
        self._check_claude_activity(emit=False)
        try:
            shared = {l.split()[0] for l in tmux_run("list-panes", "-a", "-F", "#{pane_id} #{window_panes}").splitlines()
                      if len(l.split()) == 2 and l.split()[1] != "1"}
        except RuntimeError:
            shared = set()
        for p in self._panes_cache:
            pid = p["id"]
            if pid in self._pane_activity:
                continue
            saved = self._saved_activity.get(pid) or {}
            same_screen = saved.get("h") and saved.get("h") == self._sweeper.hash_of(pid)
            still_alt = saved.get("alt") and self._sweeper.alt.get(pid)
            if saved.get("t") and (same_screen or still_alt or pid in shared):
                self._pane_activity[pid] = saved["t"]

    def _merge_activity(self, panes):
        """Put our activity times and live flags on a fresh pane list. New panes start at tmux's
        window_activity."""
        for p in panes:
            t = self._pane_activity.setdefault(p["id"], p["activity"])
            p["activity"] = t
            p["live"] = p["id"] in self._live

    def _load_activity(self):
        self._server_start = tmux_server_start()
        data = self._read_activity_file()
        if data is not None:
            self._saved_activity = data

    def _read_activity_file(self):
        """The saved panes, or None when the file is missing, unreadable or another tmux server's
        (pane ids restart when the server does)."""
        try:
            with open(ACTIVITY_FILE) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        if isinstance(data, dict) and data.get("server") == self._server_start and isinstance(data.get("panes"), dict):
            return data["panes"]
        return None

    def _save_activity(self, force=False):
        """Write each pane's activity time, screen hash and alternate-screen flag to ACTIVITY_FILE.

        Several helpers can run at once (one per connection, and an old one that hasn't noticed its
        connection died yet). The file is re-read and merged under an flock rather than overwritten,
        so an old helper's final save at exit can't undo a newer helper's times: per pane the newer
        `t` wins, and the screen fields (`h`, `alt`) come from whichever helper took them last (`s`).
        """
        with self._save_lock:
            now = time.monotonic()
            if not force and now - self._last_save < 10:
                return
            self._last_save = now
            server = self._server_start or tmux_server_start()
            ours = {pid: {"t": t, "h": self._sweeper.hash_of(pid), "alt": self._sweeper.alt.get(pid, False),
                          "s": self._sweeper.seen.get(pid, 0)}
                    for pid, t in list(self._pane_activity.items())}
            tmp = None
            try:
                os.makedirs(os.path.dirname(ACTIVITY_FILE), exist_ok=True)
                with open(ACTIVITY_FILE + ".lock", "a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    merged = dict(self._read_activity_file() or {}) if server == self._server_start else {}
                    for pid, mine in ours.items():
                        theirs = merged.get(pid)
                        if isinstance(theirs, dict):
                            screen = mine if mine["s"] >= (theirs.get("s") or 0) else theirs
                            mine = {"t": max(mine["t"] or 0, theirs.get("t") or 0), "h": screen.get("h"),
                                    "alt": bool(screen.get("alt")), "s": screen.get("s") or 0}
                        merged[pid] = mine
                    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(ACTIVITY_FILE), prefix=".activity.", suffix=".tmp")
                    with os.fdopen(fd, "w") as f:
                        json.dump({"server": server, "panes": merged}, f)
                    os.replace(tmp, ACTIVITY_FILE)
                    tmp = None
            except OSError:
                pass
            finally:
                if tmp:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass

    def _server_changed(self):
        """Forget activity and screen hashes when the tmux server restarted under this helper: its
        pane ids start again at %0, so the old server's times would land on unrelated new panes."""
        cur = tmux_server_start()
        if not cur or cur == self._server_start:
            return
        if self._server_start:
            log("tmux server restarted: activity reset")
            self._pane_activity, self._bursts, self._live = {}, {}, set()
            self._sweeper = UnreadSweeper()
            self._claude_tracked, self._pane_states, self._saved_activity = set(), {}, {}
            self._panes_cache = []  # so the new server's list goes out even if its ids look the same
        self._server_start = cur

    def _bump(self, pane_id, t):
        self._pane_activity[pane_id] = t
        self.emit_event("activity", pane=pane_id, activity=t, live=pane_id in self._live)

    def _handle_request(self, raw_line):
        """Parse and dispatch a request."""
        try:
            req = json.loads(raw_line)
        except json.JSONDecodeError as e:
            self.emit({"id": None, "ok": False, "error": f"malformed JSON: {e}"})
            return

        if not isinstance(req, dict):
            self.emit({"id": None, "ok": False, "error": "request must be a JSON object"})
            return

        req_id = req.get("id")
        op = req.get("op")

        if not op:
            self.reply_error(req_id, "missing 'op'")
            return
        if op != "ping":
            self._last_use = time.monotonic()

        handler = self._ops().get(op)

        if handler is None:
            self.reply_error(req_id, f"unknown op: {op}")
            return

        # Everything that types into a pane goes in the order it came, off this loop: a `replace` send
        # can poll its pane for ~2 s.
        if op in ("send", "keys", "type", "wheel", "pick"):
            self._input_queue().put((handler, req_id, req))
            return
        try:
            handler(req_id, req)
        except Exception as e:
            self.reply_error(req_id, str(e))

    def _input_queue(self):
        """The queue of requests that type into a pane, run one at a time, in order, by one worker thread."""
        if getattr(self, "_inputs", None) is None:
            import queue
            self._inputs = queue.Queue()

            def work():
                while True:
                    handler, req_id, req = self._inputs.get()
                    try:
                        handler(req_id, req)
                    except Exception as e:
                        self.reply_error(req_id, str(e))
                    finally:
                        self._inputs.task_done()
            threading.Thread(target=work, daemon=True).start()
        return self._inputs

    def _drain_inputs(self, timeout=None):
        """Wait until every queued input request has run, at most `timeout` s."""
        q = getattr(self, "_inputs", None)
        if q is not None:
            with q.all_tasks_done:  # Queue.join() with a time limit
                q.all_tasks_done.wait_for(lambda: not q.unfinished_tasks, timeout)

    def _ops(self):
        """The dispatch table: op name -> handler. `hello` lists its keys as `ops`."""
        return {
            "ping": self._op_ping,
            "list": self._op_list,
            "open": self._op_open,
            "close": self._op_close,
            "snapshot": self._op_snapshot,
            "history": self._op_history,
            "send": self._op_send,
            "pick": self._op_pick,
            "keys": self._op_keys,
            "type": self._op_type,
            "new-window": self._op_new_window,
            "split-pane": self._op_split_pane,
            "list-dirs": self._op_list_dirs,
            "make-dir": self._op_make_dir,
            "sessions": self._op_sessions,
            "session": self._op_session,
            "new-session": self._op_new_session,
            "rename-window": self._op_rename_window,
            "kill-pane": self._op_kill_pane,
            "mode": self._op_mode,
            "search": self._op_search,
            "wheel": self._op_wheel,
            "upload": self._op_upload,
            "image": self._op_image,
            "file": self._op_file,
        }

    def _op_ping(self, req_id, req):
        self.reply(req_id, t=time.time())

    def _emit_panes(self, panes):
        """The `panes` event. With a session chosen it also names it and carries `paneIds`, every
        pane id on the server, so the app keeps pins and unread marks of the other sessions' panes."""
        fields = {"panes": panes}
        if self._session:
            fields["session"] = self._session
            try:
                fields["paneIds"] = list(dict.fromkeys(tmux_run("list-panes", "-a", "-F", "#{pane_id}").split()))
            except RuntimeError:
                pass
        self.emit_event("panes", **fields)

    def _op_sessions(self, req_id, req):
        """The server's tmux sessions, and the one this helper works on (null: all)."""
        self.reply(req_id, sessions=list_sessions(), current=self._session)

    def _op_session(self, req_id, req):
        """Work on one tmux session only (`session`: its name; null: all sessions). Panes of the other
        sessions aren't listed, swept or tracked, and what was tracked for them is dropped; a switch
        back starts them afresh (activity from the saved file, as at a helper start)."""
        name = req.get("session")
        if name is not None and (not isinstance(name, str) or name not in {x["name"] for x in list_sessions()}):
            self.reply_error(req_id, f"no tmux session named {name!r}")
            return
        panes = list_panes(name)
        with self._open_lock:
            self._session = name
            keep = {p["id"] for p in panes}
            for d in (self._pane_activity, self._bursts, self._pane_states):
                for k in [k for k in list(d) if k not in keep]:
                    d.pop(k, None)
            self._live &= keep
            self._claude_tracked &= keep
            self._panes_cache = panes
            self._panes_known = True
        self._init_activity()
        self._merge_activity(panes)
        self.reply(req_id, session=name)
        self._emit_panes(panes)

    def _op_new_session(self, req_id, req):
        """Create a tmux session (`name`, optional `cwd`); starts the tmux server if none is running.
        Replies with its first pane."""
        name = req.get("name")
        if not isinstance(name, str) or not name.strip() or any(c in name for c in ".:\0\n") :
            self.reply_error(req_id, "session name must be non-empty, without . or :")
            return
        args = ["new-session", "-d", "-s", tmux_name(name.strip()), "-P", "-F", "#{pane_id}"]
        cwd = req.get("cwd")
        if isinstance(cwd, str) and cwd.strip():
            args += ["-c", tmux_name(os.path.expanduser(cwd.strip()))]
        try:
            pane = tmux_run(*args).strip()
        except RuntimeError as e:
            self.reply_error(req_id, str(e))
            return
        self.reply(req_id, pane=pane, session=name.strip())

    def _op_list(self, req_id, req):
        panes = list_panes(self._session)
        self._merge_activity(panes)
        self.reply(req_id, panes=panes)

    def _op_open(self, req_id, req):
        pane_id = req.get("pane")
        if not pane_id:
            self.reply_error(req_id, "missing 'pane'")
            return

        with self._open_lock:
            self._open_locked(req_id, pane_id)

    def _zoom_restore(self):
        """Undo this helper's zoom for the pane it showed (see zoom_for_view)."""
        win, self._zoomed_win = self._zoomed_win, None
        if win:
            try:
                unzoom_after_view(win, owner=os.getpid())
            except RuntimeError as e:
                log(f"unzoom {win}: {e}")

    def _open_locked(self, req_id, pane_id):
        try:  # reopening the pane already zoomed (the app back from the background): keep it
            rec = _zoom_record(self._zoomed_win) if self._zoomed_win else None
        except RuntimeError:
            rec = None
        if not (rec and rec["pane"] == pane_id):
            self._zoom_restore()
        try:
            self._zoomed_win = zoom_for_view(pane_id)
        except Exception as e:  # zooming is a nicety: it must never fail the open
            log(f"zoom {pane_id}: {e}")
        self._open_pane = pane_id
        self._pi_acc, self._pi_acc_key, self._pi_start = [], None, 0
        self._claude_screen_queue = []
        self._rewind_armed = False
        self._rewind_check_until = 0
        self._agy_footer = None
        self._session_sent = None  # the app forgets the model on open (and on /clear, which reopens)
        self._screen_hash = None
        self._open_cmd = None
        self._screen_interval = 0.1
        self._screen_failing = False

        # Set up transcript if it's an agent pane with a session file
        self._transcript_norm = None
        self._transcript_offset = 0
        self._transcript_path = None
        self._attach_transcript()

        self.reply(req_id)

        # Send initial screen, with scrollback
        self._hist = None
        # The open has been answered above: an error here must not reach _handle_request, which
        # would send a second (error) reply for the same id. The poll loop retries the screen.
        try:
            snap = self._emit_screen(pane_id, snapshot_pane(pane_id))
            self._screen_hash = self._screen_key(pane_id, snap)
            self._emit_session(snap)
        except RuntimeError:
            pass
        except Exception as e:
            self._poll_error("open", e)

    def _attach_transcript(self):
        """Follow the open pane's session file. Call with _open_lock held.

        Also runs on every pane refresh: an agent that had no session file when its pane was opened
        (a fresh pi or Codex writes it at the first message), or that switched to a new one (/new,
        /clear), gets the new file and a fresh `messages` event with initial=true.
        """
        pane_id = self._open_pane
        info = next((p.get("claude") for p in self._panes_cache if p["id"] == pane_id), None)
        sid = (info or {}).get("sessionId") if (info or {}).get("transcript") else None
        tpath = find_transcript(sid) if sid else None
        if not tpath or tpath == self._transcript_path:
            return
        self._transcript_path = tpath
        self._rewind_check_until = 0  # a Codex rewind's new segment: found
        self._transcript_norm = normalizer_for(tpath)
        if type(self._transcript_norm) is TranscriptNormalizer or isinstance(self._transcript_norm, AgyNormalizer):
            self._transcript_norm.head = rewind_head(tpath)  # a rewind seen earlier (rewind.json)
        messages, self._transcript_offset = self._transcript_norm.read_tail(50)
        self._agy_db_floor = None  # no cut from the database on open: it can lag with no rewind (see __init__)
        self._chat_empty = not messages
        for e in self._transcript_norm.line_errors:
            self._report_distinct("_poll_transcript", e)
        self.emit_event("messages", pane=pane_id, initial=True, messages=messages,
                        more=self._transcript_norm.tail_more)
        self._queued_sent = None
        self._emit_queued()
        self._session_sent = None
        self._emit_session()

    def _emit_session(self, snap=None):
        """A `session` event when the open pane's model or effort (from its session file) changed.
        agy's file has them only from the next message after a change (/model, a resume with
        --effort): its screen's footer (`snap`, a screen just sent) wins once seen, also before agy
        has a file (a fresh agy, the pane after /clear)."""
        n = self._transcript_norm
        agy = isinstance(n, AgyNormalizer) or self._pane_harness(self._open_pane) == "agy"
        if snap is not None and agy:
            self._agy_footer = agy_footer(ANSI_RE.sub("", snap["text"]).split("\n")) or self._agy_footer
        cur = self._agy_footer if self._agy_footer and agy else \
            (getattr(n, "model", None), getattr(n, "effort", None))
        if cur != self._session_sent and any(cur):
            self._session_sent = cur
            self.emit_event("session", pane=self._open_pane, model=cur[0], effort=cur[1])

    def _emit_queued(self, q=None):
        """A `queued` event when the open pane's pending messages changed. Claude's come from its
        transcript; pi's, Codex's and agy's from the screen (passed in by _emit_screen)."""
        if q is None:
            if isinstance(self._transcript_norm, (PiNormalizer, CodexNormalizer, AgyNormalizer)):
                return
            q = list(getattr(self._transcript_norm, "queued", []) or [])
            if None in q:  # a /command or an image: its text from the screen, matched from the newest up
                shown = self._claude_screen_queue[-len(q):]
                shown = [None] * (len(q) - len(shown)) + shown  # the older ones have scrolled off
                q = [t if t is not None else s or "(queued message)" for t, s in zip(q, shown)]
        if q != self._queued_sent:
            self._queued_sent = q
            self.emit_event("queued", pane=self._open_pane, messages=q)

    def _op_close(self, req_id, req):
        pane_id = req.get("pane")
        with self._open_lock:
            if self._open_pane == pane_id:
                self._open_pane = None
                self._transcript_norm = None
                self._transcript_path = None
                self._zoom_restore()
        self.reply(req_id)

    def _op_snapshot(self, req_id, req):
        pane_id = req.get("pane")
        if not pane_id:
            self.reply_error(req_id, "missing 'pane'")
            return
        scrollback = req.get("scrollback", 0)
        snap = snapshot_pane(pane_id, scrollback)
        snap["prompt"] = parse_prompt(ANSI_RE.sub("", snap["text"]), self._pane_harness(pane_id))
        self.reply(req_id, **snap)

    def _op_history(self, req_id, req):
        """Older messages of a pane's transcript. Runs on its own thread, like search: a page far
        back in a large transcript can take seconds to read, and pings must keep being answered."""
        pane_id = req.get("pane")
        if not pane_id:
            self.reply_error(req_id, "missing 'pane'")
            return
        claude_info = next((p.get("claude") for p in self._panes_cache if p["id"] == pane_id), None)

        def work():  # always replies, success or error
            try:
                before = req.get("before")
                limit = int(req.get("limit", 50))
                sid = (claude_info or {}).get("sessionId")
                tpath = find_transcript(sid) if sid else None
                if not tpath:
                    self.reply(req_id, messages=[], more=False)
                    return
                norm = normalizer_for(tpath)
                if type(norm) in (TranscriptNormalizer, AgyNormalizer):  # a rewind's cut (rewind.json)
                    norm.head = rewind_head(tpath)
                if before:
                    msgs, more = norm.read_before(before, limit)
                else:
                    msgs, _ = norm.read_tail(limit)
                    more = norm.tail_more
                self.reply(req_id, messages=msgs, more=more)
            except Exception as e:
                self.reply_error(req_id, f"{type(e).__name__}: {e}")

        threading.Thread(target=work, daemon=True).start()

    def _op_send(self, req_id, req):
        pane_id = req.get("pane")
        if not pane_id:
            self.reply_error(req_id, "missing 'pane'")
            return
        text = req.get("text", "")
        enter = req.get("enter", True)
        if req.get("prompt") is not None:
            menu = self._menu(pane_id)
            if menu and menu["id"] != req["prompt"]:
                self.reply_error(req_id, "menu changed: another menu is on screen, so nothing was sent")
                return
        if req.get("replace"):
            err = self._clear_input(pane_id)
            if err:
                self.emit_event("error", error=err, where="send")  # the app ignores replies to input
                self.reply_error(req_id, err)
                return

        # Use load-buffer + paste-buffer for multi-line safe paste
        if text:
            # One buffer name per helper: two helpers (two phones, or an old one still running) sending
            # at once would otherwise overwrite each other's buffer between load and paste. A failed
            # paste (the pane closed) leaves the buffer behind, holding the text: delete it.
            buf_name = f"tdroid-paste-{os.getpid()}"
            tmux_run("load-buffer", "-b", buf_name, "-", input_data=text)
            try:
                tmux_run("paste-buffer", "-p", "-d", "-b", buf_name, "-t", pane_id)
            except RuntimeError:
                tmux_run("delete-buffer", "-b", buf_name, check=False)
                raise

        if enter:
            if text:
                # Give the app a moment to finish handling the bracketed paste, so the
                # Enter submits instead of landing inside the pasted text.
                time.sleep(0.15)
            tmux_run("send-keys", "-t", pane_id, "--", "Enter")

        self._last_send_time = time.monotonic()
        if self._open_pane == pane_id:
            self._screen_interval = 0.1  # Speed up polling after send

        self.reply(req_id)

    def _clear_input(self, pane_id):
        """`send` with `replace`: empty the agent's input line first, or a paste is glued onto what it
        holds (Claude's and Codex's rewind put your old message back there). Down to its last row, End,
        then Ctrl+U for each row and each line break: on Claude Code 2.1.353 Ctrl+U clears a row back to
        its start, and at a row's start joins it to the row above (Ctrl+C would stop a turn in progress,
        Esc Esc on an empty line opens the rewind list). Returns None once the line reads empty, else why
        nothing may be pasted: it still holds text, or no input box we know shows."""
        harness = self._pane_harness(pane_id)
        unknown = "can't find the agent's input line on screen to empty it, so nothing was sent"
        for _ in range(2):
            snap = snapshot_pane(pane_id)
            held = parse_input(snap["text"], harness)
            if held is None:
                return unknown
            if not held:
                return None
            lines = [ANSI_RE.sub("", r).replace(" ", " ").rstrip() for r in snap["text"].split("\n")]
            first, last = _composer(lines, harness)
            y = snap["cursor"]["y"]
            down = last - y if first <= y <= last else 0
            keys = ["Down"] * down + ["C-e"] + ["C-u"] * (2 * (last - first) + 3)
            if harness == "claude" and any(input_hidden(snap["text"])):
                # Hundreds of Ctrl+U didn't empty a scrolled box (2.1.354); one Ctrl+C does, in an idle Claude
                if classify_screen_state(ANSI_RE.sub("", snap["text"])) != "idle":
                    return "Claude's input line holds a long text and Claude is working, so nothing was sent"
                keys = ["C-c"]
            tmux_run("send-keys", "-t", pane_id, "--", *keys)
            for _ in range(10):
                time.sleep(0.1)
                if parse_input(snapshot_pane(pane_id)["text"], harness) == "":
                    return None
        return f"{harness.capitalize()}'s input line still holds text, so nothing was sent"

    def _menu(self, pane_id):
        """The menu on the pane's screen right now, or None."""
        return parse_prompt(ANSI_RE.sub("", snapshot_pane(pane_id)["text"]), self._pane_harness(pane_id))

    def _op_pick(self, req_id, req):
        """One tap on a menu card: `option` or `apply` (an index) or `effort` ("Left" / "Right") of the menu
        whose id is `prompt`, and only while that menu is on screen. Where Enter confirms, it is sent only
        once the screen shows the highlight on the picked option: a miscounted arrow must not approve another."""
        pane_id = req.get("pane")
        if not pane_id:
            self.reply_error(req_id, "missing 'pane'")
            return
        menu = self._menu(pane_id)
        if menu is None or menu["id"] != req.get("prompt"):
            self.reply_error(req_id, "menu changed: the menu you answered is no longer on screen, so nothing was sent")
            return
        if req.get("effort") is not None:
            if req["effort"] not in ("Left", "Right") or "effort" not in menu:
                self.reply_error(req_id, "'effort' must be \"Left\" or \"Right\", on a menu with an effort level")
                return
            keys = [req["effort"]]
        else:
            field, items = ("option", menu["options"]) if req.get("option") is not None else ("apply", menu.get("apply", []))
            i = req.get(field)
            if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(items):
                self.reply_error(req_id, f"'{field}' must be the index of one of the menu's items")
                return
            keys = items[i].get("keys", [items[i]["key"]])
        confirm = len(keys) > 1 and keys[-1] == "Enter"
        if keys:
            tmux_run("send-keys", "-t", pane_id, "--", *(keys[:-1] if confirm else keys))
            self._typed(pane_id)
        if confirm:
            if not self._highlighted(pane_id, menu, i):
                self.reply_error(req_id, f"the highlight didn't reach \"{items[i]['label']}\", so Enter was not sent")
                return
            tmux_run("send-keys", "-t", pane_id, "--", "Enter")
            self._typed(pane_id)
        self.reply(req_id)

    def _highlighted(self, pane_id, menu, i):
        """Wait up to about a second for the highlight to rest on option `i` of `menu`: seen there twice in a
        row, as it passes over other rows on its way. A list that scrolled is matched by the label alone, if
        no other row has the same one."""
        before, seen = [o["label"] for o in menu["options"]], 0
        for _ in range(20):
            time.sleep(0.05)
            now = self._menu(pane_id)
            options = now["options"] if now and now["question"] == menu["question"] else []
            labels = [o["label"] for o in options]
            k = next((k for k, o in enumerate(options) if o["selected"]), None)
            there = k is not None and labels[k] == before[i] and (
                k == i if labels == before else labels.count(before[i]) == before.count(before[i]) == 1)
            seen = seen + 1 if there else 0
            if seen == 2:
                return True
        return False

    def _op_keys(self, req_id, req):
        pane_id = req.get("pane")
        if not pane_id:
            self.reply_error(req_id, "missing 'pane'")
            return
        keys = req.get("keys", [])
        if not isinstance(keys, list):
            self.reply_error(req_id, "'keys' must be a list")
            return

        for i, key in enumerate(keys):
            if i and key == keys[i - 1] == "Escape":
                time.sleep(ESC_GAP)  # back to back, agy 1.6.1 reads Esc Esc as one Alt+Esc: its rewind picker never opened
            # "--": a key such as "-" or "-l" is a key, never a send-keys option.
            tmux_run("send-keys", "-t", pane_id, "--", tmux_arg(str(key)))

        self._typed(pane_id)
        self.reply(req_id)

    def _op_image(self, req_id, req):
        """A pasted image from the open pane's transcript, by the id in a message's `images`."""
        image_id = req.get("image")  # not "id": that is the request's own id
        if not isinstance(image_id, str):
            self.reply_error(req_id, "missing 'image'")
            return
        path = self._transcript_path
        if not path:
            self.reply_error(req_id, "no transcript open")
            return
        try:
            data, media = image_from_transcript(path, image_id)
        except (OSError, ValueError) as e:
            self.reply_error(req_id, str(e))
            return
        self.reply(req_id, mediaType=media, data=data)

    def _op_file(self, req_id, req):
        """A file a link in a pane points at, read-only: `path` is the raw link target, resolved against
        `base` if given (a viewed file's folder), else the pane's agent folder (pane_agent_folder).
        Replies with the resolved path, `kind`, `size`, `line` and up to FILE_CHUNK bytes from `offset`
        (base64 `data`). Runs on its own thread, like history: a hung network mount must not stall the
        request loop. Always replies."""
        pane_id, target, base = req.get("pane"), req.get("path"), req.get("base")
        offset = req.get("offset", 0)
        if not pane_id:
            self.reply_error(req_id, "missing 'pane'")
            return
        if not isinstance(target, str) or not target.strip():
            self.reply_error(req_id, "missing 'path'")
            return
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            self.reply_error(req_id, "'offset' must be a whole number, 0 or more")
            return

        with self._file_lock:
            if self._file_reads >= 4:  # each is stuck in a read (a hung network mount): don't pile up threads
                busy = True
            else:
                busy, self._file_reads = False, self._file_reads + 1
        if busy:
            self.reply_error(req_id, "busy: 4 file reads are still waiting (a hung network mount?)")
            return

        def work():
            path = target
            try:
                folder, pid = pane_agent_folder(pane_id)
                root = base if isinstance(base, str) and base else folder
                path, line = resolve_file_link(target, root)
                view = (lambda p: proc_view(pid, p)) if pid else (lambda p: p)
                if "%" in target and target[:5].lower() != "file:" and not os.path.lexists(view(path)):
                    # [notes](My%20Notes.md): a markdown link's target is a URL, so it may be percent-encoded
                    alt, alt_line = resolve_file_link(urllib.parse.unquote(target), root)
                    if os.path.lexists(view(alt)):
                        path, line = alt, alt_line
                kind, size, data = read_file_chunk(view(path), offset)
                self.reply(req_id, path=path, kind=kind, size=size, line=line, offset=offset,
                           data=base64.b64encode(data).decode("ascii"))
            except ValueError as e:
                self.reply_error(req_id, f"{e}: {path}")
            except Exception as e:
                self.reply_error(req_id, f"{type(e).__name__}: {e}")
            finally:
                with self._file_lock:
                    self._file_reads -= 1

        threading.Thread(target=work, daemon=True).start()

    def _op_upload(self, req_id, req):
        """Save a file sent by the app (an image to show an agent) under UPLOAD_DIR, mode 600, and
        reply with its absolute path. `name` only supplies the extension. Files older than a week go.

        A big file can come in parts, so no single request line has to carry all of it: each part has
        the same `token` and a `part` of "first", "middle" or "last". The parts are appended to
        UPLOAD_DIR/.part-<token> (created O_EXCL on "first"); "last" renames it to the final name and
        replies with the path. At most UPLOAD_MAX decoded bytes per token (more deletes the part
        file); a part file untouched for UPLOAD_PART_MAX_AGE s is removed by the next upload call."""
        import base64, binascii
        token, part = req.get("token"), req.get("part")
        chunked = token is not None
        if chunked:
            if not isinstance(token, str) or not UPLOAD_TOKEN_RE.fullmatch(token):
                self.reply_error(req_id, "'token' must be 8-32 letters or digits")
                return
            if part not in ("first", "middle", "last"):
                self.reply_error(req_id, "'part' must be 'first', 'middle' or 'last'")
                return
        data = req.get("data")
        if not isinstance(data, str) or not data:
            self.reply_error(req_id, "missing 'data' (base64)")
            return
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            self.reply_error(req_id, "'data' is not base64")
            return
        ext = os.path.splitext(str(req.get("name") or ""))[1].lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,5}", ext):
            ext = ".bin"
        os.makedirs(UPLOAD_DIR, mode=0o700, exist_ok=True)
        now = time.time()
        for old, max_age in [(f, 7 * 86400) for f in glob.glob(os.path.join(UPLOAD_DIR, "*"))] + \
                [(f, UPLOAD_PART_MAX_AGE) for f in glob.glob(os.path.join(UPLOAD_DIR, ".part-*"))]:
            try:
                if now - os.path.getmtime(old) > max_age:
                    os.remove(old)
            except OSError:
                pass
        final = os.path.join(UPLOAD_DIR, time.strftime("%Y%m%d-%H%M%S-") + os.urandom(3).hex() + ext)
        if not chunked:
            if len(raw) > UPLOAD_MAX:
                self.reply_error(req_id, f"file too large ({len(raw)} bytes, max {UPLOAD_MAX})")
                return
            fd = os.open(final, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            self.reply(req_id, path=final)
            return

        part_path = os.path.join(UPLOAD_DIR, ".part-" + token)
        flags = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW
        try:
            fd = os.open(part_path, flags | os.O_CREAT | os.O_EXCL if part == "first" else flags, 0o600)
        except FileExistsError:
            self.reply_error(req_id, f"upload {token} was already started")
            return
        except FileNotFoundError:
            self.reply_error(req_id, f"unknown upload {token} (no first part, or it expired)")
            return
        with os.fdopen(fd, "wb") as f:
            size = os.fstat(f.fileno()).st_size + len(raw)
            if size <= UPLOAD_MAX:
                f.write(raw)
        if size > UPLOAD_MAX:
            try:
                os.remove(part_path)
            except OSError:
                pass
            self.reply_error(req_id, f"file too large (over {UPLOAD_MAX} bytes)")
            return
        if part == "last":
            os.rename(part_path, final)
            self.reply(req_id, path=final)
        else:
            self.reply(req_id)

    def _op_wheel(self, req_id, req):
        """Mouse-wheel notches into a pane whose program turned on mouse reporting (Claude's and other
        full-screen programs' own scrolling): `up` (toward older), `count` notches (1-50), at the pane's
        centre. SGR encoding when the program asked for it, else the legacy X10 bytes."""
        pane_id = req.get("pane")
        if not pane_id:
            self.reply_error(req_id, "missing 'pane'")
            return
        count = req.get("count", 1)
        if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 50:
            self.reply_error(req_id, "'count' must be 1-50")
            return
        info = tmux_run("display-message", "-p", "-t", pane_id,
                        "#{mouse_any_flag}#{mouse_standard_flag}#{mouse_button_flag},#{mouse_sgr_flag},"
                        "#{pane_width},#{pane_height}").strip().split(",")
        if len(info) < 4 or "1" not in info[0]:
            self.reply_error(req_id, "the pane's program has no mouse reporting on")
            return
        button = 64 if req.get("up") else 65
        x, y = int(info[2]) // 2 + 1, int(info[3]) // 2 + 1
        if info[1] == "1":
            seq = f"\x1b[<{button};{x};{y}M".encode()
        else:
            seq = b"\x1b[M" + bytes([32 + button, min(255, 32 + x), min(255, 32 + y)])
        tmux_run("send-keys", "-t", pane_id, "-H", *[f"{b:02x}" for b in seq * count])
        self._typed(pane_id)
        self.reply(req_id)

    def _op_type(self, req_id, req):
        """Characters typed live: sent literally (send-keys -l), no paste, no Enter."""
        pane_id = req.get("pane")
        if not pane_id:
            self.reply_error(req_id, "missing 'pane'")
            return
        text = req.get("text", "")
        if not isinstance(text, str):
            self.reply_error(req_id, "'text' must be a string")
            return
        if text:
            tmux_run("send-keys", "-t", pane_id, "-l", "--", tmux_arg(text))
        self._typed(pane_id)
        self.reply(req_id)

    def _typed(self, pane_id):
        """Input went to a pane: poll its screen fast, so the echo shows quickly."""
        self._last_send_time = time.monotonic()
        if self._open_pane == pane_id:
            self._screen_interval = 0.1

    def _op_new_window(self, req_id, req):
        args = ["new-window", "-P", "-F", "#{pane_id}"]
        session = req.get("session")
        if session:
            args += ["-t", f"{session}:"]
        cwd = req.get("cwd")
        if cwd:
            cwd = os.path.expanduser(cwd)  # tmux doesn't expand "~"
            if not os.path.isdir(cwd):  # tmux would quietly open the window in ~
                self.reply_error(req_id, f"no such folder: {cwd}")
                return
            args += ["-c", tmux_name(cwd)]
        name = req.get("name")
        if name:
            args += ["-n", tmux_name(name)]
        result = tmux_run(*args).strip()
        self.reply(req_id, **_type_command_reply(result, req.get("cmd")))

    def _op_split_pane(self, req_id, req):
        """Split a pane: a new pane right of or below it, in its directory unless cwd is given."""
        pane_id = req.get("pane")
        if not pane_id:
            self.reply_error(req_id, "missing 'pane'")
            return
        direction = req.get("direction", "right")
        if direction not in ("right", "below"):
            self.reply_error(req_id, "direction must be 'right' or 'below'")
            return
        args = ["split-window", "-t", pane_id, "-h" if direction == "right" else "-v", "-P", "-F", "#{pane_id}"]
        cwd = req.get("cwd")
        if cwd:
            cwd = os.path.expanduser(cwd)
        else:
            # The target's own directory, as a literal path. Don't pass "#{pane_current_path}" to -c:
            # run outside any client, tmux fills that format from the session's current window, so a
            # pane in another window got the directory of whatever window the user's client showed.
            cwd = tmux_run("display-message", "-p", "-t", pane_id, "#{pane_current_path}").rstrip("\n")
        if cwd:
            args += ["-c", tmux_name(cwd)]
        new = tmux_run(*args).strip()
        self.reply(req_id, **_type_command_reply(new, req.get("cmd")))

    def _op_list_dirs(self, req_id, req):
        """Subdirectories of a path, for the app's folder picker. On its own thread, one of `file`'s 4:
        a hung network mount must not stall the request loop. Always replies."""
        with self._file_lock:
            busy = self._file_reads >= 4
            self._file_reads += not busy
        if busy:
            self.reply_error(req_id, "busy: 4 file reads are still waiting (a hung network mount?)")
            return

        def shown(entry):
            if entry.name.startswith(".") and not req.get("hidden"):
                return False
            try:
                entry.name.encode()  # a name that isn't UTF-8 can't be sent, or asked for
                return entry.is_dir()
            except (OSError, UnicodeEncodeError):
                return False

        def work():
            try:
                path = os.path.abspath(os.path.expanduser(req.get("path") or "~"))
                if not os.path.isdir(path):
                    self.reply_error(req_id, f"not a directory: {path}")
                    return
                try:
                    with os.scandir(path) as entries:
                        dirs = sorted((e.name for e in entries if shown(e)), key=str.casefold)
                except OSError as e:
                    self.reply_error(req_id, f"can't read {path}: {e.strerror}")
                    return
                self.reply(req_id, path=path, parent=os.path.dirname(path) or path,
                           dirs=dirs[:LIST_DIRS_MAX], truncated=len(dirs) > LIST_DIRS_MAX)
            except Exception as e:
                self.reply_error(req_id, f"{type(e).__name__}: {e}")
            finally:
                with self._file_lock:
                    self._file_reads -= 1

        threading.Thread(target=work, daemon=True).start()

    def _op_make_dir(self, req_id, req):
        """Create one folder `name` inside `path` (`~` expanded), for the app's folder picker. `name` is
        a single path component; the parent must exist. Replies with the new folder's absolute path."""
        name = req.get("name")
        if not isinstance(name, str) or not name.strip() or name in (".", "..") or "/" in name or "\0" in name:
            self.reply_error(req_id, "folder name must be one non-empty path component")
            return
        parent = os.path.abspath(os.path.expanduser(req.get("path") or "~"))
        if not os.path.isdir(parent):
            self.reply_error(req_id, f"not a directory: {parent}")
            return
        target = os.path.join(parent, name)
        try:
            os.mkdir(target)
        except FileExistsError:
            self.reply_error(req_id, f"already exists: {name}")
            return
        except OSError as e:
            self.reply_error(req_id, f"can't create {name}: {e.strerror}")
            return
        self.reply(req_id, path=target)

    def _op_rename_window(self, req_id, req):
        pane_id = req.get("pane")
        if not pane_id:
            self.reply_error(req_id, "missing 'pane'")
            return
        name = req.get("name", "")
        tmux_run("rename-window", "-t", pane_id, "--", tmux_name(name))
        self.reply(req_id)

    def _op_kill_pane(self, req_id, req):
        pane_id = req.get("pane")
        if not pane_id:
            self.reply_error(req_id, "missing 'pane'")
            return
        tmux_run("kill-pane", "-t", pane_id)
        self.reply(req_id)

    def _op_search(self, req_id, req):
        """Search the session files of live agent panes. Runs on its own thread: reading every
        transcript can take seconds, and the request loop must keep answering pings."""
        query = (req.get("query") or "").strip()
        if not query:
            self.reply_error(req_id, "missing 'query'")
            return
        panes = [p for p in self._panes_cache if (p.get("claude") or {}).get("sessionId")]

        def work():  # always replies: an exception here would leave the app waiting 60 s
            try:
                limit = int(req.get("limit", 30))
                results = []
                for p in panes:
                    path = find_transcript(p["claude"]["sessionId"])
                    if not path:
                        continue
                    try:
                        n, snippets = search_transcript(path, query)
                    except OSError:
                        continue
                    except Exception as e:  # one unreadable transcript doesn't fail the search
                        log(f"search, pane {p['id']}: {type(e).__name__}: {e}")
                        continue
                    if n:
                        results.append({"pane": p["id"], "count": n, "snippets": snippets})
                results.sort(key=lambda r: -r["count"])
                self.reply(req_id, results=results[:limit])
            except Exception as e:
                self.reply_error(req_id, f"{type(e).__name__}: {e}")

        threading.Thread(target=work, daemon=True).start()

    def _op_mode(self, req_id, req):
        mode = req.get("mode")
        if mode not in ("foreground", "background"):
            self.reply_error(req_id, "mode must be 'foreground' or 'background'")
            return
        with self._open_lock:
            self._mode = mode
            if mode == "background":
                self._zoom_restore()  # the app re-sends `open` when it comes back
                self._open_pane = None
                self._transcript_norm = None
                self._transcript_path = None
        self.reply(req_id)

    # --- Background polling ---

    def _poll_loop(self):
        """Background thread: screen polling, unread sweeps, pane refreshes, state checks."""
        last_sweep = last_panes = last_state_check = -float("inf")  # time.monotonic()

        # Each step runs guarded: an exception in one is logged and reported as an `error` event,
        # and the loop carries on. Unguarded, it killed this thread while the request thread kept
        # answering pings, so the app showed "connected" with nothing updating.
        while self._running:
            now = time.monotonic()
            try:
                with self._open_lock:
                    # Transcript polling for the open agent pane: first, so a pi/Codex live block is
                    # anchored on a message that is on screen already (else it repeats the last turn)
                    if self._open_pane and self._transcript_norm and self._mode == "foreground":
                        self._guarded(self._poll_transcript)

                    # Screen polling for open pane
                    if self._open_pane and self._mode == "foreground":
                        self._guarded(self._poll_screen)

                # Pane list refresh (every 5s; every 1 s for a moment after a Codex rewind, whose new
                # segment file the pane scan finds)
                if self._panes_due or now - last_panes >= (1 if now < self._rewind_check_until else 5):
                    last_panes, self._panes_due = now, False
                    self._guarded(self._refresh_panes)

                # Unread sweep (every 3s, foreground only)
                if self._mode == "foreground" and now - last_sweep >= 3:
                    last_sweep = now
                    self._guarded(self._do_sweep)

                # State check for Claude panes (every 5s)
                if now - last_state_check >= 5:
                    last_state_check = now
                    self._guarded(self._check_states)
                    self._guarded(self._check_claude_activity)
            except Exception as e:  # outside any one step
                self._poll_error("_poll_loop", e)

            time.sleep(self._screen_interval if self._open_pane else 1)

    def _guarded(self, step):
        """Run one poll-loop step; an exception is reported, not raised."""
        try:
            step()
        except Exception as e:
            self._poll_error(step.__name__, e)

    def _poll_error(self, where, e):
        """Log the traceback and send an `error` event, at most once per ERROR_EVERY s per `where`."""
        now = time.monotonic()
        if now - self._error_times.get(where, -float("inf")) < ERROR_EVERY:
            return
        self._error_times[where] = now
        self._send_error(where, e)

    def _report_distinct(self, where, e):
        """Like _poll_error, for a step that would otherwise report the same failure on every poll:
        each distinct error goes out once (for the helper's lifetime), whatever the timing."""
        key = f"{where}: {type(e).__name__}: {e}"
        if key in self._errors_sent:
            return
        if len(self._errors_sent) > 200:
            self._errors_sent.clear()
        self._errors_sent.add(key)
        self._send_error(where, e)

    def _send_error(self, where, e):
        log(f"error in {where}:")
        for line in "".join(traceback.format_exception(type(e), e, e.__traceback__)).splitlines():
            log(line)
        self.emit_event("error", error=f"{type(e).__name__}: {e}"[:200], where=where)

    def _poll_screen(self):
        """Check if the open pane's screen changed and emit a screen event."""
        pane_id = self._open_pane
        if not pane_id:
            return

        try:
            snap = snapshot_pane(pane_id)
        except RuntimeError as e:
            # The pane closed (or tmux is stuck): poll it every 2 s instead of every 100 ms until the
            # app closes it, and report it once per run of failures, not on every poll.
            self._screen_interval = SCREEN_FAIL_INTERVAL
            if not self._screen_failing:
                self._screen_failing = True
                if "can't find pane" not in str(e):  # a closed pane: the pane list tells the app; report real failures
                    self._send_error("_poll_screen", e)
            return
        self._screen_failing = False
        # The agent left the foreground (^C, /exit): list the panes now, not at the next 5 s refresh, so
        # the app leaves the chat view.
        was, self._open_cmd = self._open_cmd, snap.get("cmd")
        if was and was != self._open_cmd and self._pane_harness(pane_id):
            self._panes_due = True

        h = self._screen_key(pane_id, snap)
        if h != self._screen_hash or (not snap["alt"] and snap["historySize"] != self._hist):
            self._last_screen_change = time.monotonic()
            self._screen_interval = 0.1  # Speed up after change
            snap = self._emit_screen(pane_id, snap)
            self._screen_hash = self._screen_key(pane_id, snap)
            self._emit_session(snap)
        else:
            # Slow down gradually: increase interval up to 1s
            elapsed = time.monotonic() - max(self._last_screen_change, self._last_send_time)
            if elapsed > 5:
                self._screen_interval = min(1.0, self._screen_interval + 0.1)
            elif elapsed > 2:
                self._screen_interval = 0.5

    def _pane_harness(self, pane_id):
        """The agent the pane list says runs in the pane ("claude", "pi", "codex", "agy"), or None."""
        return next(((p.get("claude") or {}).get("harness", "claude") for p in self._panes_cache
                     if p["id"] == pane_id and p.get("claude")), None)

    def _screen_key(self, pane_id, snap):
        """What a screen event is made of besides the scrollback: the text, the pane's agent, its
        session file's kind and whether that has messages yet, whether Codex's turn is open (its live
        block), and the AskUserQuestion call a Claude
        menu is filled from. A fresh agent's static screen gets its intro card once the 5 s pane
        refresh has recognised the agent, and loses it once the first message shows up; a static
        question menu drawn before its call reached the transcript goes out again once it has."""
        ask = self._ask_input(self._transcript_path) if snap.get("prompt") and self._transcript_path \
            and type(self._transcript_norm) is TranscriptNormalizer else None
        # Codex's live block shows only while its turn is open, and Codex often finishes drawing before it
        # writes task_complete: the turn ending must count as a change, or the block stays up (2026-12-20)
        turn = codex_turn_open(self._transcript_path) \
            if type(self._transcript_norm) is CodexNormalizer and self._transcript_path else None
        return (hashlib.md5(snap["text"].encode()).hexdigest(), self._pane_harness(pane_id),
                type(self._transcript_norm).__name__, self._chat_empty, json.dumps(ask, sort_keys=True), turn)

    def _history_need(self, snap):
        """(lines of scrollback to send, reset?) for a snapshot, given what the app already has."""
        hs, limit, old = snap["historySize"], snap["historyLimit"], self._hist
        full = limit and hs >= limit
        if old is None or hs < old or hs - old > HISTORY_SEND or (
                full and hs == old and time.monotonic() - self._hist_reset_t > 2):
            return min(hs, HISTORY_SEND), True
        return max(0, hs - old), False

    ASK_READ_EVERY = 2.0  # s: at most one ask_question_input read per path in this time

    def _ask_input(self, path):
        """ask_question_input, cached per (path, size) and read at most once per ASK_READ_EVERY s per
        path: the screen is polled up to 10 times a second while a menu is up, and a transcript that
        grows meanwhile (a subagent writing) would otherwise cost an 8 MB tail read every poll."""
        c_path, c_size, c_t, c_val = self._ask_cache
        now = time.monotonic()
        if c_path == path and now - c_t < self.ASK_READ_EVERY:
            return c_val
        try:
            size = os.path.getsize(path)
        except OSError:
            return None
        if (c_path, c_size) != (path, size):
            c_val = ask_question_input(path)
            self._ask_cache = (path, size, now, c_val)
        return c_val

    PI_LIVE_MAX_ROWS = 600

    def _pi_live(self, snap, harness="pi"):
        """The open pi pane's turn in progress, grown across screen polls (pi_merge_live) so rows that
        scroll off pi's screen stay, and unwrapped (pi_reflow). Reset when the turn ends, a new prompt
        starts one, or the pane width changes (pi re-wraps everything then). At most PI_LIVE_MAX_ROWS
        rows are kept, dropped from the top. Codex: its block (codex_live_block) while its turn is open;
        agy: agy_live_block; the same way, except that a block anchored on your message's echo is the
        whole turn and replaces what was kept (Codex redraws rows in place, which the merge can't align)."""
        last_user = self._transcript_norm.last_user
        anchored = False
        if harness in ("codex", "agy"):
            block, anchored = agy_live(snap["text"], last_user) if harness == "agy" else \
                codex_live(snap["text"], last_user) if codex_turn_open(self._transcript_path) else (None, False)
            rows = block.split("\n") if block is not None else None
        else:
            rows = pi_live_rows(snap["text"], last_user)
        key = (last_user, snap["width"])
        if rows is None:
            self._pi_acc, self._pi_acc_key, self._pi_start = [], None, 0
            return None
        if key != self._pi_acc_key:
            self._pi_acc, self._pi_acc_key, self._pi_start = [], key, 0
        acc, start = (list(rows), 0) if anchored else pi_merge_live(self._pi_acc, rows, self._pi_start)
        cut = max(0, len(acc) - self.PI_LIVE_MAX_ROWS)
        self._pi_acc, self._pi_start = acc[cut:], max(0, start - cut)
        return "\n".join(_rstrip_ansi(r) for r in pi_reflow(self._pi_acc, snap["width"], REFLOW_MARGIN[harness]))

    def _emit_screen(self, pane_id, snap):
        """A screen event, plus the scrollback the app doesn't have yet. Returns the snapshot sent.

        `history` + `historyReset` replace the app's scrollback (on open, after a clear, or when
        tmux's history is full and lines roll off uncounted, at most every 2 s); `historyAppend`
        carries just the lines that scrolled off the top since the last event, counted by tmux's
        history_size. A full-screen program (alternate screen) has no scrollback: none is sent.

        The scrollback is captured in the same tmux invocation as the screen it sits above
        (snapshot_pane with `history`), and the count is taken from that invocation: if more lines
        scrolled off since `snap`, the count is redone (up to 3 times). Should it still move, that
        last capture goes out as a reset, which is right whatever the count: it is the lines
        directly above its own screen.
        """
        hist = None
        if not snap["alt"]:
            need, reset = self._history_need(snap)
            if need > 0:
                for attempt in range(3):
                    nsnap = snapshot_pane(pane_id, history=need)
                    if nsnap["alt"]:  # switched to a full-screen program meanwhile
                        snap, need, reset = nsnap, 0, False
                        break
                    again = self._history_need(nsnap)
                    snap = nsnap
                    if again == (need, reset):
                        break
                    need, reset = again
                    if need == 0 or attempt == 2:
                        reset = reset or attempt == 2
                        break
                hist = snap.get("historyText") if need > 0 else ""
                if hist is None:  # the count changed to one this capture doesn't hold
                    hist = ""
        harness = self._pane_harness(pane_id)
        # an agent with no session file yet, or one with no messages yet (Claude's new file after /clear): its screen's intro
        intro = parse_intro(snap["text"], harness) if harness and (self._transcript_norm is None or self._chat_empty) else None
        prompt, status = snap["prompt"], snap["status"]
        if harness != "claude":  # snapshot_pane reads the screen as Claude's
            plain_text = ANSI_RE.sub("", snap["text"])
            prompt = parse_prompt(plain_text, harness)
            status = parse_status(plain_text, harness) if harness else None
        if prompt and type(self._transcript_norm) is TranscriptNormalizer and self._transcript_path:
            try:
                prompt = enrich_prompt(prompt, self._ask_input(self._transcript_path))
            except Exception as e:  # enrichment is a nicety: never let it stop screen events
                self._poll_error("enrich_prompt", e)
        inp = parse_input(snap["text"], harness) if not prompt else None
        rewound = inp_part = None
        if inp and harness == "claude":
            hidden = any(input_hidden(snap["text"]))
            if hidden or INPUT_LABEL_RE.search(inp):  # not the text itself: taking it to edit would lose the rest
                texts = getattr(self._transcript_norm, "_user_texts", {})
                whole = whole_input(inp, hidden, reversed(list(texts.values())))
                inp, inp_part = whole, None if whole else inp
        if type(self._transcript_norm) is TranscriptNormalizer:
            # Claude's rewind writes nothing: its dialog ("Rewind") closes on the input box holding the
            # message rewound to ("Restore conversation", "Summarize from here"). Cut the chat there.
            # armed by the confirm step (its Restore… / Summarize… options), not the list: Esc out of the list
            # brings back whatever the input held, maybe a draft equal to an earlier message
            if prompt and prompt.get("question") == "Rewind" and any(
                    str(o.get("label", "")).startswith(("Restore", "Summarize")) for o in prompt.get("options") or []):
                self._rewind_armed = True
            elif inp is not None:
                armed, self._rewind_armed = self._rewind_armed, False
                rewound = self._transcript_norm.rewind_to(inp) if armed else None
                inp = rewound or inp  # that message's own text (not as Claude wrapped it)
        elif self._transcript_norm is not None and harness in ("agy", "codex"):
            # agy's rewind picker and Codex's rewind mode: once closed, the chat drops the abandoned branch
            # (agy: its database cut, _agy_recut; Codex: its new segment file, at a pane refresh) soon
            picking = bool(prompt) and (prompt.get("question", "").startswith("Rewind Conversation")
                                        if harness == "agy" else prompt.get("question") == "Rewind to a message")
            if picking:
                if harness == "agy" and not self._rewind_armed:
                    self._agy_db_floor = agy_db_max(self._transcript_path) if self._transcript_path else None
                self._rewind_armed = True
            elif self._rewind_armed and not prompt:
                self._rewind_armed = False
                self._rewind_check_until = time.monotonic() + REWIND_CHECK_S
        if harness == "codex" and prompt and prompt.get("question") == "Rewind to a message":
            pick = codex_backtrack_pick(snap["text"])  # it's in reverse video
            prompt = {**prompt, "detail": (f"Highlighted: {pick}\n" if pick else "") + prompt["detail"]}
        fields = dict(text=snap["text"], width=snap["width"], height=snap["height"], cursor=snap["cursor"],
                      intro=intro, prompt=prompt, status=status, input=inp, inputPart=inp_part, alt=snap["alt"], mouse=snap["mouse"])
        screen_harness = {PiNormalizer: "pi", CodexNormalizer: "codex", AgyNormalizer: "agy"}.get(type(self._transcript_norm))
        screen_queue = screen_harness is not None
        if screen_queue:
            live = self._pi_live(snap, screen_harness)
            fields["live"] = None if prompt else live  # a menu's rows would repeat the prompt card
            plain = [ANSI_RE.sub("", l).replace("\u00a0", " ").rstrip() for l in snap["text"].split("\n")]
            pending = {"pi": pi_pending, "codex": codex_pending, "agy": agy_pending}[screen_harness](plain)[1]
        if not snap["alt"]:
            # Each scrollback chunk is a capture of its own, its colours set from the defaults: a reset
            # first, or it takes on the colours the app's scrollback ends with (a prompt's bold blue).
            if reset:
                fields["history"] = "\x1b[0m" + hist if hist else ""
                fields["historyReset"] = True
                self._hist_reset_t = time.monotonic()
            elif hist:
                fields["historyAppend"] = "\x1b[0m" + hist
            self._hist = snap["historySize"]
        self.emit_event("screen", pane=pane_id, **fields)
        if screen_queue:
            self._emit_queued(pending)
        elif type(self._transcript_norm) is TranscriptNormalizer:
            self._claude_screen_queue = claude_pending(
                [ANSI_RE.sub("", l).replace("\u00a0", " ").rstrip() for l in snap["text"].split("\n")])
            self._emit_queued()
        if rewound is not None:
            n = self._transcript_norm
            save_rewind_head(self._transcript_path, n.head)
            messages, self._transcript_offset = n.read_tail(50)
            self._chat_empty = not messages
            self.emit_event("messages", pane=pane_id, initial=True, messages=messages, more=n.tail_more)
        return snap

    def _poll_transcript(self):
        """Check for new transcript lines and emit messages events."""
        if not self._transcript_path or not self._transcript_norm:
            return

        if self._transcript_path not in _normalizer_kind:
            # Attached before its first line was complete, so its format was unknown: attach again once it is
            normalizer_for(self._transcript_path)
            if self._transcript_path in _normalizer_kind:
                self._transcript_path = None
                self._attach_transcript()
            return

        # A read that fails (the file went away, a permission change) is retried next poll and
        # reported once. A line that fails to normalize was skipped by the reader: report it.
        try:
            new_msgs, updated_tools, new_offset = self._transcript_norm.read_forward_from(
                self._transcript_offset
            )
        except Exception as e:
            self._report_distinct("_poll_transcript", e)
            return
        for e in self._transcript_norm.line_errors:
            self._report_distinct("_poll_transcript", e)

        if self._transcript_norm.branched:
            # Rewound: the conversation continued from an older message. Reload the current branch.
            self._transcript_norm = normalizer_for(self._transcript_path)
            messages, self._transcript_offset = self._transcript_norm.read_tail(50)
            self._chat_empty = not messages
            self.emit_event("messages", pane=self._open_pane, initial=True, messages=messages,
                            more=self._transcript_norm.tail_more)
            self._agy_recut(True)
            self._emit_queued()
            self._emit_session()
            return

        if new_msgs:
            self._chat_empty = False
        if new_msgs or updated_tools:
            # Combine: new messages + updated tool messages
            all_msgs = new_msgs + updated_tools
            if all_msgs:
                self.emit_event("messages", pane=self._open_pane, initial=False,
                                messages=all_msgs)

        grew, self._transcript_offset = new_offset != self._transcript_offset, new_offset
        self._agy_recut(grew)
        self._emit_queued()
        self._emit_session()

    def _agy_recut(self, grew):
        """agy's rewind is in its database at once, in its transcript only with your next message: for
        REWIND_CHECK_S after its picker closed, and whenever the transcript of a conversation rewound
        before grows (a step of the abandoned turn written late), end the chat where the database does
        (AgyNormalizer.db_cut, kept in rewind.json) and send it again."""
        n = self._transcript_norm
        if not isinstance(n, AgyNormalizer) or not (
                time.monotonic() < self._rewind_check_until or (grew and rewind_head(self._transcript_path))):
            return
        if not n.db_cut(self._agy_db_floor):
            return
        self._rewind_check_until = 0
        save_rewind_head(self._transcript_path, n.head)
        messages, self._transcript_offset = n.read_tail(50)
        self._chat_empty = not messages
        self.emit_event("messages", pane=self._open_pane, initial=True, messages=messages, more=n.tail_more)

    def _refresh_panes(self):
        """Refresh the pane list and emit a panes event if anything changed."""
        self._server_changed()
        session = self._session
        try:
            new_panes = list_panes(session)
        except PaneListError as e:
            # Skip this cycle and keep the last list: report once per run of failures.
            if not self._panes_failing:
                self._panes_failing = True
                self._send_error("_refresh_panes", e)
            return
        self._panes_failing = False
        with self._open_lock:  # op `session` switches under it, and sends the new session's list itself
            if session == self._session:
                self._take_panes(new_panes)

    def _take_panes(self, new_panes):
        """Adopt a fresh listing (of the session chosen now). Call with _open_lock held."""
        self._merge_activity(new_panes)

        # Compare (excluding activity which changes often)
        def pane_key(p):
            cp = dict(p)
            cp.pop("activity", None)
            cp.pop("live", None)
            return json.dumps(cp, sort_keys=True)

        old_set = {p["id"]: pane_key(p) for p in self._panes_cache}
        new_set = {p["id"]: pane_key(p) for p in new_panes}

        if old_set != new_set or not self._panes_known:
            self._panes_known = True
            self._panes_cache = new_panes
            self._emit_panes(new_panes)
        else:
            self._panes_cache = new_panes
        self._states_fresh = True  # list_panes just read every agent pane's state: _check_states reuses it
        if self._open_pane and self._mode == "foreground":
            self._attach_transcript()

    def _do_sweep(self):
        """Run the unread sweep across all panes and decide which changes move a pane up.

        - Claude panes with a transcript: never from the screen (_check_claude_activity does it).
        - Full-screen programs: entering or leaving counts; redraws while running don't.
        - Normal screen: a change counts, unless the pane has been changing for LIVE_AFTER s
          without a QUIET_GAP s pause; then it is "live" and stays put until it goes quiet.
        """
        pane_ids = [p["id"] for p in self._panes_cache]
        changed = self._sweeper.sweep(pane_ids)
        now = int(time.time())
        for pane_id, t, kind in changed:
            if pane_id in self._claude_tracked or kind == "redraw":
                continue
            if kind == "alt":
                self._bursts.pop(pane_id, None)
                self._live.discard(pane_id)
                self._bump(pane_id, t)
                continue
            b = self._bursts.get(pane_id)
            if b is None or t - b[1] > QUIET_GAP:
                b = self._bursts[pane_id] = [t, t]
            b[1] = t
            if t - b[0] < LIVE_AFTER:
                self._bump(pane_id, t)
            elif pane_id not in self._live:
                self._live.add(pane_id)
                self.emit_event("activity", pane=pane_id, activity=self._pane_activity.get(pane_id, t), live=True)
        for pane_id in list(self._live):
            b = self._bursts.get(pane_id)
            if b is None or now - b[1] > QUIET_GAP:
                self._live.discard(pane_id)
                self._bursts.pop(pane_id, None)
                self.emit_event("activity", pane=pane_id, activity=self._pane_activity.get(pane_id, now), live=False)
        self._save_activity()

    def _check_claude_activity(self, emit=True):
        """Claude panes move up when their transcript gets a message the chat view shows."""
        tracked, paths = set(), set()
        for p in self._panes_cache:
            sid = (p.get("claude") or {}).get("sessionId")
            if not sid:
                continue
            # pi, Codex and sandboxed Claude: the path list_panes just found for the live process. A
            # sandboxed agent's file is read through /proc/<pid>/root, so a resumed session (new
            # process, same id) has a new path; the old one fails silently once that pid is gone,
            # which froze a resumed sbx pi in the inbox until the helper restarted.
            path = SESSION_FILES.get(sid) or self._transcript_paths.get(sid)
            if path is None or not os.path.exists(path):
                path = find_transcript(sid)
                if path is None:
                    continue
            self._transcript_paths[sid] = path
            pane_id = p["id"]
            tracked.add(pane_id)
            paths.add(path)
            try:  # one bad transcript must not stop the others' activity
                t, changed = self._transcripts.latest(path)
            except Exception as e:
                self._poll_error("_check_claude_activity", e)
                continue
            # A pane whose file changed (a resume, /new) is dated afresh by its newest message.
            first = pane_id not in self._claude_tracked or self._pane_transcript.get(pane_id) != path
            self._pane_transcript[pane_id] = path
            if (changed or first) and t and t != self._pane_activity.get(pane_id):
                if emit:
                    self._bump(pane_id, t)
                else:
                    self._pane_activity[pane_id] = t
        self._claude_tracked = tracked
        self._transcripts.prune(paths)

    def _check_states(self):
        """Check Claude pane states and emit state events on change.

        Runs in the same poll pass as _refresh_panes (both every 5 s), whose list_panes() has just
        captured every agent pane's screen for its state: that state is used rather than capturing
        each screen a second time. Without a fresh refresh (it failed), the state is read here."""
        fresh, self._states_fresh = self._states_fresh, False
        for p in self._panes_cache:
            claude = p.get("claude")
            if not claude:
                continue
            pane_id = p["id"]
            sid = claude.get("sessionId")
            if fresh and claude.get("state"):
                new_state = claude["state"]
            else:
                new_state = get_session_state(sid, pane_id, claude.get("harness", "claude"))
            old_state = self._pane_states.get(pane_id)
            if new_state != old_state:
                self._pane_states[pane_id] = new_state
                if old_state is not None:  # Don't emit on first check
                    prompt = None
                    if new_state == "waiting":  # carry the menu so a notification can show it
                        try:
                            prompt = parse_prompt(tmux_run("capture-pane", "-p", "-J", "-t", pane_id),  # -J: the id of screen events
                                                  claude.get("harness", "claude"))
                        except RuntimeError:
                            pass
                    self.emit_event("state", pane=pane_id, state=new_state, prev=old_state, prompt=prompt)


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def log(msg):
    """Write to stderr for diagnostics."""
    print(f"[tdroid-agent] {msg}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# CLI commands
# ---------------------------------------------------------------------------

def installed_file():
    """What tells an installed helper from the one that replaces it. A symlink itself, not its target: edits in
    a checkout don't count, making the link again (`ln -sfn`) does."""
    try:
        st = os.lstat(sys.argv[0])
        return st.st_ino, st.st_mtime_ns
    except OSError:
        return None


def cmd_serve(args):
    """Run the protocol server."""
    server = Server()

    def on_signal(signum, frame):  # SIGTERM/SIGHUP: finish the queued input and put the window back first
        # On its own thread: the interrupted main thread may be holding the queue's lock.
        threading.Thread(target=server._leave, daemon=True).start()
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)
    unzoom_orphans()
    server.run()


def cmd_list(args):
    """Print panes as JSON (exit 1 with the error when tmux couldn't list them)."""
    try:
        panes = list_panes()
    except PaneListError as e:
        sys.exit(f"tdroid-agent: {e}")
    print(json.dumps(panes, indent=2, ensure_ascii=False))


def cmd_snapshot(args):
    """Print a pane snapshot."""
    snap = snapshot_pane(args.pane, scrollback=getattr(args, "scrollback", 0))
    print(json.dumps(snap, indent=2, ensure_ascii=False))


def cmd_messages(args):
    """Print normalized messages from a transcript file."""
    path = args.transcript
    count = args.count if hasattr(args, "count") and args.count else None

    messages, norm = normalize_transcript_file(path, count)
    print(json.dumps(messages, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(prog="tdroid-agent",
                                     description="Server helper for tmux-droid")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("serve", help="Run the protocol server")

    sub.add_parser("list", help="List panes as JSON")

    snap_p = sub.add_parser("snapshot", help="Snapshot a pane")
    snap_p.add_argument("pane", help="Pane ID (e.g. %%53)")
    snap_p.add_argument("--scrollback", type=int, default=0)

    msg_p = sub.add_parser("messages", help="Print normalized transcript messages")
    msg_p.add_argument("transcript", help="Path to .jsonl transcript")
    msg_p.add_argument("count", nargs="?", type=int, default=None,
                       help="Number of messages (default: all)")

    args = parser.parse_args()
    if args.command is None:
        parser.print_help()
        sys.exit(1)

    {"serve": cmd_serve, "list": cmd_list, "snapshot": cmd_snapshot,
     "messages": cmd_messages}[args.command](args)


if __name__ == "__main__":
    main()
