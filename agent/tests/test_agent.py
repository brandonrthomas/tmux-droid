#!/usr/bin/env python3
"""Tests for tdroid-agent.

All tmux operations use a private server via TDROID_TMUX_SOCKET.
Transcript fixtures are synthetic. No real pane contents or transcript text is printed.
"""

import datetime
import io
import json
import re
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

# Ensure the agent module is importable
AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, AGENT_DIR)

SOCKET_NAME = f"tdroid-test-{os.getpid()}"
# Set before importing the agent, so its module-level default can never be the real
# tmux server (which holds the user's live sessions).
os.environ["TDROID_TMUX_SOCKET"] = SOCKET_NAME
# Likewise keep every agent (in-process and `serve` children) away from the real ~/.claude
# (registry, transcripts) and ~/.cache/tdroid (hook state, saved activity).
TEST_HOME = tempfile.mkdtemp(prefix="tdroid-test-")
os.environ["TDROID_CLAUDE_DIR"] = os.path.join(TEST_HOME, "claude")
os.environ["TDROID_STATE_DIR"] = os.path.join(TEST_HOME, "cache", "state")

import tdroid_agent
AGENT_SCRIPT = os.path.join(AGENT_DIR, "tdroid_agent.py")


def tmux(*args, check=True, input_data=None):
    """Run a tmux command against the test server."""
    # -f /dev/null: the developer's ~/.tmux.conf may auto-restore their saved layout
    # (tmux-resurrect/continuum) into any newly started server, including this one.
    cmd = ["tmux", "-f", "/dev/null", "-L", SOCKET_NAME] + list(args)
    r = subprocess.run(cmd, capture_output=True, text=True, input=input_data, timeout=10)
    if check and r.returncode != 0:
        raise RuntimeError(f"tmux error: {r.stderr.strip()}")
    return r.stdout


def kill_test_server():
    """Kill the test tmux server and wait for its socket to go away.

    tmux removes the socket as the server exits; a new-session that connects in between gets
    "server exited unexpectedly" (seen once per few full runs before this wait).
    """
    try:
        subprocess.run(["tmux", "-L", SOCKET_NAME, "kill-server"],
                       capture_output=True, timeout=5)
    except (subprocess.TimeoutExpired, Exception):
        pass
    sock = os.path.join(f"/tmp/tmux-{os.getuid()}", SOCKET_NAME)
    for _ in range(40):
        if not os.path.exists(sock):
            break
        time.sleep(0.05)


def ensure_test_session():
    """Ensure a test tmux session exists."""
    try:
        tmux("has-session", "-t", "test", check=True)
    except RuntimeError:
        tmux("new-session", "-d", "-s", "test", "-x", "80", "-y", "24")


def wait_for_text(pane, text, timeout=10):
    """Wait until the pane shows `text`: a fixed sleep is too short on a loaded machine."""
    deadline = time.time() + timeout
    while text not in tmux("capture-pane", "-p", "-t", pane):
        if time.time() > deadline:
            raise AssertionError(f"pane {pane} never showed {text!r}")
        time.sleep(0.05)


class AgentProcess:
    """Manages a tdroid-agent serve subprocess talking to the test server."""

    def __init__(self, extra_env=None):
        env = os.environ.copy()
        env["TDROID_TMUX_SOCKET"] = SOCKET_NAME
        if extra_env:
            env.update(extra_env)
        self.proc = subprocess.Popen(
            [sys.executable, AGENT_SCRIPT, "serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
        )
        self._reader_thread = None
        self._lines = []
        self._lock = threading.Lock()
        self._start_reader()

    def _start_reader(self):
        def reader():
            try:
                for line in self.proc.stdout:
                    with self._lock:
                        self._lines.append(line.strip())
            except (ValueError, OSError):
                pass
        self._reader_thread = threading.Thread(target=reader, daemon=True)
        self._reader_thread.start()

    def send(self, obj):
        """Send a JSON request."""
        line = json.dumps(obj) + "\n"
        self.proc.stdin.write(line)
        self.proc.stdin.flush()

    def read_lines(self, timeout=5, count=None):
        """Read accumulated lines, waiting up to timeout for at least count lines."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                if count and len(self._lines) >= count:
                    break
            time.sleep(0.1)
        with self._lock:
            result = list(self._lines)
            self._lines.clear()
        return result

    def read_until(self, predicate, timeout=5):
        """Read lines until predicate(parsed_line) is true. Returns all lines including the match."""
        deadline = time.time() + timeout
        collected = []
        while time.time() < deadline:
            with self._lock:
                new_lines = list(self._lines)
                self._lines.clear()
            for l in new_lines:
                collected.append(l)
                try:
                    obj = json.loads(l)
                    if predicate(obj):
                        return collected
                except json.JSONDecodeError:
                    pass
            time.sleep(0.05)
        return collected

    def close(self, timeout=5):
        """Close stdin and wait for exit."""
        try:
            self.proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=2)

    def kill(self):
        try:
            self.proc.kill()
        except OSError:
            pass
        self.proc.wait(timeout=2)


# ===================================================================
# Protocol tests
# ===================================================================

class TestProtocol(unittest.TestCase):
    """Test protocol round-trips by spawning 'serve' as a subprocess."""

    @classmethod
    def setUpClass(cls):
        kill_test_server()
        # Create a session
        tmux("new-session", "-d", "-s", "test", "-x", "80", "-y", "24")
        # Give it a moment
        time.sleep(0.3)

    @classmethod
    def tearDownClass(cls):
        kill_test_server()
        # Clean stale socket
        sock = f"/tmp/tmux-{os.getuid()}/{SOCKET_NAME}"
        if os.path.exists(sock):
            try:
                os.unlink(sock)
            except OSError:
                pass

    def _start_agent(self, extra_env=None):
        agent = AgentProcess(extra_env=extra_env)
        self.addCleanup(agent.kill)
        return agent

    def test_hello_and_panes(self):
        """On start, agent sends hello then panes."""
        agent = self._start_agent()
        lines = agent.read_lines(timeout=3, count=2)
        self.assertGreaterEqual(len(lines), 2, f"Expected >=2 lines, got {len(lines)}")

        hello = json.loads(lines[0])
        self.assertEqual(hello["ev"], "hello")
        self.assertEqual(hello["agent"], "tdroid-agent")
        self.assertEqual(hello["version"], "0.4.0")
        self.assertEqual(hello["proto"], 1)
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=io.StringIO())
        self.assertEqual(hello["ops"], list(srv._ops()))
        for op in ("ping", "open", "history", "keys", "type", "search", "mode"):
            self.assertIn(op, hello["ops"])
        self.assertIn("host", hello)
        self.assertIn("tmux", hello)

        panes_ev = json.loads(lines[1])
        self.assertEqual(panes_ev["ev"], "panes")
        self.assertIsInstance(panes_ev["panes"], list)
        self.assertGreater(len(panes_ev["panes"]), 0)

        # Check pane object structure
        p = panes_ev["panes"][0]
        self.assertIn("id", p)
        self.assertTrue(p["id"].startswith("%"))
        self.assertIn("session", p)
        self.assertIn("window", p)
        self.assertIn("windowName", p)
        self.assertIn("index", p)
        self.assertIn("cwd", p)
        self.assertIn("cmd", p)
        self.assertIn("active", p)
        self.assertIn("width", p)
        self.assertIn("height", p)
        self.assertIn("activity", p)
        self.assertIn("claude", p)

        agent.close()

    def test_ping(self):
        """ping returns a timestamp."""
        agent = self._start_agent()
        agent.read_lines(timeout=2, count=2)  # hello + panes
        agent.send({"id": 1, "op": "ping"})
        lines = agent.read_until(lambda o: o.get("id") == 1, timeout=3)
        reply = None
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 1:
                reply = obj
                break
        self.assertIsNotNone(reply)
        self.assertTrue(reply["ok"])
        self.assertIn("t", reply)
        self.assertIsInstance(reply["t"], float)
        agent.close()

    def test_list(self):
        """list returns panes."""
        agent = self._start_agent()
        agent.read_lines(timeout=2, count=2)
        agent.send({"id": 2, "op": "list"})
        lines = agent.read_until(lambda o: o.get("id") == 2, timeout=3)
        reply = None
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 2:
                reply = obj
                break
        self.assertIsNotNone(reply)
        self.assertTrue(reply["ok"])
        self.assertIsInstance(reply["panes"], list)
        agent.close()

    def test_open_screen_event(self):
        """open triggers a screen event."""
        agent = self._start_agent()
        initial = agent.read_lines(timeout=2, count=2)
        panes_ev = json.loads(initial[1])
        pane_id = panes_ev["panes"][0]["id"]

        agent.send({"id": 3, "op": "open", "pane": pane_id})

        # Should get a reply and a screen event
        lines = agent.read_until(
            lambda o: o.get("ev") == "screen",
            timeout=5
        )

        reply_found = False
        screen_found = False
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 3:
                reply_found = True
                self.assertTrue(obj["ok"])
            if obj.get("ev") == "screen":
                screen_found = True
                self.assertEqual(obj["pane"], pane_id)
                self.assertIn("text", obj)
                self.assertIn("width", obj)
                self.assertIn("height", obj)
                self.assertIn("cursor", obj)

        self.assertTrue(reply_found, "No reply for open")
        self.assertTrue(screen_found, "No screen event after open")
        agent.close()

    def test_scrollback(self):
        """Scrollback on open, then only newly scrolled lines: together they reproduce the output."""
        tmux("kill-session", "-t", "sb", check=False)
        tmux("new-session", "-d", "-s", "sb", "-x", "80", "-y", "10", "bash --norc --noprofile")
        self.addCleanup(lambda: tmux("kill-session", "-t", "sb", check=False))
        pane = tmux("list-panes", "-t", "sb", "-F", "#{pane_id}").strip()
        tmux("send-keys", "-t", pane, "clear; tmux clear-history 2>/dev/null; seq 1 40", "Enter")
        time.sleep(1)
        agent = self._start_agent()
        agent.read_lines(timeout=2, count=2)
        agent.send({"id": 2, "op": "open", "pane": pane})
        first = json.loads(agent.read_until(lambda o: o.get("ev") == "screen", timeout=5)[-1])
        self.assertTrue(first.get("historyReset"))
        history = first["history"].splitlines()
        tmux("send-keys", "-t", pane, "seq 41 75", "Enter")
        last = None
        for _ in range(20):
            for l in agent.read_lines(timeout=0.5):
                o = json.loads(l)
                if o.get("ev") == "screen":
                    history += (o.get("historyAppend") or "").splitlines()
                    last = o
            if last and "75" in last["text"].split():
                break
        plain = [tdroid_agent.ANSI_RE.sub("", l).strip() for l in history + last["text"].splitlines()]  # chunks start with a reset
        nums = [l for l in plain if l.isdigit()]
        self.assertEqual(nums, [str(i) for i in range(1, 76)])
        agent.close()

    def test_type_literal(self):
        """type sends characters literally: no paste, no Enter, key names and dashes stay text."""
        tmux("kill-session", "-t", "ty", check=False)
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        out, script = os.path.join(d, "keys"), os.path.join(d, "reader.py")
        with open(script, "w") as f:  # records raw bytes until 2 s of quiet
            f.write("import os, sys, tty, select\nfd = 0\ntty.setraw(fd)\nb = b''\n"
                    "while select.select([fd], [], [], 2)[0]:\n    b += os.read(fd, 64)\n"
                    f"open({out!r}, 'wb').write(b)\n")
        tmux("new-session", "-d", "-s", "ty", "-x", "80", "-y", "10", f"python3 -I {script}")
        self.addCleanup(lambda: tmux("kill-session", "-t", "ty", check=False))
        time.sleep(0.5)
        pane = tmux("list-panes", "-t", "ty", "-F", "#{pane_id}").strip()
        agent = self._start_agent()
        agent.read_lines(timeout=2, count=2)
        agent.send({"id": 2, "op": "type", "pane": pane, "text": "-l Enter é"})
        agent.send({"id": 3, "op": "keys", "pane": pane, "keys": ["BSpace"]})
        agent.read_until(lambda o: o.get("id") == 3, timeout=5)
        agent.close()
        for _ in range(30):
            if os.path.exists(out):
                break
            time.sleep(0.2)
        with open(out, "rb") as f:
            self.assertEqual(f.read(), "-l Enter é".encode() + b"\x7f")

    def test_keys_starting_with_dash(self):
        """A key that starts with "-" is a key, not a send-keys option: tmux sends it as text."""
        tmux("kill-session", "-t", "kd", check=False)
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        out, script = os.path.join(d, "keys"), os.path.join(d, "reader.py")
        with open(script, "w") as f:  # records raw bytes until 2 s of quiet
            f.write("import os, sys, tty, select\nfd = 0\ntty.setraw(fd)\nb = b''\n"
                    "while select.select([fd], [], [], 2)[0]:\n    b += os.read(fd, 64)\n"
                    f"open({out!r}, 'wb').write(b)\n")
        tmux("new-session", "-d", "-s", "kd", "-x", "80", "-y", "10", f"python3 -I {script}")
        self.addCleanup(lambda: tmux("kill-session", "-t", "kd", check=False))
        time.sleep(0.5)
        pane = tmux("list-panes", "-t", "kd", "-F", "#{pane_id}").strip()
        agent = self._start_agent()
        agent.read_lines(timeout=2, count=2)
        agent.send({"id": 2, "op": "keys", "pane": pane, "keys": ["-", "-l", "x", "Enter"]})
        lines = agent.read_until(lambda o: o.get("id") == 2, timeout=5)
        agent.close()
        self.assertTrue([o for o in map(json.loads, lines) if o.get("id") == 2][0]["ok"])
        for _ in range(30):
            if os.path.exists(out):
                break
            time.sleep(0.2)
        with open(out, "rb") as f:
            self.assertEqual(f.read(), b"--lx\r")

    def test_send_text(self):
        """send pastes text into a pane."""
        agent = self._start_agent()
        initial = agent.read_lines(timeout=2, count=2)
        pane_id = json.loads(initial[1])["panes"][0]["id"]

        agent.send({"id": 4, "op": "send", "pane": pane_id, "text": "echo hello-tdroid", "enter": True})
        lines = agent.read_until(lambda o: o.get("id") == 4, timeout=3)
        reply = None
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 4:
                reply = obj
                break
        self.assertIsNotNone(reply)
        self.assertTrue(reply["ok"])

        # Verify text arrived by snapshot
        time.sleep(0.5)
        snap_text = tmux("capture-pane", "-p", "-t", pane_id)
        self.assertIn("hello-tdroid", snap_text)
        agent.close()

    def test_send_multiline(self):
        """send handles multi-line text as a single paste."""
        agent = self._start_agent()
        initial = agent.read_lines(timeout=2, count=2)
        pane_id = json.loads(initial[1])["panes"][0]["id"]

        multi = "line1\nline2\nline3"
        agent.send({"id": 5, "op": "send", "pane": pane_id, "text": multi, "enter": False})
        lines = agent.read_until(lambda o: o.get("id") == 5, timeout=3)
        reply = None
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 5:
                reply = obj
                break
        self.assertIsNotNone(reply)
        self.assertTrue(reply["ok"])
        agent.close()

    def test_keys(self):
        """keys sends key sequences."""
        agent = self._start_agent()
        initial = agent.read_lines(timeout=2, count=2)
        pane_id = json.loads(initial[1])["panes"][0]["id"]

        agent.send({"id": 6, "op": "keys", "pane": pane_id, "keys": ["C-c"]})
        lines = agent.read_until(lambda o: o.get("id") == 6, timeout=3)
        reply = None
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 6:
                reply = obj
                break
        self.assertIsNotNone(reply)
        self.assertTrue(reply["ok"])
        agent.close()

    def test_snapshot(self):
        """snapshot returns screen content."""
        agent = self._start_agent()
        initial = agent.read_lines(timeout=2, count=2)
        pane_id = json.loads(initial[1])["panes"][0]["id"]

        agent.send({"id": 7, "op": "snapshot", "pane": pane_id})
        lines = agent.read_until(lambda o: o.get("id") == 7, timeout=3)
        reply = None
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 7:
                reply = obj
                break
        self.assertIsNotNone(reply)
        self.assertTrue(reply["ok"])
        self.assertIn("text", reply)
        self.assertIn("width", reply)
        self.assertIn("height", reply)
        self.assertIn("cursor", reply)
        self.assertIn("x", reply["cursor"])
        self.assertIn("y", reply["cursor"])
        agent.close()

    def test_new_window_rename_kill(self):
        """new-window, rename-window, and kill-pane work."""
        agent = self._start_agent()
        initial = agent.read_lines(timeout=2, count=2)

        # Create new window
        agent.send({"id": 10, "op": "new-window", "session": "test", "name": "testwin"})
        lines = agent.read_until(lambda o: o.get("id") == 10, timeout=3)
        reply = None
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 10:
                reply = obj
                break
        self.assertIsNotNone(reply)
        self.assertTrue(reply["ok"])
        new_pane = reply["pane"]
        self.assertTrue(new_pane.startswith("%"))

        # Rename window
        agent.send({"id": 11, "op": "rename-window", "pane": new_pane, "name": "renamed"})
        lines = agent.read_until(lambda o: o.get("id") == 11, timeout=3)
        reply = None
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 11:
                reply = obj
                break
        self.assertIsNotNone(reply)
        self.assertTrue(reply["ok"])

        # Kill pane
        agent.send({"id": 12, "op": "kill-pane", "pane": new_pane})
        lines = agent.read_until(lambda o: o.get("id") == 12, timeout=3)
        reply = None
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 12:
                reply = obj
                break
        self.assertIsNotNone(reply)
        self.assertTrue(reply["ok"])
        agent.close()

    def test_split_pane(self):
        """split-pane makes a pane beside/below the target, in the given or inherited directory."""
        tmux("kill-session", "-t", "sp", check=False)
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        start = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, start, True)
        # The session starts elsewhere and the pane cd's into d: tmux's own default (the session's
        # start directory) would then differ from the pane's directory.
        tmux("new-session", "-d", "-s", "sp", "-x", "100", "-y", "30", "-c", start, "bash --norc --noprofile")
        self.addCleanup(lambda: tmux("kill-session", "-t", "sp", check=False))
        pane = tmux("list-panes", "-t", "sp", "-F", "#{pane_id}").strip()
        tmux("send-keys", "-t", pane, f"cd {d}", "Enter")
        for _ in range(20):
            if tmux("display-message", "-p", "-t", pane, "#{pane_current_path}").strip() == d:
                break
            time.sleep(0.1)
        # Another window, in another directory, is the session's current one (as when the user's
        # client shows a different window): tmux would fill a "#{pane_current_path}" -c from it.
        tmux("new-window", "-t", "sp:", "-c", start, "bash --norc --noprofile")
        agent = self._start_agent()
        agent.read_lines(timeout=2, count=2)
        agent.send({"id": 2, "op": "split-pane", "pane": pane, "direction": "below", "cmd": "sleep 30"})
        r = json.loads(agent.read_until(lambda o: o.get("id") == 2, timeout=5)[-1])
        self.assertTrue(r["ok"], r)
        new = r["pane"]
        info = dict(l.split(" ", 1) for l in tmux("list-panes", "-t", pane, "-F", "#{pane_id} #{pane_current_path}").splitlines())
        self.assertEqual(info[new], d)  # the source pane's directory, not the session's start
        self.assertEqual(len(info), 2)  # this window only
        agent.send({"id": 3, "op": "split-pane", "pane": pane, "direction": "sideways"})
        self.assertFalse(json.loads(agent.read_until(lambda o: o.get("id") == 3, timeout=5)[-1])["ok"])
        agent.close()

    def test_list_dirs_bad_name_and_hung_mount(self):
        """A folder name that isn't UTF-8 is left out; a listing that hangs doesn't hold up a ping."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        os.mkdir(os.path.join(d, "good"))
        os.mkdir(os.path.join(os.fsencode(d), b"bad\xff"))
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        hang, real = threading.Event(), os.scandir

        def scandir(path):
            hang.wait(10)
            return real(path)

        def reply(rid):
            for _ in range(100):
                for o in map(json.loads, list(out.lines)):
                    if o.get("id") == rid:
                        return o
                time.sleep(0.05)
        with mock.patch.object(tdroid_agent.os, "scandir", scandir):
            for rid in range(1, 6):
                srv._handle_request(json.dumps({"id": rid, "op": "list-dirs", "path": d}))
            srv._handle_request(json.dumps({"id": 6, "op": "ping"}))
            self.assertTrue(json.loads(out.lines[-1])["ok"])
            self.assertIn("busy", reply(5)["error"])
            hang.set()
            self.assertEqual(reply(1)["dirs"], ["good"])
            for rid in (2, 3, 4):
                self.assertTrue(reply(rid)["ok"])
        for _ in range(100):
            if srv._file_reads == 0:
                break
            time.sleep(0.05)
        self.assertEqual(srv._file_reads, 0)

    def test_list_dirs(self):
        """list-dirs: sorted subdirectories, hidden ones on request, capped, errors for non-dirs."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        for n in ("beta", "Alpha", ".hidden", "gamma"):
            os.mkdir(os.path.join(d, n))
        open(os.path.join(d, "file.txt"), "w").close()
        os.symlink(os.path.join(d, "beta"), os.path.join(d, "link-to-beta"))
        agent = self._start_agent()
        agent.read_lines(timeout=2, count=2)
        agent.send({"id": 2, "op": "list-dirs", "path": d})
        r = json.loads(agent.read_until(lambda o: o.get("id") == 2, timeout=5)[-1])
        self.assertEqual(r["dirs"], ["Alpha", "beta", "gamma", "link-to-beta"])
        self.assertEqual((r["path"], r["parent"], r["truncated"]), (d, os.path.dirname(d), False))
        agent.send({"id": 3, "op": "list-dirs", "path": d, "hidden": True})
        self.assertEqual(json.loads(agent.read_until(lambda o: o.get("id") == 3, timeout=5)[-1])["dirs"][0], ".hidden")
        agent.send({"id": 4, "op": "list-dirs", "path": os.path.join(d, "file.txt")})
        self.assertFalse(json.loads(agent.read_until(lambda o: o.get("id") == 4, timeout=5)[-1])["ok"])
        agent.send({"id": 5, "op": "list-dirs", "path": "/"})
        r = json.loads(agent.read_until(lambda o: o.get("id") == 5, timeout=5)[-1])
        self.assertEqual((r["path"], r["parent"]), ("/", "/"))
        agent.close()

    def test_malformed_line(self):
        """A malformed line gets an error reply with id:null."""
        agent = self._start_agent()
        agent.read_lines(timeout=2, count=2)

        agent.proc.stdin.write("not json at all\n")
        agent.proc.stdin.flush()

        lines = agent.read_until(lambda o: o.get("id") is None and "ok" in o, timeout=3)
        error_found = False
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") is None and obj.get("ok") is False:
                error_found = True
                self.assertIn("error", obj)
                break
        self.assertTrue(error_found, "No error reply for malformed line")
        agent.close()

    def test_unknown_op(self):
        """An unknown op gets an error reply."""
        agent = self._start_agent()
        agent.read_lines(timeout=2, count=2)

        agent.send({"id": 99, "op": "nonexistent"})
        lines = agent.read_until(lambda o: o.get("id") == 99, timeout=3)
        reply = None
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 99:
                reply = obj
                break
        self.assertIsNotNone(reply)
        self.assertFalse(reply["ok"])
        self.assertIn("unknown op", reply["error"])
        agent.close()

    def test_stdin_close_exits(self):
        """Closing stdin makes the agent exit."""
        agent = self._start_agent()
        agent.read_lines(timeout=2, count=2)

        agent.proc.stdin.close()
        code = agent.proc.wait(timeout=5)
        self.assertEqual(code, 0)


# ===================================================================
# Unread sweep tests
# ===================================================================

class TestUnreadSweep(unittest.TestCase):
    """Test the unread sweep mechanism."""

    @classmethod
    def setUpClass(cls):
        kill_test_server()
        tmux("new-session", "-d", "-s", "test", "-x", "80", "-y", "24")
        time.sleep(0.3)

    @classmethod
    def tearDownClass(cls):
        kill_test_server()

    def test_activity_on_content_change(self):
        """Sweep detects content changes and emits activity."""
        # Get pane id
        panes_raw = tmux("list-panes", "-a", "-F", "#{pane_id}")
        pane_id = panes_raw.strip().splitlines()[0]

        sweeper = tdroid_agent.UnreadSweeper()

        # First sweep: establish baseline (no change reported on first sweep)
        old_socket = tdroid_agent.TMUX_SOCKET
        tdroid_agent.TMUX_SOCKET = SOCKET_NAME
        try:
            changed = sweeper.sweep([pane_id])
            self.assertEqual(changed, [])  # First sweep, no previous hash

            # Send some text to change content
            tmux("send-keys", "-t", pane_id, "echo sweep-test", "Enter")
            time.sleep(0.5)

            # Second sweep should detect the change
            changed = sweeper.sweep([pane_id])
            self.assertEqual(len(changed), 1)
            self.assertEqual(changed[0][0], pane_id)
        finally:
            tdroid_agent.TMUX_SOCKET = old_socket


# ===================================================================
# Transcript normalization tests (synthetic fixtures)
# ===================================================================

    def test_alternate_screen(self):
        """Entering and leaving the alternate screen is reported; changes on it are redraws."""
        ensure_test_session()
        pane_id = tmux("list-panes", "-a", "-F", "#{pane_id}").split()[0]
        sweeper = tdroid_agent.UnreadSweeper()
        sweeper.sweep([pane_id])
        tmux("send-keys", "-t", pane_id, "printf '\\033[?1049h'; sleep 2; printf x; sleep 2; printf '\\033[?1049l'", "Enter")
        kinds = []
        for _ in range(12):
            time.sleep(0.5)
            kinds += [k for _, _, k in sweeper.sweep([pane_id])]
        # Typing the command shows as a change first; then enter, redraw, leave.
        self.assertIn("redraw", kinds)
        self.assertEqual(kinds.count("alt"), 2)
        self.assertLess(kinds.index("alt"), kinds.index("redraw"))

    def test_dead_pane_does_not_stop_the_batch(self):
        """tmux stops a `;` list at the first failing command: a pane that closed since the listing
        must not leave every pane after it unswept."""
        ensure_test_session()
        a = tmux("list-panes", "-t", "test", "-F", "#{pane_id}").split()[0]
        b = tmux("split-window", "-t", a, "-P", "-F", "#{pane_id}").strip()
        self.addCleanup(lambda: tmux("kill-pane", "-t", b, check=False))
        sweeper = tdroid_agent.UnreadSweeper()
        sweeper.sweep([a, "%99", b])
        self.assertIsNotNone(sweeper.hash_of(a))
        self.assertIsNotNone(sweeper.hash_of(b))
        self.assertIsNone(sweeper.hash_of("%99"))
        tmux("send-keys", "-t", b, "echo after-the-dead-one", "Enter")
        time.sleep(0.5)
        self.assertEqual([p for p, _, _ in sweeper.sweep([a, "%99", b])], [b])

    def test_activity_seeded_from_window_activity(self):
        """Pane activity starts at tmux's window_activity, not the agent's start time."""
        ensure_test_session()
        time.sleep(2.2)
        before = int(time.time())
        panes = tdroid_agent.list_panes()
        self.assertTrue(panes)
        for p in panes:
            self.assertGreater(p["activity"], 0)
            self.assertLess(p["activity"], before)


class CaptureOut:
    """A stdout stand-in that collects the agent's events."""

    def __init__(self):
        self.lines = []

    def write(self, s):
        self.lines.extend(l for l in s.splitlines() if l)

    def flush(self):
        pass

    def events(self, name):
        return [e for e in map(json.loads, self.lines) if e.get("ev") == name]


class FakeSweeper(tdroid_agent.UnreadSweeper):
    """Returns scripted sweep results instead of reading tmux."""

    def __init__(self):
        super().__init__()
        self.next = []

    def sweep(self, pane_ids):
        out, self.next = self.next, []
        return out


class TestActivityPolicy(unittest.TestCase):
    """Which screen changes move a pane up the inbox."""

    def setUp(self):
        self.out = CaptureOut()
        self.srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=self.out)
        self.srv._sweeper = FakeSweeper()
        self.srv._panes_cache = [{"id": "%1"}]
        self.t0 = int(time.time())

    def sweep_at(self, t, *events):
        self.srv._sweeper.next = list(events)
        with mock.patch("time.time", return_value=t):
            self.srv._do_sweep()

    def test_full_screen_redraws_do_not_count(self):
        self.sweep_at(self.t0, ("%1", self.t0, "alt"))
        self.sweep_at(self.t0 + 3, ("%1", self.t0 + 3, "redraw"))
        self.sweep_at(self.t0 + 6, ("%1", self.t0 + 6, "redraw"))
        self.sweep_at(self.t0 + 9, ("%1", self.t0 + 9, "alt"))
        self.assertEqual([e["activity"] for e in self.out.events("activity")], [self.t0, self.t0 + 9])

    def test_constant_stream_goes_live_then_quiet(self):
        for dt in range(0, 70, 3):
            self.sweep_at(self.t0 + dt, ("%1", self.t0 + dt, "change"))
        evs = self.out.events("activity")
        bumped = [e["activity"] - self.t0 for e in evs if not e["live"]]
        self.assertEqual(bumped, list(range(0, 60, 3)))  # moved up for the first minute only
        self.assertEqual([e["live"] for e in evs[len(bumped):]], [True])
        self.assertIn("%1", self.srv._live)
        # Quiet for longer than QUIET_GAP: no longer live, and the next change counts again.
        self.sweep_at(self.t0 + 69 + tdroid_agent.QUIET_GAP + 1)
        self.assertEqual(self.out.events("activity")[-1]["live"], False)
        later = self.t0 + 69 + tdroid_agent.QUIET_GAP + 5
        self.sweep_at(later, ("%1", later, "change"))
        self.assertEqual(self.out.events("activity")[-1]["activity"], later)

    def test_claude_pane_ignores_screen_changes(self):
        self.srv._claude_tracked = {"%1"}
        self.sweep_at(self.t0, ("%1", self.t0, "change"))
        self.assertEqual(self.out.events("activity"), [])


class TestPollLoopErrors(unittest.TestCase):
    """An exception in one poll step is reported and the loop keeps going."""

    def setUp(self):
        self.out = CaptureOut()
        self.srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=self.out)
        self.logged = []
        patcher = mock.patch.object(tdroid_agent, "log", self.logged.append)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_loop_survives_failing_step(self):
        srv, calls = self.srv, {"refresh": 0, "screen": 0, "states": 0}

        def _refresh_panes():
            calls["refresh"] += 1
            raise ValueError("boom")

        def _poll_screen():
            calls["screen"] += 1
            srv._screen_interval = 0.05
            if calls["screen"] >= 3:
                srv._running = False

        def _check_states():
            calls["states"] += 1

        srv._refresh_panes, srv._poll_screen, srv._check_states = _refresh_panes, _poll_screen, _check_states
        srv._do_sweep = srv._check_claude_activity = lambda: None
        srv._open_pane, srv._screen_interval = "%1", 0.05
        t = threading.Thread(target=srv._poll_loop, daemon=True)
        t.start()
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(calls["refresh"], 1)
        self.assertEqual(calls["states"], 1)   # the failing iteration's later steps still ran
        self.assertEqual(calls["screen"], 3)   # and later iterations happened
        self.assertEqual(self.out.events("error"),
                         [{"ev": "error", "error": "ValueError: boom", "where": "_refresh_panes"}])
        self.assertTrue(any("ValueError: boom" in l for l in self.logged))
        self.assertTrue(any("Traceback" in l for l in self.logged))

    def test_error_events_rate_limited(self):
        def _do_sweep():
            raise RuntimeError("again")

        def _check_states():
            raise RuntimeError("other")

        t0 = time.monotonic()
        with mock.patch("time.monotonic", return_value=t0):
            for _ in range(3):
                self.srv._guarded(_do_sweep)
            self.srv._guarded(_check_states)  # another step: its own limit
        with mock.patch("time.monotonic", return_value=t0 + tdroid_agent.ERROR_EVERY + 1):
            self.srv._guarded(_do_sweep)
        self.assertEqual([e["where"] for e in self.out.events("error")],
                         ["_do_sweep", "_check_states", "_do_sweep"])


class TestFailedPaneListing(unittest.TestCase):
    """A listing tmux failed to give is not an empty list: the app would drop every pin and unread mark."""

    def setUp(self):
        self.out = CaptureOut()
        self.srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=self.out)
        for name in ("log", "tmux_server_start"):
            p = mock.patch.object(tdroid_agent, name, lambda *a: "")
            p.start()
            self.addCleanup(p.stop)

    def tmux_fails(self, msg):
        def run(*args, **kw):
            raise RuntimeError(msg)
        return mock.patch.object(tdroid_agent, "tmux_run", run)

    def test_list_panes(self):
        with self.tmux_fails("tmux command timed out: [...]"):
            self.assertRaises(tdroid_agent.PaneListError, tdroid_agent.list_panes)
        for msg in ("tmux error (1): no server running on /tmp/tmux-1000/x",
                    "tmux error (1): error connecting to /tmp/tmux-1000/x (No such file or directory)"):
            with self.tmux_fails(msg):
                self.assertEqual(tdroid_agent.list_panes(), [], msg)

    def test_refresh_skips_a_failed_cycle(self):
        pane = {"id": "%1", "claude": None}
        self.srv._panes_cache = [dict(pane)]
        with mock.patch.object(tdroid_agent, "list_panes", side_effect=tdroid_agent.PaneListError("timed out")):
            self.srv._refresh_panes()
            self.srv._refresh_panes()
        self.assertEqual(self.out.events("panes"), [])
        self.assertEqual(self.srv._panes_cache, [pane])
        self.assertEqual([e["where"] for e in self.out.events("error")], ["_refresh_panes"])  # once per run
        with mock.patch.object(tdroid_agent, "list_panes", return_value=[]):
            self.srv._refresh_panes()  # a real empty list still goes out
        self.assertEqual(self.out.events("panes"), [{"ev": "panes", "panes": []}])

    def test_list_op_replies_error(self):
        with mock.patch.object(tdroid_agent, "list_panes", side_effect=tdroid_agent.PaneListError("timed out")):
            self.srv._handle_request(json.dumps({"id": 3, "op": "list"}))
        self.assertEqual([json.loads(l) for l in self.out.lines], [{"id": 3, "ok": False, "error": "timed out"}])

    def test_first_listing_failed(self):
        """No `panes` at start when tmux didn't answer; the first refresh that works sends them,
        even an empty list."""
        srv = self.srv
        srv._stdin = io.StringIO()  # run() returns at once: stdin is empty
        with mock.patch.object(tdroid_agent, "list_panes", side_effect=tdroid_agent.PaneListError("timed out")), \
                mock.patch.object(threading, "Thread"), mock.patch.object(srv, "_save_activity"), \
                mock.patch.object(srv, "_init_activity"):
            srv.run()
        self.assertEqual(self.out.events("panes"), [])
        self.assertEqual([e["where"] for e in self.out.events("error")], ["list_panes"])
        with mock.patch.object(tdroid_agent, "list_panes", return_value=[]):
            srv._refresh_panes()
        self.assertEqual(self.out.events("panes"), [{"ev": "panes", "panes": []}])


class TestClaudeActivity(unittest.TestCase):
    """Claude panes are dated by their transcript, not their screen."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "s1.jsonl")
        with open(self.path, "w") as f:
            f.write(json.dumps({"type": "user", "uuid": "u1", "timestamp": "2026-10-30T19:00:00Z",
                                "message": {"role": "user", "content": "hello"}}) + "\n")
        self.out = CaptureOut()
        self.srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=self.out)
        self.srv._panes_cache = [{"id": "%1", "claude": {"sessionId": "s1"}}]
        self.srv._transcript_paths = {"s1": self.path}

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def append(self, obj):
        with open(self.path, "a") as f:
            f.write(json.dumps(obj) + "\n")

    def test_seed_new_message_and_invisible_lines(self):
        seed = tdroid_agent._iso_to_epoch("2026-10-30T19:00:00Z")
        self.srv._check_claude_activity(emit=False)
        self.assertEqual(self.srv._pane_activity["%1"], seed)
        self.append({"type": "progress", "uuid": "p1"})  # not shown in the chat view
        self.srv._check_claude_activity()
        self.assertEqual(self.out.events("activity"), [])
        before = int(time.time())
        self.append({"type": "assistant", "uuid": "a1", "timestamp": "2026-10-30T19:00:05Z",
                     "message": {"role": "assistant", "content": [{"type": "text", "text": "hi"}]}})
        self.srv._check_claude_activity()
        evs = self.out.events("activity")
        self.assertEqual(len(evs), 1)
        self.assertGreaterEqual(evs[0]["activity"], before)

    def test_file_rewritten_shorter_starts_over(self):
        line = lambda uid, t: {"type": "user", "uuid": uid, "timestamp": t, "message": {"content": "hi"}}
        for i in range(20):
            self.append(line(f"x{i}", "2026-10-30T19:01:00Z"))
        self.srv._check_claude_activity(emit=False)
        with open(self.path, "w") as f:  # compacted: the same newest message, nothing new to see
            f.write(json.dumps(line("x19", "2026-10-30T19:01:00Z")) + "\n")
        self.srv._check_claude_activity()
        self.assertEqual(self.out.events("activity"), [])
        self.append(line("n1", "2026-10-30T19:05:00Z"))
        self.srv._check_claude_activity()
        self.assertEqual(len(self.out.events("activity")), 1)

    def test_empty_file_waits_for_its_first_line(self):
        """A pi file seen before its header was read as Claude's for good: its messages never counted."""
        open(self.path, "w").close()
        self.srv._check_claude_activity(emit=False)
        self.append({"type": "session", "id": "s1", "version": 3, "cwd": "/p"})
        self.append({"type": "message", "id": "e1", "parentId": None, "timestamp": "2026-10-30T19:05:00Z",
                     "message": {"role": "user", "content": "hello"}})
        self.srv._check_claude_activity()
        self.assertEqual(len(self.out.events("activity")), 1)

    def test_chat_attached_to_an_empty_file(self):
        """The open pane's file, still empty or mid-header when attached: the chat stayed blank."""
        for start in ("", '{"type": "sess'):
            with self.subTest(start=start), mock.patch.object(tdroid_agent, "find_transcript", lambda sid: self.path):
                tdroid_agent._normalizer_kind.pop(self.path, None)
                with open(self.path, "w") as f:
                    f.write(start)
                self.srv._panes_cache = [{"id": "%1", "claude": {"sessionId": "s1", "transcript": True, "harness": "pi"}}]
                self.srv._open_pane, self.srv._transcript_path = "%1", None
                self.srv._attach_transcript()
                self.srv._poll_transcript()
                with open(self.path, "w") as f:
                    f.write(json.dumps({"type": "session", "id": "s1", "version": 3, "cwd": "/p"}) + "\n")
                    f.write(json.dumps({"type": "message", "id": "e1", "parentId": None, "timestamp": "2026-10-30T19:05:00Z",
                                        "message": {"role": "user", "content": "hello"}}) + "\n")
                self.srv._poll_transcript()
                self.assertEqual([m["text"] for m in self.out.events("messages")[-1]["messages"]], ["hello"])

    def test_transcripts_of_gone_panes_are_dropped(self):
        self.srv._check_claude_activity(emit=False)
        self.assertIn(self.path, self.srv._transcripts._files)
        self.srv._panes_cache = [{"id": "%2", "claude": None}]  # the Claude pane closed
        self.srv._check_claude_activity()
        self.assertEqual(self.srv._transcripts._files, {})


class TestSavedActivity(unittest.TestCase):
    """A restarted agent keeps the times of panes whose screen hasn't changed."""

    @classmethod
    def setUpClass(cls):
        kill_test_server()
        # A plain bash with a short prompt, waited for: the user's own login shell can take longer to
        # start than any fixed sleep, and its prompt, drawn after the baseline, counted as a change. (A
        # prompt that wraps at 80 columns is redrawn on resize, over the row above it: also a change.)
        tmux("new-session", "-d", "-s", "test", "-x", "80", "-y", "24", "env PS1='ready> ' bash --norc --noprofile")
        wait_for_text("test:0", "ready>")

    @classmethod
    def tearDownClass(cls):
        kill_test_server()

    def new_server(self):
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=CaptureOut())
        srv._panes_cache = tdroid_agent.list_panes()
        srv._init_activity()
        return srv, srv._panes_cache[0]["id"]

    def test_restart_keeps_time_until_screen_changes(self):
        srv, pid = self.new_server()
        srv._pane_activity[pid] = 12345
        srv._save_activity(force=True)
        srv2, _ = self.new_server()
        self.assertEqual(srv2._pane_activity[pid], 12345)
        tmux("send-keys", "-t", pid, "echo changed", "Enter")
        wait_for_text(pid, "\nchanged\n")
        srv3, _ = self.new_server()
        self.assertNotIn(pid, srv3._pane_activity)  # falls back to tmux's window_activity

    def test_resize_is_not_activity(self):
        """A reflow from a resize (another client, a zoom) doesn't change the pane's signature."""
        pid = tmux("display-message", "-p", "-t", "test:0", "#{pane_id}").strip()
        tmux("send-keys", "-t", pid, "printf 'x%.0s' $(seq 150); echo", "Enter")
        wait_for_text(pid, "x\nready>")
        sw = tdroid_agent.UnreadSweeper()
        sw.sweep([pid])
        tmux("resize-window", "-t", "test:0", "-x", "120", "-y", "40")
        time.sleep(0.5)
        try:
            self.assertEqual(sw.sweep([pid]), [])
        finally:
            tmux("resize-window", "-t", "test:0", "-x", "80", "-y", "24")
        tmux("send-keys", "-t", pid, "echo new", "Enter")
        wait_for_text(pid, "\nnew\n")
        self.assertEqual([k for _, _, k in sw.sweep([pid])], ["change"])

    def test_shared_window_keeps_saved_time(self):
        """A changed pane in a window with other panes keeps its saved time: window_activity is per
        window and a sibling's output would date it now."""
        srv, pid = self.new_server()
        srv._pane_activity[pid] = 12345
        srv._save_activity(force=True)
        tmux("split-window", "-t", pid)
        try:
            tmux("send-keys", "-t", pid, "echo changed again", "Enter")
            wait_for_text(pid, "\nchanged again\n")
            srv2 = tdroid_agent.Server(stdin=io.StringIO(), stdout=CaptureOut())
            srv2._panes_cache = tdroid_agent.list_panes()
            srv2._init_activity()
            self.assertEqual(srv2._pane_activity[pid], 12345)
        finally:
            for other in tmux("list-panes", "-t", pid, "-F", "#{pane_id}").split():
                if other != pid:
                    tmux("kill-pane", "-t", other)


FAKE_PI = os.path.join(AGENT_DIR, "dev", "fake_pi.py")


def pi_line(**kw):
    return json.dumps({"id": kw.pop("id", "e1"), "parentId": None, "timestamp": "2026-10-31T12:00:00.000Z", **kw})


class TestPi(unittest.TestCase):
    """pi session files (synthetic) and pi pane discovery."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write_session(self, lines, name="2026-10-31T12-00-00-000Z_abc.jsonl", sub="s"):
        d = os.path.join(self.dir, sub)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, name)
        with open(path, "w") as f:
            f.write(json.dumps({"type": "session", "version": 3, "id": "abc", "cwd": "/x"}) + "\n")
            prev = None
            for l in lines:  # chain each entry to the previous one, as pi does
                o = json.loads(l)
                if o.get("parentId") is None:
                    o["parentId"] = prev
                prev = o["id"]
                f.write(json.dumps(o) + "\n")
        return path

    def test_rewound_branch_hidden(self):
        """pi /tree: a new message continuing from an older entry hides the abandoned branch."""
        path = self.write_session([
            pi_line(id="u1", type="message", message={"role": "user", "content": "first"}),
            pi_line(id="a1", type="message", message={"role": "assistant", "content": [{"type": "text", "text": "one"}]}),
            pi_line(id="u2", type="message", message={"role": "user", "content": "abandoned"}),
            pi_line(id="a2", type="message", message={"role": "assistant", "content": [{"type": "text", "text": "two"}]}),
            pi_line(id="u3", parentId="a1", type="message", message={"role": "user", "content": "instead"}),
        ])
        msgs, _ = tdroid_agent.normalizer_for(path).read_tail(50)
        self.assertEqual([m["text"] for m in msgs], ["first", "one", "instead"])

    def test_translation(self):
        path = self.write_session([
            pi_line(id="s1", type="message", message={"role": "system", "content": "", "sections": {"a": "b"}}),
            pi_line(id="n1", type="session_info", name="my pi"),
            pi_line(id="u1", type="message", message={"role": "user", "content": "hello"}),
            pi_line(id="a1", type="message", message={"role": "assistant", "stopReason": "toolUse", "content": [
                {"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "Listing."},
                {"type": "toolCall", "id": "c1", "name": "bash", "arguments": {"command": "ls"}}]}),
            pi_line(id="r1", type="message", message={"role": "toolResult", "toolCallId": "c1", "toolName": "bash",
                                                       "content": [{"type": "text", "text": "a b"}], "isError": False}),
            pi_line(id="m1", type="model_change", provider="x", modelId="y"),
            pi_line(id="b1", type="message", message={"role": "bashExecution", "command": "pwd", "output": "/x",
                                                       "exitCode": 1, "cancelled": False, "truncated": False}),
            pi_line(id="a2", type="message", message={"role": "assistant", "content": [], "stopReason": "error",
                                                       "errorMessage": "rate limited"}),
        ])
        norm = tdroid_agent.normalizer_for(path)
        self.assertIsInstance(norm, tdroid_agent.PiNormalizer)
        msgs, _ = norm.read_tail(50)
        got = [(m["role"], m["kind"], m["text"] or (m["tool"] or {}).get("name")) for m in msgs]
        self.assertEqual(got, [
            ("user", "text", "hello"),
            ("assistant", "thinking", "hmm"),
            ("assistant", "text", "Listing."),
            ("tool", "tool", "Bash"),
            ("tool", "tool", "Bash"),
            ("assistant", "text", "⚠ rate limited"),
        ])
        self.assertEqual(msgs[3]["tool"]["output"], "a b")
        self.assertEqual(msgs[3]["tool"]["summary"], "ls")
        self.assertTrue(msgs[4]["tool"]["error"])
        self.assertIn("(exit 1)", msgs[4]["tool"]["output"])
        self.assertEqual(tdroid_agent.get_session_name("abc", path), "my pi")
        n, snippets = tdroid_agent.search_transcript(path, "hello")
        self.assertEqual((n, snippets[0]["role"]), (1, "user"))

    def test_session_file_appearing_after_open(self):
        """A pi that writes its session file only at the first message: the open pane picks it up."""
        kill_test_server()
        cwd = os.path.join(self.dir, "proj")
        os.makedirs(cwd)
        tmux("new-session", "-d", "-s", "pi", "-x", "100", "-y", "30", "-c", cwd,
             f"FAKE_PI_LAZY=1 PI_CODING_AGENT_DIR={self.dir} exec python3 -I {FAKE_PI}")
        self.addCleanup(kill_test_server)
        time.sleep(1)
        agent = AgentProcess()
        self.addCleanup(agent.kill)
        panes = json.loads(agent.read_until(lambda o: o.get("ev") == "panes", timeout=5)[-1])["panes"]
        pane = panes[0]
        self.assertEqual((pane["claude"]["harness"], pane["claude"]["transcript"]), ("pi", False))
        agent.send({"id": 2, "op": "open", "pane": pane["id"]})
        agent.read_until(lambda o: o.get("ev") == "screen", timeout=5)
        agent.send({"id": 3, "op": "send", "pane": pane["id"], "text": "first message", "enter": True})
        lines = agent.read_until(lambda o: o.get("ev") == "messages" and o.get("initial"), timeout=12)
        ev = json.loads(lines[-1])
        self.assertEqual(ev["pane"], pane["id"])
        self.assertEqual(ev["messages"][0]["text"], "first message")

    def test_claude_file_is_not_pi(self):
        path = os.path.join(self.dir, "c.jsonl")
        with open(path, "w") as f:
            f.write(json.dumps({"type": "user", "uuid": "u", "message": {"role": "user", "content": "x"}}) + "\n")
        self.assertIs(type(tdroid_agent.normalizer_for(path)), tdroid_agent.TranscriptNormalizer)

    def spawn(self, cwd):
        env = dict(os.environ, PI_CODING_AGENT_DIR=self.dir)
        p = subprocess.Popen(["sleep", "30"], cwd=cwd, env=env)
        self.addCleanup(p.kill)
        time.sleep(0.2)
        return p.pid

    def test_session_dir_rules(self):
        cwd = os.path.join(self.dir, "proj")
        os.makedirs(cwd)
        pid = self.spawn(cwd)
        enc = "--" + cwd.lstrip("/").replace("/", "-") + "--"
        self.assertEqual(tdroid_agent.pi_session_dir(pid), os.path.join(self.dir, "sessions", enc))
        sub = os.path.join("sessions", enc)
        old = self.write_session([], name="2026-01-01T00-00-00-000Z_old.jsonl", sub=sub)
        os.utime(old, (time.time() - 3600, time.time() - 3600))  # written before this process started
        info = tdroid_agent.find_pi_session(pid, [])
        self.assertFalse(info["transcript"])  # an older session is not this process's
        self.write_session([], name="2026-10-31T12-00-00-000Z_new.jsonl", sub=sub)
        info = tdroid_agent.find_pi_session(pid, [])
        self.assertEqual((info["sessionId"], info["harness"]), ("new", "pi"))
        # The Clatter registry's sessionFile wins.
        info = tdroid_agent.find_pi_session(pid, [{"pid": pid, "harness": "pi", "sessionFile": old}])
        self.assertEqual(info["sessionId"], "old")

    def test_two_pi_in_one_folder(self):
        """Each keeps its own file, whichever wrote last."""
        cwd = os.path.join(self.dir, "proj")
        os.makedirs(cwd)
        first, second = self.spawn(cwd), self.spawn(cwd)
        start = {first: time.time() - 1000, second: time.time() - 500}
        d = tdroid_agent.pi_session_dir(first)
        os.makedirs(d)

        def session(name, began, written=None):
            path = os.path.join(d, name + ".jsonl")
            stamp = datetime.datetime.fromtimestamp(began, datetime.timezone.utc).isoformat()
            with open(path, "w") as f:
                f.write(json.dumps({"type": "session", "id": name, "timestamp": stamp}) + "\n")
            os.utime(path, (time.time(), written or time.time()))
            return path

        def shared(registry=()):
            got = tdroid_agent.share_pi_files([first, second], registry)
            return [os.path.basename(got[p])[:-6] if got.get(p) else None for p in (first, second)]
        with mock.patch.object(tdroid_agent, "_proc_start_time", start.get):
            self.assertEqual(shared(), [None, None])
            a = session("a", start[first] + 10)
            self.assertEqual(shared(), ["a", None])  # the second has no file yet
            b = session("b", start[second] + 10)
            for last in (a, b, a):
                os.utime(last, (time.time() + 5, time.time() + 5 + (last == a)))
                self.assertEqual(shared(), ["a", "b"])
            os.remove(a)
            a = session("a", start[second] + 5)  # both files began after both pi: a guess, but a steady one
            for last in (a, b, a):
                os.utime(last, (time.time() + 5, time.time() + 9))
                os.utime(b if last == a else a, (time.time(), time.time()))
                self.assertEqual(shared(), ["a", "b"])
            os.utime(a, (1, 1))  # not written since either started
            self.assertEqual(shared(), [None, "b"])
            self.assertEqual(shared([{"pid": first, "sessionFile": b}]), [None, None])  # registered: not this function's
            os.utime(a)
            self.assertEqual(shared([{"pid": first, "sessionFile": b}]), [None, "a"])

    def test_pane_discovery(self):
        kill_test_server()
        cwd = os.path.join(self.dir, "proj")
        os.makedirs(cwd)
        tmux("new-session", "-d", "-s", "pi", "-x", "100", "-y", "30", "-c", cwd,
             f"PI_CODING_AGENT_DIR={self.dir} exec python3 -I {FAKE_PI}")
        self.addCleanup(kill_test_server)
        for _ in range(30):
            time.sleep(0.2)
            panes = [p for p in tdroid_agent.list_panes() if (p.get("claude") or {}).get("transcript")]
            if panes:
                break
        self.assertEqual(len(panes), 1)
        info = panes[0]["claude"]
        self.assertEqual((info["harness"], info["name"]), ("pi", "e2e pi"))
        msgs, _ = tdroid_agent.normalizer_for(tdroid_agent.find_transcript(info["sessionId"])).read_tail(50)
        self.assertEqual(msgs[0]["text"], "What's in the agent directory?")
        self.assertEqual(msgs[-1]["role"], "assistant")

    @unittest.skipUnless(shutil.which("bwrap"), "needs bubblewrap")
    def test_sandboxed_pane_discovery(self):
        """pi in a sandbox (own mount namespace, like sbx): its HOME path is bound to another directory,
        so the session is read through /proc/<pid>/root, not from the same path on the host, which here
        holds a decoy session for the same cwd."""
        kill_test_server()
        home, real, cwd = (os.path.join(self.dir, n) for n in ("home", "real-home", "proj"))
        for d in (home, real, cwd):
            os.makedirs(d)
        tmux("new-session", "-d", "-s", "pi", "-x", "100", "-y", "30", "-c", cwd,
             f"exec env -u PI_CODING_AGENT_DIR HOME={home} bwrap --unshare-user --unshare-pid --dev-bind / / "
             f"--proc /proc --bind {real} {home} --chdir {cwd} python3 -I {FAKE_PI}")
        self.addCleanup(kill_test_server)
        time.sleep(0.5)
        enc = "--" + cwd.lstrip("/").replace("/", "-") + "--"
        decoy_dir = os.path.join(home, ".pi", "agent", "sessions", enc)
        os.makedirs(decoy_dir)  # written after pi started, so the start-time filter can't exclude it
        with open(os.path.join(decoy_dir, "2026-11-10T15-00-00-000Z_decoy.jsonl"), "w") as f:
            f.write(json.dumps({"type": "session", "version": 3, "id": "decoy", "cwd": cwd}) + "\n")
            f.write(pi_line(type="message", message={"role": "user", "content": "decoy"}) + "\n")
        for _ in range(30):
            time.sleep(0.2)
            panes = [p for p in tdroid_agent.list_panes() if (p.get("claude") or {}).get("transcript")]
            if panes:
                break
        self.assertEqual(len(panes), 1)
        info = panes[0]["claude"]
        self.assertEqual((info["harness"], info["name"]), ("pi", "e2e pi"))
        msgs, _ = tdroid_agent.normalizer_for(tdroid_agent.find_transcript(info["sessionId"])).read_tail(50)
        self.assertEqual(msgs[0]["text"], "What's in the agent directory?")


PI_FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "pi")


def pi_screen(name):
    with open(os.path.join(PI_FIXTURES, name + ".txt")) as f:
        return f.read()


class TestPiScreen(unittest.TestCase):
    """pi's menus and busy line, from screens of a real pi 1.0.4 (driven by a fake model server)."""

    def test_thinking_menu(self):
        p = tdroid_agent.parse_prompt(pi_screen("thinking"), "pi")
        self.assertEqual(p["question"], "Thinking Level")
        self.assertEqual(p["detail"], "Shift+Tab cycles thinking levels in-session")
        self.assertEqual([o["label"].split(" — ")[0] for o in p["options"]], ["off", "minimal", "low", "medium", "high"])
        sel = [o for o in p["options"] if o["selected"]]
        self.assertEqual(sel[0]["label"], "medium — Moderate reasoning (~8k tokens) · default")
        self.assertEqual(p["options"][0]["keys"], ["Up", "Up", "Up", "Enter"])
        self.assertEqual(p["options"][3]["keys"], ["Enter"])
        self.assertEqual(p["options"][4]["keys"], ["Down", "Enter"])
        self.assertEqual(tdroid_agent.classify_screen_state(pi_screen("thinking"), "pi"), "waiting")

    def test_scrolling_settings_list(self):
        p = tdroid_agent.parse_prompt(pi_screen("settings"), "pi")
        self.assertEqual(len(p["options"]), 10)  # the visible page, not "(1/32)"
        self.assertEqual(p["options"][0]["label"], "Auto-compact — true")
        self.assertTrue(p["options"][0]["selected"])

    def test_single_item_lists(self):
        for name in ("model", "scoped-models"):
            p = tdroid_agent.parse_prompt(pi_screen(name), "pi")
            self.assertEqual([o["label"] for o in p["options"]], ["fake-1 [fake] · default" if name == "model" else "fake-1 [fake]"])

    def test_status_and_state(self):
        self.assertEqual(tdroid_agent.parse_status(pi_screen("working")), "Working")
        self.assertEqual(tdroid_agent.classify_screen_state(pi_screen("working"), "pi"), "working")
        self.assertIsNone(tdroid_agent.parse_status(pi_screen("idle")))
        self.assertIsNone(tdroid_agent.parse_prompt(pi_screen("idle"), "pi"))
        self.assertEqual(tdroid_agent.classify_screen_state(pi_screen("idle"), "pi"), "idle")
        compacting = pi_screen("working").replace("⠹ Working", "⠋ Compacting context... (Esc to cancel)")
        self.assertEqual(tdroid_agent.parse_status(compacting), "Compacting context... (Esc to cancel)")

    def test_live_block(self):
        """While pi works: the rows after your last message, up to the busy line."""
        live = tdroid_agent.pi_live_block(pi_screen("working"), "slow please answer")
        rows = live.splitlines()
        self.assertTrue(rows[0].strip().startswith("thinking step 0."))
        self.assertEqual(rows[-1].strip(), "14.")
        self.assertEqual(len(rows), 4)
        # Your message scrolled away: everything above the busy line.
        self.assertIn("thinking step 0.", tdroid_agent.pi_live_block(pi_screen("working"), "something else"))
        self.assertIsNone(tdroid_agent.pi_live_block(pi_screen("idle"), "slow please answer"))

    def test_claude_status(self):
        screen = "✶ Pondering… (12s · ↓ 93 tokens · thinking with high effort)\n" + "─" * 40 + "\n❯\u00a0\n" + "─" * 40
        self.assertEqual(tdroid_agent.parse_status(screen), "Pondering… (12s · ↓ 93 tokens · thinking with high effort)")
        self.assertIsNone(tdroid_agent.parse_status("─" * 40 + "\n❯\u00a0\n" + "─" * 40))

    def test_status_is_the_busy_row_not_a_hint(self):
        """Claude 2.1.332's footer ends in "· esc to interrupt" and agy shows "Tip: Press esc to
        interrupt generation." under its busy row: neither is Codex's busy row."""
        rule = "─" * 40
        claude = (f"✢ Kneading… (16s · ↓ 2.1k tokens)\n\n{rule}\n❯ \n{rule}\n"
                  "  ⏵⏵ auto mode on (shift+tab to cycle) · esc to interrupt\n")
        for harness in (None, "claude"):
            self.assertEqual(tdroid_agent.parse_status(claude, harness), "Kneading… (16s · ↓ 2.1k tokens)")
        agy = "● Explored 1 file (notes.txt)\n⣻  Reading file...\n└ Tip: Press esc to interrupt generation.\n" + rule + "\n>\n"
        self.assertEqual(tdroid_agent.parse_status(agy, "agy"), "Reading file...")
        self.assertIsNone(tdroid_agent.parse_status("• Working (3s • esc to interrupt)", "claude"))

    def test_arrow_in_output_is_not_a_menu(self):
        self.assertIsNone(tdroid_agent.parse_prompt("→ step one\n  step two\n\nall done\n", "pi"))


CODEX_WORKING = """› Run the shell command 'sleep 6 && echo done' and tell me its output.

• I’ll run the command and report its output.

• Working (3s • esc to interrupt) · 1 background terminal running · /ps to view · /stop to close

› Ask Codex to do anything

  GPT-5.6-Luna medium · /home/user/project
  ← for agents · ? for shortcuts
"""

CODEX_MODEL_MENU = """  Worked for 2s • 12:49 AM

  Select Model and Effort

  1. GPT-6.1-Sol             Latest workhorse model for coding and everyday work.
  2. GPT-6-Astra             Frontier intelligence for the most demanding work.
  3. GPT-6-Luna              Fast and affordable model for easier tasks.
› 4. GPT-5.6-Luna (current)  Older fast and efficient model.

  enter select · esc back
"""


def codex_rollout(path, cwd, items):
    """A synthetic Codex rollout file in codex-cli 0.166's shape (session_meta, then records)."""
    with open(path, "w") as f:
        f.write(json.dumps({"timestamp": "2026-11-01T07:48:16.000Z", "type": "session_meta",
                            "payload": {"id": "cdx-1", "cwd": cwd, "cli_version": "0.166.0"}}) + "\n")
        f.write(json.dumps({"type": "response_item", "payload": {"type": "message", "role": "developer",
                            "content": [{"type": "input_text", "text": "system prompt"}]}}) + "\n")
        for it in items:
            f.write(json.dumps({"timestamp": "2026-11-01T07:48:18.000Z", "type": "event_msg",
                                "payload": {"type": "item_completed", "item": it}}) + "\n")


class TestCodex(unittest.TestCase):
    """Codex rollout files (synthetic), Codex discovery, and Codex screens (from a real codex-cli 0.166)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_rollout_translation(self):
        path = os.path.join(self.dir, "rollout-x.jsonl")
        codex_rollout(path, "/p", [
            {"type": "UserMessage", "id": "u1", "content": [{"type": "text", "text": "list files"}]},
            {"type": "Reasoning", "id": "r0", "summary_text": [], "raw_content": []},
            {"type": "Reasoning", "id": "r1", "summary_text": ["Listing the directory"]},
            {"type": "CommandExecution", "id": "e1", "command": ["/bin/bash", "-lc", "ls"], "aggregated_output": "a.txt\n",
             "exit_code": 0, "status": "completed"},
            {"type": "CommandExecution", "id": "e2", "command": ["false"], "aggregated_output": "", "exit_code": 1, "status": "failed"},
            {"type": "AgentMessage", "id": "m1", "content": [{"type": "Text", "text": "The directory has `a.txt`."}], "phase": "final_answer"},
        ])
        norm = tdroid_agent.normalizer_for(path)
        self.assertIsInstance(norm, tdroid_agent.CodexNormalizer)
        msgs, _ = norm.read_tail(50)
        got = [(m["role"], m["kind"], m["text"] or (m["tool"] or {}).get("summary")) for m in msgs]
        self.assertEqual(got, [
            ("user", "text", "list files"),
            ("assistant", "thinking", "Listing the directory"),
            ("tool", "tool", "ls"),
            ("tool", "tool", "false"),
            ("assistant", "text", "The directory has `a.txt`."),
        ])
        self.assertEqual(msgs[2]["tool"]["output"], "a.txt\n")
        self.assertTrue(msgs[3]["tool"]["error"])
        n, _ = tdroid_agent.search_transcript(path, "directory a.txt")
        self.assertEqual(n, 1)

    def spawn(self, cwd, env):
        p = subprocess.Popen(["sleep", "30"], cwd=cwd, env=dict(os.environ, **env))
        self.addCleanup(p.kill)
        time.sleep(0.2)
        return p.pid

    def test_codex_discovery(self):
        cwd = os.path.join(self.dir, "proj")
        os.makedirs(cwd)
        home = os.path.join(self.dir, "codex")
        day = os.path.join(home, "sessions", time.strftime("%Y/%m/%d"))
        os.makedirs(day)
        pid = self.spawn(cwd, {"CODEX_HOME": home})
        self.assertFalse(tdroid_agent.find_codex_session(pid)["transcript"])  # no session yet
        codex_rollout(os.path.join(day, "rollout-other.jsonl"), "/elsewhere", [])  # another directory's
        self.assertFalse(tdroid_agent.find_codex_session(pid)["transcript"])
        codex_rollout(os.path.join(day, "rollout-mine.jsonl"), cwd, [])
        info = tdroid_agent.find_codex_session(pid)
        self.assertEqual((info["harness"], info["sessionId"], info["transcript"]), ("codex", "cdx-1", True))
        self.assertTrue(tdroid_agent.find_transcript("cdx-1").endswith("rollout-mine.jsonl"))

    def test_codex_session_in_an_older_date_folder(self):
        """A Codex session begun 10 days ago (resumed, or open since) is filed under that date."""
        cwd = os.path.join(self.dir, "proj")
        os.makedirs(cwd)
        home = os.path.join(self.dir, "codex")
        old_day = os.path.join(home, "sessions", time.strftime("%Y/%m/%d", time.localtime(time.time() - 10 * 86400)))
        today = os.path.join(home, "sessions", time.strftime("%Y/%m/%d"))
        os.makedirs(old_day)
        os.makedirs(today)
        pid = self.spawn(cwd, {"CODEX_HOME": home})
        codex_rollout(os.path.join(old_day, "rollout-old.jsonl"), cwd, [])  # written to since the start
        self.assertTrue(tdroid_agent.find_codex_session(pid)["transcript"])
        self.assertTrue(tdroid_agent.find_transcript("cdx-1").endswith("rollout-old.jsonl"))
        time.sleep(0.05)
        codex_rollout(os.path.join(today, "rollout-new.jsonl"), cwd, [])  # the recent window wins
        tdroid_agent.find_codex_session(pid)
        self.assertTrue(tdroid_agent.find_transcript("cdx-1").endswith("rollout-new.jsonl"))

    def test_sandboxed_claude_transcript(self):
        """A claude with its own HOME (as in an sbx sandbox) is found through that HOME."""
        cwd = os.path.join(self.dir, "inst")
        os.makedirs(cwd)
        home = os.path.join(self.dir, "home")
        proj = os.path.join(home, ".claude", "projects", re.sub(r"[^A-Za-z0-9]", "-", cwd))
        os.makedirs(proj)
        old = os.path.join(proj, "old.jsonl")
        open(old, "w").close()
        os.utime(old, (time.time() - 3600, time.time() - 3600))
        pid = self.spawn(cwd, {"HOME": home})
        self.assertIsNone(tdroid_agent.find_claude_transcript_for_process(pid))
        open(os.path.join(proj, "new.jsonl"), "w").close()
        self.assertTrue(tdroid_agent.find_claude_transcript_for_process(pid).endswith("new.jsonl"))

    def test_codex_screens(self):
        self.assertEqual(tdroid_agent.parse_status(CODEX_WORKING), "Working (3s • esc to interrupt)")
        self.assertEqual(tdroid_agent.classify_screen_state(CODEX_WORKING, "codex"), "working")
        p = tdroid_agent.parse_prompt(CODEX_MODEL_MENU, "codex")
        self.assertEqual(p["question"], "Select Model and Effort")
        self.assertEqual([o["key"] for o in p["options"]], ["1", "2", "3", "4", "Esc"])  # Esc: its "esc back"
        self.assertTrue(p["options"][3]["selected"])
        self.assertEqual(p["options"][0]["keys"], ["Up", "Up", "Up", "Enter"])
        self.assertEqual(p["options"][3]["label"], "GPT-5.6-Luna (current) — Older fast and efficient model.")
        self.assertEqual(tdroid_agent.classify_screen_state(CODEX_MODEL_MENU, "codex"), "waiting")


CODEX_FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "codex")


def codex_fixture(name):
    with open(os.path.join(CODEX_FIXTURES, name)) as f:
        return f.read()


def codex_line(kind, payload=None, **top):
    """One rollout record in codex-cli 0.172's shape: an event_msg item, or a top-level record."""
    if kind == "item":
        return json.dumps({"timestamp": "2026-11-27T05:51:27.000Z", "type": "event_msg",
                           "payload": {"type": "item_completed", "item": payload}}, separators=(",", ":")) + "\n"
    if kind == "event":
        return json.dumps({"type": "event_msg", "payload": payload}, separators=(",", ":")) + "\n"
    return json.dumps({"type": kind, "payload": payload, **top}, separators=(",", ":")) + "\n"


def codex_user(iid, text):
    return codex_line("item", {"type": "UserMessage", "id": iid, "content": [{"type": "text", "text": text}]})


def codex_reply(iid, text):
    return codex_line("item", {"type": "AgentMessage", "id": iid, "content": [{"type": "Text", "text": text}]})


class TestCodexSessions(unittest.TestCase):
    """Codex 0.172: the session by open file, rewind/fork segment chains, model and effort, images,
    turn state; screens captured from a real codex-cli 0.172.0 (paths replaced)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.day = os.path.join(self.dir, "codex", "sessions", "2026", "11", "26")
        os.makedirs(self.day)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, name, sid, lines, base=None, **meta_extra):
        meta = {"id": sid, "cwd": "/p", "cli_version": "0.172.0", "history_mode": "paginated", **meta_extra}
        if base:
            meta["history_base"] = {"thread_id": base[0], "end_ordinal_exclusive": 1, "end_byte_offset": base[1]}
        path = os.path.join(self.day, name)
        with open(path, "w") as f:
            f.write(codex_line("session_meta", meta))
            f.writelines(lines)
        return path

    def test_session_from_the_open_file(self):
        """The rollout a Codex process holds open is its session, whatever the folders hold."""
        path = self.write("rollout-2026-11-26T22-51-08-thread-0001.jsonl", "thread-0001", [codex_user("u1", "hi")],
                          thread_source="user")
        time.sleep(0.02)
        sub = self.write("rollout-2026-11-26T22-52-00-subagent-0002.jsonl", "subagent-0002", [], thread_source="subagent")
        env = {"CODEX_HOME": os.path.join(self.dir, "codex")}
        with open(path), open(sub), mock.patch.object(tdroid_agent, "proc_env", return_value=env):  # this process stands in for Codex
            self.assertEqual(tdroid_agent.codex_open_rollout(os.getpid()), (path, None))  # not the newer sub-agent's
            info = tdroid_agent.find_codex_session(os.getpid())
        self.assertEqual((info["sessionId"], info["transcript"]), ("thread-0001", True))
        self.assertEqual(tdroid_agent.codex_open_rollout(os.getpid()), (None, None))

    def test_clear_follows_the_newest_lock(self):
        """Codex 0.172 holds thread-writer-locks/<thread>.lock from a thread's start. /clear takes a new
        lock and keeps the old thread's lock and rollout open: the pane shows the fresh state (no file,
        not the old thread, open or found by folder scan) until the new thread's first message."""
        home = os.path.join(self.dir, "codex")
        locks = os.path.join(home, "thread-writer-locks")
        today = os.path.join(home, "sessions", time.strftime("%Y/%m/%d"))
        os.makedirs(locks)
        os.makedirs(today, exist_ok=True)
        self.day = today
        old = self.write("rollout-2026-11-30T13-36-25-thread-old.jsonl", "thread-old", [codex_user("u1", "hi")],
                         cwd=os.readlink("/proc/self/cwd"))  # the cwd scan alone would pick it
        old_lock = os.path.join(locks, "thread-old.lock")
        new_lock = os.path.join(locks, "thread-new.lock")
        open(old_lock, "w").close()
        open(new_lock, "w").close()
        os.utime(old_lock, (time.time() - 60, time.time() - 60))
        env = {"CODEX_HOME": home}
        with mock.patch.object(tdroid_agent, "proc_env", return_value=env), \
                mock.patch.object(tdroid_agent, "_proc_start_time", return_value=time.time() - 120):
            with open(old), open(old_lock):  # before /clear
                self.assertEqual(tdroid_agent.codex_open_rollout(os.getpid()), (old, "thread-old"))
                with open(new_lock):  # after /clear: the cwd scan would find the old file too
                    self.assertEqual(tdroid_agent.codex_open_rollout(os.getpid()), (None, "thread-new"))
                    info = tdroid_agent.find_codex_session(os.getpid())
                    self.assertEqual((info["sessionId"], info["transcript"]), (None, False))
                    new = self.write("rollout-2026-11-30T13-37-06-thread-new.jsonl", "thread-new", [codex_user("u2", "two")])
                    info = tdroid_agent.find_codex_session(os.getpid())  # by folder scan, before it is open
                    self.assertEqual((info["sessionId"], info["transcript"], info.get("_exact")), ("thread-new", True, True))
                    with open(new):
                        os.utime(old)  # the old thread written later still isn't the one on screen
                        self.assertEqual(tdroid_agent.codex_open_rollout(os.getpid()), (new, "thread-new"))

    def test_name_from_the_session_index(self):
        home = os.path.join(self.dir, "codex")
        with open(os.path.join(home, "session_index.jsonl"), "w") as f:
            f.write(json.dumps({"id": "thread-0001", "thread_name": "First name"}) + "\n")
            f.write("not json\n")
            f.write(json.dumps({"id": "thread-0001", "thread_name": "Renamed"}) + "\n")
        self.assertEqual(tdroid_agent.codex_session_name(home, "thread-0001"), "Renamed")
        self.assertIsNone(tdroid_agent.codex_session_name(home, "other"))

    def test_rewind_and_fork_chain(self):
        """A rewind starts a segment that continues the thread's file up to a byte offset; a fork
        continues that segment. The chat shows the chain; the abandoned turn stays out."""
        thread = self.write("rollout-2026-11-26T22-51-08-thread-0001.jsonl", "thread-0001",
                            [codex_user("u1", "one"), codex_reply("a1", "reply one")])
        cut = os.path.getsize(thread)  # the rewind goes back to here
        with open(thread, "a") as f:
            f.writelines([codex_user("u2", "abandoned"), codex_reply("a2", "abandoned reply")])
        seg = self.write("rollout-2026-11-26T22-57-33-thread-0001_segment-0002.jsonl", "thread-0001",
                         [codex_user("u3", "after rewind"), codex_reply("a3", "reply three")], ("thread-0001", cut))
        fork = self.write("rollout-2026-11-26T22-59-45-forked-0003.jsonl", "forked-0003",
                          [codex_user("u4", "in the fork")], ("segment-0002", os.path.getsize(seg)))

        def texts(msgs):
            return [m["text"] for m in msgs]

        n = tdroid_agent.normalizer_for(seg)
        self.assertEqual(texts(n.read_tail(50)[0]), ["one", "reply one", "after rewind", "reply three"])
        self.assertFalse(n.tail_more)
        n = tdroid_agent.normalizer_for(fork)
        msgs, end = n.read_tail(50)
        self.assertEqual(texts(msgs), ["one", "reply one", "after rewind", "reply three", "in the fork"])
        self.assertEqual(end, os.path.getsize(fork))  # the follower reads on in the fork's own file
        msgs, _ = n.read_tail(2)
        self.assertEqual((texts(msgs), n.tail_more), (["reply three", "in the fork"], True))
        older, more = n.read_before("a3", 2)
        self.assertEqual((texts(older), more), (["reply one", "after rewind"], True))
        older, more = n.read_before("a3", 5)
        self.assertEqual((texts(older), more), (["one", "reply one", "after rewind"], False))

    def test_model_and_effort(self):
        path = self.write("rollout-x-thread-0001.jsonl", "thread-0001", [
            codex_line("turn_context", {"model": "gpt-6-astra", "effort": "low", "cwd": "/p"}),
            codex_user("u1", "hi"),
            codex_line("event", {"type": "thread_settings_applied",
                                 "thread_settings": {"model": "gpt-6-luna", "reasoning_effort": "high"}}),
        ])
        n = tdroid_agent.normalizer_for(path)
        n.read_tail(50)
        self.assertEqual((n.model, n.effort), ("gpt-6-luna", "high"))
        with open(path, "a") as f:
            f.write(codex_line("turn_context", {"model": "plain-model", "effort": None}))
        n.read_forward_from(0)
        self.assertEqual((n.model, n.effort), ("plain-model", None))

    def test_pasted_image(self):
        """The item lists the image by path; the model-level message just before it has the data."""
        import base64
        png = base64.b64encode(b"\x89PNG fake").decode()
        path = self.write("rollout-x-thread-0001.jsonl", "thread-0001", [
            codex_line("response_item", {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "<image name=[Image #1]>"},
                {"type": "input_image", "image_url": "data:image/png;base64," + png},
                {"type": "input_text", "text": "[Image #1] what colour?"}]}),
            codex_line("item", {"type": "UserMessage", "id": "01a21b93-2831-7a51-a4b0-7d443b63459f", "content": [
                {"type": "local_image", "path": "/tmp/red.png"},
                {"type": "text", "text": "[Image #1] what colour?"}]}),
        ])
        msgs, _ = tdroid_agent.normalizer_for(path).read_tail(50)
        self.assertEqual([(m["text"], m.get("images")) for m in msgs],
                         [("what colour?", ["01a21b93-2831-7a51-a4b0-7d443b63459f:0"])])
        self.assertEqual(tdroid_agent.image_from_transcript(path, msgs[0]["images"][0]), (png, "image/png"))
        with self.assertRaises(ValueError):  # index 1 is the text, not an image
            tdroid_agent.image_from_transcript(path, "01a21b93-2831-7a51-a4b0-7d443b63459f:1")

    def test_turn_open_and_state(self):
        """Codex hides its Working row while it streams a reply: an open turn in the file is working."""
        path = self.write("rollout-x-thread-0001.jsonl", "thread-0001", [
            codex_line("event", {"type": "task_started", "turn_id": "t1"})])
        self.assertTrue(tdroid_agent.codex_turn_open(path))
        # mid-stream, the screen alone reads idle: no Working row
        self.assertEqual(tdroid_agent.classify_screen_state(codex_fixture("streaming.txt"), "codex"), "idle")
        tdroid_agent.SESSION_FILES["thread-0001"] = path
        with mock.patch.object(tdroid_agent, "get_state_from_screen", return_value="idle"):
            self.assertEqual(tdroid_agent.get_session_state("thread-0001", "%9", "codex"), "working")
        with mock.patch.object(tdroid_agent, "get_state_from_screen", return_value="waiting"):
            self.assertEqual(tdroid_agent.get_session_state("thread-0001", "%9", "codex"), "waiting")
        for end in ("task_complete", "turn_aborted"):
            with open(path, "a") as f:
                f.write(codex_line("event", {"type": end, "turn_id": "t1"}))
            self.assertFalse(tdroid_agent.codex_turn_open(path))
            with open(path, "a") as f:
                f.write(codex_line("event", {"type": "task_started", "turn_id": "t2"}))
            self.assertTrue(tdroid_agent.codex_turn_open(path))
        old = time.time() - 600  # an open turn nobody writes to: Codex died mid-turn
        os.utime(path, (old, old))
        self.assertFalse(tdroid_agent.codex_turn_open(path))
        with mock.patch.object(tdroid_agent, "get_state_from_screen", return_value="idle"):
            self.assertEqual(tdroid_agent.get_session_state("thread-0001", "%9", "codex"), "idle")
        tdroid_agent.SESSION_FILES.pop("thread-0001", None)

    def test_approval_card(self):
        p = tdroid_agent.parse_prompt(codex_fixture("approval.txt"), "codex")
        self.assertEqual(p["question"], "Would you like to run the following command?")
        self.assertEqual(p["detail"], "$ touch /var/tmp/cx-approval-test.txt\n"  # the command first: the card shows 3 rows
                         "Environment: local\n"
                         "Reason: Allow this command to create /var/tmp/cx-approval-test.txt outside the sandbox?")
        self.assertEqual([o["keys"] for o in p["options"]], [["Enter"], ["Down", "Enter"], ["Down", "Down", "Enter"]])

    def test_intro(self):
        self.assertEqual(tdroid_agent.parse_intro(codex_fixture("intro.txt"), "codex"),
                         {"agent": "Codex", "version": "0.172.0", "details": ["/home/user/project"],
                          "status": ["GPT-6-Astra max"]})

    def test_queued(self):
        plain = codex_fixture("queued.txt").split("\n")
        start, texts = tdroid_agent.codex_pending(plain)
        self.assertEqual((plain[start].strip(), texts), ("• Queued follow-up inputs", ["QUEUED please say bye"]))
        self.assertEqual(tdroid_agent.codex_pending(codex_fixture("intro.txt").split("\n"))[1], [])

    def test_turn_end_changes_the_screen_key(self):
        """Codex often finishes drawing before it writes task_complete: the screen text doesn't change,
        but the live block must go, so the turn's end alone makes a new screen event (2026-12-20)."""
        path = os.path.join(self.dir, "rollout-2026-12-20T16-00-00-t1.jsonl")
        with open(path, "w") as f:
            f.write(codex_line("session_meta", {"id": "t1", "cwd": "/p"}))
            f.write(codex_line("event", {"type": "task_started"}))
            f.write(codex_user("u1", "hi"))
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=CaptureOut())
        srv._transcript_path, srv._transcript_norm = path, tdroid_agent.CodexNormalizer(path)
        snap = {"text": "• Done.\n\n› ", "prompt": None}
        with mock.patch.object(tdroid_agent, "codex_turn_open", side_effect=[True, False]):
            busy, idle = srv._screen_key("%1", snap), srv._screen_key("%1", snap)
        self.assertNotEqual(busy, idle)

    def test_live_block(self):
        """The reply being streamed: from below your message down to the input box."""
        user = ("Write a plain-text poem about terminals: 30 short numbered lines, then a one-paragraph prose "
                "note of about 80 words about tmux. No tools.")
        rows = tdroid_agent.codex_live_block(codex_fixture("streaming.txt"), user).split("\n")
        self.assertEqual((rows[0], rows[-1], len(rows)), ("• 1. A cursor waits.", "  8. Each", 8))
        # your message's echo scrolled away: below the newest echo on screen (here a steered message)
        self.assertIsNone(tdroid_agent.codex_live_block(codex_fixture("queued.txt"), "Create a file b.txt"))
        rows = tdroid_agent.codex_live_block(CODEX_WORKING, "Run the shell command 'sleep 6 && echo done' and tell me its output.")
        self.assertEqual(rows, "• I’ll run the command and report its output.")  # stops at the Working row

    def test_live_block_anchor(self):
        """The echo found by its start, however it wrapped; an image on its own; a newer message (one the
        session file doesn't have yet, below the one it has: the block starts under it)."""
        screen = ("› What does the settings page do?\n\n• It lists the account options.\n\n"
                  "› Fix the crash in\n  /home/user/project/src/very/long/path/to/settings_page_controller.ts please\n\n"
                  "• Looking at the controller.\n\n• Working (3s • esc to interrupt)\n\n› Ask Codex to do anything\n")
        user = "Fix the crash in /home/user/project/src/very/long/path/to/settings_page_controller.ts please"
        self.assertEqual(tdroid_agent.codex_live_block(screen, user), "• Looking at the controller.")
        image_only = "› hi\n\n• hello\n\n› [Image #1]\n\n• That is a red square.\n\n› Ask Codex to do anything\n"
        self.assertEqual(tdroid_agent.codex_live_block(image_only, ""), "• That is a red square.")
        self.assertEqual(tdroid_agent.codex_live_block(image_only, "hi"), "• That is a red square.")

    def test_live_block_markdown_echo(self):
        """Codex draws your message's markdown styled, without its markers: the echo is still found,
        and its rows stay out of the bubble (seen: the echo's tail at the top of the bubble)."""
        user = ("Write 60 numbered lines, each about a different animal; put one word in **bold** and one in "
                "`inline code` on every line. End with the word FINISHED.")
        screen = ("\n› Write 60 numbered lines, each about a different animal; put one word in bold and one\n"
                  "  in inline code on every line. End with the word FINISHED.\n\n\n"
                  "• 1. A sea otter floats on its back.\n\n• Working (3s • esc to interrupt)\n\n› Ask Codex to do anything\n")
        self.assertEqual(tdroid_agent.codex_live(screen, user), ("• 1. A sea otter floats on its back.", True))
        first = "\n› Use `snake_case` for **all** names\n  in the module\n\n• Done.\n\n› Ask\n"
        self.assertEqual(tdroid_agent.codex_live(first.replace("`", "").replace("**", ""), "Use `snake_case` for **all** names in the module"),
                         ("• Done.", True))

    def test_live_block_after_the_echo_scrolled(self):
        """The echo's wrapped tail at the top, or Codex's pinned one-row copy cut with "…": the block
        starts below it. Only an echo below the top row anchors the block (the screen holds the turn)."""
        user = "Explain the plan in detail where one point is long, then list the steps"
        tail = ("  point is long, then list the steps\n\n\n• Here is the plan.\n  1. Read\n\n"
                "• Working (3s • esc to interrupt)\n\n› Ask Codex to do anything\n")
        self.assertEqual(tdroid_agent.codex_live(tail, user), ("• Here is the plan.\n  1. Read", False))
        pinned = "› Explain the plan in detail where o…\n\n  1. Read\n  2. Write\n\n› Ask Codex to do anything\n"
        self.assertEqual(tdroid_agent.codex_live(pinned, user), ("  1. Read\n  2. Write", False))
        whole = "\n› Explain the plan in detail where one\n  point is long, then list the steps\n\n• Plan.\n\n› Ask Codex\n"
        self.assertEqual(tdroid_agent.codex_live(whole, user), ("• Plan.", True))
        coloured = "\x1b[1m› Explain the plan in detail where one\n  point is long, then list the steps\n\n• Plan.\n\n› Ask\n"
        self.assertEqual(tdroid_agent.codex_live(coloured, user)[0], "\x1b[1m• Plan.")  # the colours it is drawn in

    def test_live_long_reply(self):
        """A reply taller than the screen, from a real Codex's screens (codex-cli 0.172; the echo
        scrolls off, Codex pins a cut copy, redraws a heading's block): the bubble is the reply once,
        in order, without gap rows or rows of your message (seen: sections repeated, " …" gaps)."""
        with open(os.path.join(CODEX_FIXTURES, "live-long.frames")) as f:
            frames = [fr.split("\n", 1)[1].rstrip("\n") for fr in f.read().split("=== frame ")[1:]]
        user = ("Reply in markdown only: a level-2 heading, a 3-level nested list, a table with 6 columns where one cell "
                "is about 120 characters long, a fenced python code block with one line over 150 characters, a sentence "
                "with inline code and bold text. Then 20 numbered short lines about col")
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=CaptureOut())
        srv._transcript_norm = tdroid_agent.CodexNormalizer("/nonexistent")
        srv._transcript_norm.last_user = user
        with mock.patch.object(tdroid_agent, "codex_turn_open", return_value=True):
            for fr in frames:
                live = srv._pi_live({"text": fr, "width": 100}, "codex")
        rows = [tdroid_agent.ANSI_RE.sub("", r).rstrip() for r in live.split("\n")]
        self.assertEqual(rows[0], "• ## Colors")
        self.assertNotIn(" …", rows)
        self.assertEqual([r.split(".")[0].strip() for r in rows if re.match(r"^  \d+\. ", r)], [str(i) for i in range(1, 21)])
        self.assertEqual(sum("Visible light" in r for r in rows), 1)
        self.assertFalse(any("characters, a sentence" in r or r.startswith("›") for r in rows))

    def test_steer_and_queued(self):
        """Messages typed with Enter while Codex works (steer) are pending too, before the queued ones;
        the status stays Codex's busy row (seen: the steer block's "(press esc to interrupt …)")."""
        screen = ("› Run sleep 25 as one tool call, then reply with the word alpha.\n\n\n"
                  "• I’ll wait for the command to finish.\n\n• Ran sleep 25\n  └ (no output)\n\n"
                  "◦ Working (34s • esc to interrupt)\n\n"
                  "• Messages to be submitted after next tool call (press esc to interrupt and send immediately)\n"
                  "  ↳ Steer: also say gamma.\n\n"
                  "• Queued follow-up inputs\n  ↳ Queued one: also say beta.\n    shift+← edit last queued message\n\n\n"
                  "› Ask Codex to do anything\n")
        plain = screen.split("\n")
        start, texts = tdroid_agent.codex_pending(plain)
        self.assertEqual((plain[start][:30], texts),
                         ("• Messages to be submitted aft", ["Steer: also say gamma.", "Queued one: also say beta."]))
        self.assertEqual(tdroid_agent.parse_status(screen), "Working (34s • esc to interrupt)")
        self.assertEqual(tdroid_agent.parse_status(screen, "codex"), "Working (34s • esc to interrupt)")
        self.assertEqual(tdroid_agent.codex_live_block(screen, "Run sleep 25 as one tool call, then reply with the word alpha."),
                         "• I’ll wait for the command to finish.\n\n• Ran sleep 25\n  └ (no output)")

    def test_running_command_and_interrupt(self):
        """Records as codex-cli 0.172 writes them: the exec script when it starts (a card with no
        output yet), its CommandExecution when it ends (fills that card), and an interrupted turn
        (a notice). Here the interrupted command completed after the abort, as it did on a real Codex."""
        def script(call, cmd):
            return codex_line("response_item", {"type": "custom_tool_call", "status": "completed", "call_id": call,
                                                "name": "exec", "input": f"text(await tools.exec_command({{cmd:{json.dumps(cmd)},yield_time_ms:25000}}))\n"})

        def done(eid, cmd, out):
            return codex_line("item", {"type": "CommandExecution", "id": eid, "command": ["/bin/bash", "-lc", cmd],
                                       "status": "completed", "aggregated_output": out, "exit_code": 0})
        path = self.write("rollout-x-thread-0001.jsonl", "thread-0001", [
            codex_user("u1", "run it"), codex_line("event", {"type": "task_started", "turn_id": "t1"}),
            script("call_1", 'sleep 20 && echo "done"')])
        n = tdroid_agent.normalizer_for(path)
        msgs, off = n.read_tail(50)
        self.assertEqual([(m["kind"], m["tool"] and (m["tool"]["summary"], m["tool"]["output"])) for m in msgs],
                         [("text", None), ("tool", ('sleep 20 && echo "done"', None))])
        card = msgs[1]["uuid"]
        with open(path, "a") as f:
            f.write(codex_line("response_item", {"type": "custom_tool_call_output", "call_id": "call_1",
                                                 "output": "aborted by user after 7.8s"}))
            f.write(codex_line("event", {"type": "turn_aborted", "turn_id": "t1", "reason": "interrupted"}))
        new, tools, off = n.read_forward_from(off)
        self.assertEqual([(m["role"], m["kind"], m["text"], m["sidechain"], m["tool"]) for m in new],
                         [("system", "notice", "Interrupted", False, None)])
        self.assertEqual([(m["uuid"], m["tool"]["output"], m["tool"]["error"]) for m in tools],
                         [(card, "aborted by user after 7.8s", True)])
        with open(path, "a") as f:
            f.write(done("exec-1", 'sleep 20 && echo "done"', "done\n"))
            f.write(done("exec-2", "ls", "a.txt\n"))  # no script seen for it: a card of its own
        new, tools, off = n.read_forward_from(off)
        self.assertEqual([(m["uuid"], m["tool"]["output"], m["tool"]["error"]) for m in tools],
                         [(card, "done\n", False), ("exec-2", "a.txt\n", False)])
        self.assertEqual([m["uuid"] for m in new], ["exec-2"])
        msgs, _ = tdroid_agent.normalizer_for(path).read_tail(50)  # reopened: one card per command
        self.assertEqual([(m["kind"], m["text"] or m["tool"]["output"]) for m in msgs],
                         [("text", "run it"), ("tool", "done\n"), ("notice", "Interrupted"), ("tool", "a.txt\n")])

    def test_rerun_of_an_aborted_command(self):
        """The same command again after an abort with no completion: the new run's card gets the result."""
        def script(call):
            return codex_line("response_item", {"type": "custom_tool_call", "status": "completed", "call_id": call, "name": "exec",
                                                "input": 'text(await tools.exec_command({cmd:"npm test"}))\n'})
        path = self.write("rollout-x-thread-0001.jsonl", "thread-0001", [
            codex_user("u1", "test it"), script("call_1"),
            codex_line("response_item", {"type": "custom_tool_call_output", "call_id": "call_1", "output": "aborted by user after 7.8s"}),
            codex_line("event", {"type": "turn_aborted", "turn_id": "t1", "reason": "interrupted"}),
            codex_user("u2", "again"), script("call_2"),
            codex_line("item", {"type": "CommandExecution", "id": "exec-2", "command": ["/bin/bash", "-lc", "npm test"],
                                "status": "completed", "aggregated_output": "ok\n", "exit_code": 0})])
        msgs, _ = tdroid_agent.normalizer_for(path).read_tail(50)
        self.assertEqual([(m["tool"]["output"], m["tool"]["error"]) for m in msgs if m["tool"]],
                         [("aborted by user after 7.8s", True), ("ok\n", False)])

    def test_yielded_script_still_running(self):
        """A steer (or yield_time_ms) makes the exec script yield: "Script running with cell ID 4 …" is
        no result, the card stays running until its CommandExecution (seen: ✗ right after a steer)."""
        path = self.write("rollout-x-thread-0001.jsonl", "thread-0001", [
            codex_user("u1", "run it"),
            codex_line("response_item", {"type": "custom_tool_call", "status": "completed", "call_id": "call_1", "name": "exec",
                                         "input": 'text(await tools.exec_command({cmd:"sleep 25 && echo stepA",yield_time_ms:25000}))\n'})])
        n = tdroid_agent.normalizer_for(path)
        msgs, off = n.read_tail(50)
        with open(path, "a") as f:
            f.write(codex_line("response_item", {"type": "custom_tool_call_output", "call_id": "call_1",
                                                 "output": "Script running with cell ID 4\nWall time 5.6 seconds\nOutput:\n"}))
        new, tools, off = n.read_forward_from(off)
        self.assertEqual((new, tools), ([], []))
        with open(path, "a") as f:
            f.write(codex_line("item", {"type": "CommandExecution", "id": "exec-1", "command": ["/bin/bash", "-lc", "sleep 25 && echo stepA"],
                                        "status": "completed", "aggregated_output": "stepA\n", "exit_code": 0}))
        new, tools, off = n.read_forward_from(off)
        self.assertEqual([(m["uuid"], m["tool"]["output"], m["tool"]["error"]) for m in tools], [(msgs[1]["uuid"], "stepA\n", False)])

    def test_image_only_message_is_the_last_message(self):
        path = self.write("rollout-x-thread-0001.jsonl", "thread-0001", [
            codex_user("u1", "hi"),
            codex_line("item", {"type": "UserMessage", "id": "u2", "content": [
                {"type": "local_image", "path": "/tmp/red.png"}, {"type": "text", "text": "[Image #1]"}]})])
        n = tdroid_agent.normalizer_for(path)
        n.read_tail(50)
        self.assertEqual(n.last_user, "")

    def test_two_codex_in_one_folder(self):
        """The pane whose Codex holds the file keeps it; a fresh Codex's folder-scan guess loses."""
        path = self.write("rollout-2026-11-26T22-51-08-thread-0001.jsonl", "thread-0001", [codex_user("u1", "hi")])
        held = {"sessionId": "thread-0001", "transcript": True, "harness": "codex", "_pid": 1, "_exact": True}
        guess = {"sessionId": "thread-0001", "transcript": True, "harness": "codex", "_pid": 2}
        tdroid_agent.SESSION_FILES["thread-0001"] = path
        panes = [{"id": "%1", "claude": dict(held)}, {"id": "%2", "claude": dict(guess)}]
        tdroid_agent.one_pane_per_transcript(panes)
        tdroid_agent.SESSION_FILES.pop("thread-0001", None)
        self.assertEqual([(p["id"], p["claude"]["transcript"]) for p in panes], [("%1", True), ("%2", False)])
        env = {"CODEX_HOME": os.path.join(self.dir, "codex")}
        with open(path), mock.patch.object(tdroid_agent, "proc_env", return_value=env):
            self.assertTrue(tdroid_agent.find_codex_session(os.getpid()).get("_exact"))

    def test_guessed_matches_are_marked(self):
        panes = [{"id": "%1", "claude": {"sessionId": "a", "_exact": True, "_pid": 1}},
                 {"id": "%2", "claude": {"sessionId": "b", "_pid": 2}},
                 {"id": "%3", "claude": {"sessionId": None, "_pid": 3}}, {"id": "%4", "claude": None}]
        with mock.patch.object(tdroid_agent, "one_pane_per_transcript"):
            tdroid_agent.finish_panes(panes)
        self.assertEqual([p["claude"] for p in panes], [{"sessionId": "a"}, {"sessionId": "b", "guessed": True}, {"sessionId": None}, None])

    def test_two_live_agents_writing_one_session(self):
        """Two exact matches to one file (one agent resumed another's live session): both keep it, each
        told the other's pane; a guessed third pane still loses."""
        path = self.write("rollout-2026-11-26T22-51-08-thread-0001.jsonl", "thread-0001", [codex_user("u1", "hi")])
        held = {"sessionId": "thread-0001", "transcript": True, "harness": "codex", "_exact": True}
        tdroid_agent.SESSION_FILES["thread-0001"] = path
        panes = [{"id": "%1", "claude": dict(held, _pid=1)}, {"id": "%9", "claude": dict(held, _pid=2)},
                 {"id": "%4", "claude": {"sessionId": "thread-0001", "transcript": True, "harness": "codex", "_pid": 3}}]
        with mock.patch.object(tdroid_agent, "get_state_from_screen", return_value="idle"):
            tdroid_agent.one_pane_per_transcript(panes)
        tdroid_agent.SESSION_FILES.pop("thread-0001", None)
        self.assertEqual([(p["id"], p["claude"]["transcript"], p["claude"].get("shared")) for p in panes],
                         [("%1", True, ["%9"]), ("%9", True, ["%1"]), ("%4", False, None)])

    def test_menu_question_with_intro_above_and_a_tall_dialog(self):
        intro = codex_fixture("intro.txt").split("\n")
        box = max(i for i, l in enumerate(intro) if l.startswith("› "))
        menu = intro[:box] + ["  Select Model and Effort", "", "› 1. GPT-6-Astra (current)  Frontier", "  2. GPT-6-Luna  Fast",
                              "", "  enter select · esc back"]
        self.assertEqual(tdroid_agent.parse_prompt("\n".join(menu), "codex")["question"], "Select Model and Effort")
        approval = codex_fixture("approval.txt").split("\n")
        reason = next(i for i, l in enumerate(approval) if l.strip().startswith("Reason:"))
        tall = approval[:reason + 1] + ["  " + "more reason text " * 5] * 8 + approval[reason + 1:]
        p = tdroid_agent.parse_prompt("\n".join(tall), "codex")
        self.assertEqual(p["question"], "Would you like to run the following command?")
        self.assertLessEqual(len(p["detail"].split("\n")), 12)

    def test_turn_open_after_a_big_write(self):
        """A pasted image can put megabytes after task_started: the turn is still open."""
        path = self.write("rollout-x-thread-0001.jsonl", "thread-0001", [
            codex_line("event", {"type": "task_started", "turn_id": "t1"}),
            codex_line("response_item", {"type": "message", "role": "user", "content": [
                {"type": "input_image", "image_url": "data:image/png;base64," + "A" * 700000}]})])
        self.assertTrue(tdroid_agent.codex_turn_open(path))
        with open(path, "a") as f:
            f.write(codex_line("event", {"type": "task_complete", "turn_id": "t1"}))
        self.assertFalse(tdroid_agent.codex_turn_open(path))

    def test_turn_ends_with_its_final_answer(self):
        """codex-cli 0.179 writes task_complete about 0.2 s after the final answer, which the chat shows at once:
        the turn ends with that answer (the live bubble showed the reply twice meanwhile); commentary doesn't."""
        say = lambda phase: codex_line("item", {"type": "AgentMessage", "id": "m-" + phase, "phase": phase,
                                                "content": [{"type": "Text", "text": phase}]})
        path = self.write("rollout-y-thread-0002.jsonl", "thread-0002", [
            codex_line("event", {"type": "task_started", "turn_id": "t1"}), say("commentary")])
        self.assertTrue(tdroid_agent.codex_turn_open(path))
        with open(path, "a") as f:
            f.write(say("final_answer"))
        self.assertFalse(tdroid_agent.codex_turn_open(path))

    def test_intro_status_with_a_wrapped_draft(self):
        intro = codex_fixture("intro.txt").split("\n")
        box = max(i for i, l in enumerate(intro) if l.startswith("› "))
        intro[box:box + 1] = ["› a long draft that the composer", "  wraps and caches it"]
        self.assertEqual(tdroid_agent.parse_intro("\n".join(intro), "codex")["status"], ["GPT-6-Astra max"])


FAKE_APP_SERVER = "import sys, time\nfs = [open(p) for p in sys.argv[2:]]\ntime.sleep(60)\n"


class TestCodex177(unittest.TestCase):
    """Codex 0.177: legacy-history rollouts (legacy-0.177.jsonl: a real thread started by an app-server
    client with historyMode "legacy", then resumed in the TUI; paths replaced, long records cut),
    paginated records new in 0.177, the app-server daemon that holds every TUI's threads, and screens
    captured from a real codex-cli 0.177.4 (paths replaced)."""

    LEGACY = os.path.join(CODEX_FIXTURES, "legacy-0.177.jsonl")

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        tdroid_agent._codex_served[:] = [None, None, None]

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def rollout(self, name, meta, lines):
        path = os.path.join(self.dir, name)
        with open(path, "w") as f:
            f.write(codex_line("session_meta", {"id": "thread-1", "cwd": "/p", "cli_version": "0.177.4", **meta}))
            f.writelines(lines)
        return path

    def test_legacy_rollout(self):
        """One source per kind: the event_msg records, not the response_item copies (nor developer text)."""
        n = tdroid_agent.normalizer_for(self.LEGACY)
        msgs, _ = n.read_tail(100)
        self.assertTrue(n.legacy)

        def row(m):
            if m["tool"]:
                return (m["tool"]["name"], m["tool"]["summary"])
            return (m["role"], m["text"][:24])
        self.assertEqual([row(m) for m in msgs], [
            ("user", "Run `ls -1`, then run `c"), ("assistant", "I’ll run the commands in"),
            ("Bash", "ls -1\ncat missing.txt\ntail -n 3 notes.txt"), ("Bash", "cat notes.txt"),
            ("Edit", "/home/user/project/notes.txt"), ("assistant", "- `ls -1` listed `notes."),
            ("user", "What colour is this imag"), ("assistant", "The image is red. I’ll r"),
            ("exa.web_search_exa", "tmux pane"), ("WebSearch", "tmux"), ("assistant", "The image is **red**.\n\n|"),
            ("user", "Test: call your exec too"), ("assistant", "I’ll run the malformed s"),
            ("Bash", "sleep 40 && echo done"), ("system", "Interrupted"),
            ("user", "Call exec once with exac"), ("assistant", "I’ll run the exact scrip"),
            ("Bash", "sleep 6 && echo waited"), ("clock.sleep", ""), ("assistant", "391"),
            ("system", "Conversation compacted"),
            ("user", "Run `wc -l notes.txt` an"), ("assistant", "I’ll check the line coun"), ("Bash", "wc -l notes.txt"),
            ("assistant", "3"),
        ])
        bash = msgs[2]["tool"]
        self.assertEqual((bash["output"], bash["error"]),
                         ("notes.txt\ncat: missing.txt: No such file or directory\n(exit 1)\nalpha\nbeta", True))
        self.assertEqual((msgs[3]["tool"]["output"], msgs[3]["tool"]["error"]), ("alpha\nbeta\ngamma\n", False))
        self.assertEqual((msgs[13]["tool"]["output"], msgs[13]["tool"]["error"]), ("aborted by user after 19.5s", True))
        self.assertTrue(msgs[8]["tool"]["output"].startswith("Title: Getting Started"))
        self.assertEqual(len(msgs[6]["images"]), 1)
        data, media = tdroid_agent.image_from_transcript(self.LEGACY, msgs[6]["images"][0])
        self.assertEqual((media, data[:8]), ("image/png", "iVBORw0K"))
        self.assertEqual((n.model, n.effort, n.last_user), ("gpt-6.3-astra", "low", "Run `wc -l notes.txt` and reply with the count only."))
        self.assertEqual(len({m["uuid"] for m in msgs}), len(msgs))
        self.assertEqual(tdroid_agent.normalizer_for(self.LEGACY).read_tail(100)[0], msgs)  # the same ids every read
        older, more = n.read_before(msgs[6]["uuid"], 3)
        self.assertEqual(([row(m) for m in older], more), ([("Bash", "cat notes.txt"), ("Edit", "/home/user/project/notes.txt"),
                                                           ("assistant", "- `ls -1` listed `notes.")], True))
        self.assertEqual(tdroid_agent.search_transcript(self.LEGACY, "colour image")[0], 1)  # not its response_item copy
        self.assertEqual(tdroid_agent.search_transcript(self.LEGACY, "permissions instructions")[0], 0)

    def test_legacy_yield_wait_and_reasoning(self):
        """Keys as in a real 0.177 legacy rollout (agent_reasoning: type, text; user_message images: null)."""
        def script(call, src):
            return codex_line("response_item", {"type": "custom_tool_call", "status": "completed", "call_id": call, "name": "exec", "input": src})

        def output(call, out, kind="custom_tool_call_output"):
            return codex_line("response_item", {"type": kind, "call_id": call, "output": out})
        path = self.rollout("rollout-legacy.jsonl", {"history_mode": "legacy"}, [
            codex_line("event", {"type": "user_message", "message": "run it", "images": None, "local_images": [], "text_elements": []}),
            codex_line("event", {"type": "agent_reasoning", "text": "**Running the command**"}),
            script("call_1", "let r=await tools.exec_command({cmd:'sleep 25 && echo \\'A\\'',yield_time_ms:1000});text(r)\n"),
            output("call_1", "Script running with cell ID g1:2\nWall time 1.0 seconds\nOutput:\n"),
        ])
        n = tdroid_agent.normalizer_for(path)
        msgs, off = n.read_tail(50)
        self.assertEqual([(m["kind"], m["text"] or (m["tool"]["summary"], m["tool"]["output"])) for m in msgs],
                         [("text", "run it"), ("thinking", "**Running the command**"), ("tool", ("sleep 25 && echo 'A'", None))])
        with open(path, "a") as f:
            f.write(codex_line("response_item", {"type": "function_call", "name": "wait", "call_id": "call_2",
                                                 "arguments": json.dumps({"cell_id": "g1:2", "yield_time_ms": 30000})}))
            f.write(output("call_2", [{"type": "input_text", "text": "Script completed\nWall time 24.0 seconds\nOutput:\n"},
                                      {"type": "input_text", "text": json.dumps({"chunk_id": "c1", "exit_code": 0, "output": "A\n"})}],
                           "function_call_output"))
        new, tools, off = n.read_forward_from(off)
        self.assertEqual((new, [(m["uuid"], m["tool"]["output"], m["tool"]["error"]) for m in tools]), ([], [("call_1", "A", False)]))

    def test_paginated_records_new_in_177(self):
        """A compaction item is a notice; a single-quoted command gets its running card; a script that
        yielded and was then aborted while its `wait` ran marks the card failed (seen on a real 0.177:
        the CommandExecution came 20 s after the abort)."""
        def item(it):
            return codex_line("item", it)
        path = self.rollout("rollout-paginated.jsonl", {"history_mode": "paginated"}, [
            item({"type": "ContextCompaction", "id": "cc-1"}),
            codex_line("response_item", {"type": "custom_tool_call", "status": "completed", "call_id": "call_1", "name": "exec",
                                         "input": "let r=await tools.exec_command({cmd:'sleep 40 && echo done',yield_time_ms:30000});text(r)\n"}),
            codex_line("response_item", {"type": "custom_tool_call_output", "call_id": "call_1",
                                         "output": "Script running with cell ID g29:5\nWall time 9.9 seconds\nOutput:\n"}),
        ])
        n = tdroid_agent.normalizer_for(path)
        msgs, off = n.read_tail(50)
        self.assertEqual([(m["kind"], m["text"] or (m["tool"]["summary"], m["tool"]["output"])) for m in msgs],
                         [("notice", "Conversation compacted"), ("tool", ("sleep 40 && echo done", None))])
        with open(path, "a") as f:
            f.write(codex_line("response_item", {"type": "function_call", "name": "wait", "call_id": "call_2",
                                                 "arguments": '{"cell_id":"g29:5","yield_time_ms":45000}'}))
            f.write(codex_line("response_item", {"type": "function_call_output", "call_id": "call_2", "output": "aborted by user after 6.0s"}))
        new, tools, off = n.read_forward_from(off)
        self.assertEqual([(m["tool"]["output"], m["tool"]["error"]) for m in tools], [("aborted by user after 6.0s", True)])
        with open(path, "a") as f:
            f.write(item({"type": "CommandExecution", "id": "exec-1", "command": ["/bin/bash", "-lc", "sleep 40 && echo done"],
                          "status": "completed", "aggregated_output": "done\n", "exit_code": 0}))
            f.write(codex_line("response_item", {"type": "custom_tool_call", "status": "completed", "call_id": "call_3", "name": "exec",
                                                 "input": 'text(await tools.exec_command({cmd:"make"}))\n'}))
            f.write(codex_line("response_item", {"type": "custom_tool_call_output", "call_id": "call_3", "output": [
                {"type": "input_text", "text": "Script failed\nWall time 0.0 seconds\nOutput:\n"},
                {"type": "input_text", "text": "Script error:\nSyntaxError: Unexpected token ')'"}]}))
        new, tools, off = n.read_forward_from(off)
        self.assertEqual([(m["tool"]["summary"], m["tool"]["output"], m["tool"]["error"]) for m in tools],
                         [("sleep 40 && echo done", "done\n", False), ("make", "Script error:\nSyntaxError: Unexpected token ')'", True)])

    def test_screens(self):
        intro = codex_fixture("intro-0.177.txt")
        self.assertEqual(tdroid_agent.parse_intro(intro, "codex"),
                         {"agent": "Codex", "version": "0.177.4", "details": ["/home/user/project"], "status": ["GPT-6.3-Astra low"]})
        p = tdroid_agent.parse_prompt(codex_fixture("approval-0.177.txt"), "codex")
        self.assertEqual((p["question"], p["detail"].split("\n")[0]), ("Would you like to run the following command?", "$ touch touched.txt"))
        self.assertEqual([o["keys"] for o in p["options"]], [["Enter"], ["Down", "Enter"], ["Down", "Down", "Enter"]])
        steer = codex_fixture("steer-0.177.txt")
        self.assertEqual(tdroid_agent.codex_pending(steer.split("\n"))[1], ["Queued one: also say beta."])
        self.assertEqual(tdroid_agent.parse_status(steer, "codex"), "Working (17s • esc to interrupt)")
        self.assertEqual(tdroid_agent.classify_screen_state(steer, "codex"), "working")
        # the footer's thread title
        self.assertEqual(tdroid_agent.codex_footer_title(intro), "")
        self.assertEqual(tdroid_agent.codex_footer_title(codex_fixture("titled-0.177.txt")), "Reply with kiwi")
        self.assertIsNone(tdroid_agent.codex_footer_title(codex_fixture("approval-0.177.txt")))
        narrow = ("› Ask Codex to do anything\n" + "─" * 60 + "\n  GPT-6.3-Astra low · /home/user/a-very-long-\n"
                  "  folder/name/project · List files as\n  bullets\n  ← for agents · ? for shortcuts\n")
        self.assertEqual(tdroid_agent.codex_footer_title(narrow), "List files as bullets")
        self.assertTrue(tdroid_agent._codex_title_match("List files as bullets", "List files as bul…"))
        # a fourth footer item after the title (the agent, "Main [default]") doesn't stop the match
        self.assertTrue(tdroid_agent._codex_title_match("proj-notes", "proj-notes · Main [default]"))
        self.assertFalse(tdroid_agent._codex_title_match("proj", "proj-notes · Main [default]"))
        # no rule under the input box: the footer is the rows above the hints row
        norule = "• done\n\n› Ask Codex to do anything\n\n  GPT-6.3-Astra max · ~/w/proj · proj notes · Main [default]\n  ← for agents · ? for shortcuts\n"
        self.assertEqual(tdroid_agent.codex_footer_title(norule), "proj notes · Main [default]")
        self.assertTrue(tdroid_agent._codex_title_match("proj notes", tdroid_agent.codex_footer_title(norule)))
        # streaming with no busy row: the rule above the input box isn't part of the reply
        screen = ("› Write a poem\n\n• 1. A cursor waits.\n  2. The prompt blinks.\n" + "─" * 60 + "\n› Ask Codex to do anything\n"
                  + "─" * 60 + "\n  GPT-6.3-Astra low · /home/user/project\n")
        self.assertEqual(tdroid_agent.codex_live_block(screen, "Write a poem"), "• 1. A cursor waits.\n  2. The prompt blinks.")

    def spawn(self, argv, cwd=None, env=None):
        p = subprocess.Popen(argv, cwd=cwd or self.dir, env=dict(os.environ, **(env or {})))
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p.pid

    def test_daemon_discovery(self):
        """A 0.177 TUI holds no rollout or lock: the app-server daemon holds them for all its clients."""
        home = os.path.join(self.dir, "codex")
        locks = os.path.join(home, "thread-writer-locks")
        day = os.path.join(home, "sessions", time.strftime("%Y/%m/%d"))
        proj = os.path.join(self.dir, "proj")
        for d in (locks, day, proj):
            os.makedirs(d)
        tui = self.spawn(["sleep", "60"], cwd=proj, env={"CODEX_HOME": home})
        time.sleep(0.3)

        def thread(tid, originator="codex-tui", cwd=proj, age=0, file=True):
            lock = os.path.join(locks, tid + ".lock")
            open(lock, "w").close()
            os.utime(lock, (time.time() - age, time.time() - age))
            if not file:
                return [lock]
            path = os.path.join(day, f"rollout-2026-12-14T07-34-40-{tid}.jsonl")
            with open(path, "w") as f:
                f.write(codex_line("session_meta", {"id": tid, "cwd": cwd, "originator": originator, "history_mode": "paginated"}))
            return [lock, path]

        def daemon(*files):
            pid = self.spawn([sys.executable, "-c", FAKE_APP_SERVER, "app-server", *files])
            time.sleep(0.3)
            return pid
        servers = [daemon(*thread("t-mine"), *thread("t-other", cwd="/elsewhere"))]

        def find(screen=None):
            procs = ({}, {pid: "codex" for pid in servers + [tui]})
            with mock.patch.object(tdroid_agent, "tmux_run", return_value=screen or ""):
                info = tdroid_agent.find_codex_session(tui, "%1" if screen else None, procs)
            return info["sessionId"], info.get("_exact")
        self.assertEqual(find(), ("t-mine", True))
        # Claude Code's Codex plugin starts a thread here too (another originator): the footer decides
        servers.append(daemon(*thread("t-plugin", originator="Claude Code")))
        self.assertEqual(find(), ("t-mine", None))  # without the screen: a TUI's thread
        with open(os.path.join(home, "session_index.jsonl"), "w") as f:
            f.write(json.dumps({"id": "t-mine", "thread_name": "Reply with kiwi"}) + "\n")
            f.write(json.dumps({"id": "t-plugin", "thread_name": "Review the diff"}) + "\n")
        self.assertEqual(find(codex_fixture("titled-0.177.txt")), ("t-mine", True))
        # /clear: a new thread (a lock, no file yet); the old one stays loaded a few minutes
        servers.append(daemon(*thread("t-new", file=False)))
        self.assertEqual(find(codex_fixture("intro-0.177.txt")), (None, None))  # no title: the fresh thread
        self.assertEqual(find(), ("t-mine", None))  # no footer (a menu is up): its TUI-started thread here, a guess
        # the pane's thread is the plugin's: while a menu or /status hides the footer, the pane keeps that
        # exact match rather than the TUI-started guess
        with open(os.path.join(home, "session_index.jsonl"), "w") as f:
            f.write(json.dumps({"id": "t-plugin", "thread_name": "Reply with kiwi"}) + "\n")
        self.assertEqual(find(codex_fixture("titled-0.177.txt")), ("t-plugin", True))
        self.assertEqual(find(codex_fixture("approval-0.177.txt")), ("t-plugin", True))
        # no app-server at all: the folder scan, as before (the newest file here)
        self.assertEqual(tdroid_agent.find_codex_session(tui, None, ({}, {tui: "codex"}))["sessionId"], "t-plugin")


AGY_FIXTURES =os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "agy")
AGY_CONV = "5699807e-edfe-4236-8fe4-83dc81ede880"


def agy_fixture(name):
    with open(os.path.join(AGY_FIXTURES, name)) as f:
        return f.read()


def agy_step(i, kind, source="MODEL", **fields):
    """One transcript_full.jsonl record in agy 1.5.8's shape (compact JSON, step_index first)."""
    return json.dumps({"step_index": i, "source": source, "type": kind, "status": "DONE",
                       "created_at": "2026-11-27T06:39:05Z", **fields}, separators=(",", ":")) + "\n"


class TestAgy(unittest.TestCase):
    """Antigravity CLI (agy): discovery by its presence lock, its transcript (synthetic, in 1.5.8's
    shape), and screens captured from a real agy 1.5.8 (account and paths replaced)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.data = os.path.join(self.dir, ".gemini", "antigravity-cli")
        self.logs = os.path.join(self.data, "brain", AGY_CONV, ".system_generated", "logs")
        os.makedirs(self.logs)
        os.makedirs(os.path.join(self.data, "presence"))
        os.makedirs(os.path.join(self.data, "annotations"))
        self.path = os.path.join(self.logs, "transcript_full.jsonl")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_session_from_the_presence_lock(self):
        with open(self.path, "w") as f:
            f.write(agy_step(0, "USER_INPUT", "USER_EXPLICIT", content="<USER_REQUEST>\nhi\n</USER_REQUEST>"))
        with open(os.path.join(self.data, "annotations", AGY_CONV + ".pbtxt"), "w") as f:
            f.write('title:"List Of \\"Mountain\\" Facts"\n')
        lock = os.path.join(self.data, "presence", AGY_CONV + ".lock")
        with open(lock, "w"):  # this process stands in for agy
            info = tdroid_agent.find_agy_session(os.getpid())
        self.assertEqual((info["harness"], info["sessionId"], info["transcript"], info["name"]),
                         ("agy", AGY_CONV, True, 'List Of "Mountain" Facts'))
        self.assertEqual(tdroid_agent.find_transcript(AGY_CONV), self.path)
        self.assertIsInstance(tdroid_agent.normalizer_for(self.path), tdroid_agent.AgyNormalizer)

    def test_transcript(self):
        with open(self.path, "w") as f:
            f.write(agy_step(0, "USER_INPUT", "USER_EXPLICIT", content=(
                "<USER_REQUEST>\nRun this shell command: date > now.txt\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n"
                "The current local time is: 2026-11-26T23:39:05-07:00.\n</ADDITIONAL_METADATA>\n<USER_SETTINGS_CHANGE>\n"
                "The user changed setting `Model Selection` from None to Gemini 3.8 Flash (Low). No need to comment on "
                "this change if the user doesn't ask about it.\n</USER_SETTINGS_CHANGE>")))
            f.write(agy_step(1, "PLANNER_RESPONSE", thinking="Running it.", tool_calls=[
                {"name": "run_command", "args": {"CommandLine": "date > now.txt", "toolSummary": "Save the date"}},
                {"name": "read_file", "args": {"Path": "/p/now.txt"}}]))
            f.write(agy_step(2, "GENERIC", content="Created At: 2026-11-26T23:40:05-07:00\nCompleted At: "
                             "2026-11-26T23:40:14-07:00\nCommand exited with code 0."))
            f.write(agy_step(3, "GENERIC", content="Created At: x\nShowing lines 1-1 of 1\n1: Thu Nov 26"))
            f.write(agy_step(4, "SYSTEM_MESSAGE", "SYSTEM", content="<SYSTEM_MESSAGE>task finished</SYSTEM_MESSAGE>"))
            f.write(agy_step(5, "PLANNER_RESPONSE", content="Done."))
        n = tdroid_agent.normalizer_for(self.path)
        msgs, _ = n.read_tail(50)
        got = [(m["role"], m["kind"], m["text"] or (m["tool"] or {}).get("summary")) for m in msgs]
        self.assertEqual(got, [("user", "text", "Run this shell command: date > now.txt"),
                               ("assistant", "thinking", "Running it."),
                               ("tool", "tool", "date > now.txt"), ("tool", "tool", "/p/now.txt"),
                               ("assistant", "text", "Done.")])
        self.assertEqual((msgs[2]["tool"]["name"], msgs[2]["tool"]["output"]), ("Bash", "Command exited with code 0."))
        self.assertEqual(msgs[3]["tool"]["output"], "Showing lines 1-1 of 1\n1: Thu Nov 26")
        self.assertEqual((n.model, n.effort), ("Gemini 3.8 Flash", "low"))

    def test_pasted_image(self):
        """Served from the conversation's .user_uploaded folder by file name only."""
        import base64
        up = os.path.join(self.data, "brain", AGY_CONV, ".user_uploaded")
        os.makedirs(up)
        with open(os.path.join(up, "uploaded_media_1.png"), "wb") as f:
            f.write(b"\x89PNG fake")
        with open(self.path, "w") as f:
            f.write(agy_step(22, "USER_INPUT", "USER_EXPLICIT", content="<USER_REQUEST>\nWhat color?\n</USER_REQUEST>",
                             media=[{"mime_type": "image/png", "uri": "/elsewhere/uploaded_media_1.png"},
                                    {"mime_type": "image/png", "uri": "/etc/../../secret.png"}]))
        msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(50)
        s = "s22.20261127063905"  # the step index and its created_at
        self.assertEqual([(m["text"], m.get("images")) for m in msgs], [("What color?", [s + ":1", s + ":2"])])
        self.assertEqual(tdroid_agent.image_from_transcript(self.path, s + ":1"),
                         (base64.b64encode(b"\x89PNG fake").decode(), "image/png"))
        with self.assertRaises(OSError):  # only <conversation>/.user_uploaded/secret.png is looked at: not there
            tdroid_agent.image_from_transcript(self.path, s + ":2")
        for bad in ("s22:0", "s22:3", "22:1", "s22:1/../x", s + "x:1", "s22.1:1"):
            with self.assertRaises(ValueError):
                tdroid_agent.image_from_transcript(self.path, bad)

    def test_approval_menu(self):
        text = agy_fixture("approval.txt")
        p = tdroid_agent.parse_prompt(text, "agy")
        self.assertEqual(p["question"], "Run this command?")
        self.assertEqual(p["detail"], "Requesting permission for:\nsleep 8 && date > now2.txt")
        self.assertEqual([o["key"] for o in p["options"]], ["1", "2", "3", "4"])
        self.assertTrue(p["options"][2]["label"].endswith("(Persist to settings.json)"))  # wrapped at column 0
        self.assertEqual([o["keys"] for o in p["options"]][:2], [["Enter"], ["Down", "Enter"]])
        self.assertEqual(tdroid_agent.classify_screen_state(text, "agy"), "waiting")

    def test_model_menu(self):
        p = tdroid_agent.parse_prompt(agy_fixture("model.txt"), "agy")
        self.assertEqual(p["question"], "Switch Model")
        sel = [o for o in p["options"] if o["selected"]]
        self.assertEqual([o["label"] for o in sel], ["Gemini 3.8 Flash — (current)"])
        self.assertFalse(any("Effort" in o["label"] for o in p["options"]))  # the effort slider isn't an option
        self.assertEqual(sel[0]["keys"], ["Enter"])

    def test_closed_menu_left_above_the_input_box(self):
        """agy draws inline: after /model, the closed menu stays in its output, above the input box."""
        rule = "─" * 110
        text = agy_fixture("model.txt") + "\n> /model\n  └ Model set to Gemini 4 Neon (Medium)\n\n" + \
            rule + "\n>\n" + rule + "\n? for shortcuts\n"
        self.assertIsNone(tdroid_agent.parse_prompt(text, "agy"))
        self.assertEqual(tdroid_agent.classify_screen_state(text, "agy"), "idle")

    def test_slash_list_while_typing_is_not_a_menu(self):
        text = agy_fixture("slash.txt")
        self.assertIsNone(tdroid_agent.parse_prompt(text, "agy"))
        self.assertEqual(tdroid_agent.classify_screen_state(text, "agy"), "idle")

    def test_intro(self):
        intro = tdroid_agent.parse_intro(agy_fixture("intro.txt"), "agy")
        self.assertEqual(intro, {"agent": "Antigravity", "version": "1.5.8",
                                 "details": ["Gemini 3.8 Flash (Low)", "/home/user/project"],  # no account row
                                 "status": ["auto · Gemini 3.8 Flash · low"]})

    def test_queued_and_busy(self):
        text = agy_fixture("queued.txt")
        self.assertEqual(tdroid_agent.agy_pending(text.split("\n"))[1], ["QUEUED then say bye"])
        self.assertEqual(tdroid_agent.parse_status(text, "agy"), "Running command...")
        self.assertEqual(tdroid_agent.classify_screen_state(text, "agy"), "working")
        self.assertEqual(tdroid_agent.agy_pending(agy_fixture("intro.txt").split("\n"))[1], [])

    def test_reply_ids_are_unique(self):
        """thinking + text + 2 calls: the text block and the calls get different ids (the app upserts by id)."""
        with open(self.path, "w") as f:
            f.write(agy_step(1, "PLANNER_RESPONSE", thinking="hmm", content="Looking.", tool_calls=[
                {"name": "run_command", "args": {"CommandLine": "ls"}}, {"name": "read_file", "args": {"Path": "/b"}}]))
        msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(50)
        ids = [m["uuid"] for m in msgs]
        self.assertEqual(len(ids), len(set(ids)), ids)

    def test_opened_mid_command(self):
        """A pane opened while a command runs gets the result when it arrives."""
        with open(self.path, "w") as f:
            f.write(agy_step(0, "USER_INPUT", "USER_EXPLICIT", content="<USER_REQUEST>\nrun it\n</USER_REQUEST>"))
            f.write(agy_step(1, "PLANNER_RESPONSE", tool_calls=[{"name": "run_command", "args": {"CommandLine": "make"}}]))
        n = tdroid_agent.normalizer_for(self.path)
        msgs, off = n.read_tail(50)
        with open(self.path, "a") as f:
            f.write(agy_step(2, "GENERIC", content="Command exited with code 0."))
        _, tools, _ = n.read_forward_from(off)
        self.assertEqual([t["tool"]["output"] for t in tools], ["Command exited with code 0."])

    def test_call_cancelled_by_your_next_message(self):
        """Esc on an approval: agy writes no result step. Your next message ends the wait: the card is
        a cancelled error, input kept; a call that did get its result stays as it was."""
        with open(self.path, "w") as f:
            f.write(agy_step(16, "USER_INPUT", "USER_EXPLICIT", content="<USER_REQUEST>\ntouch a, b\n</USER_REQUEST>"))
            f.write(agy_step(17, "PLANNER_RESPONSE", tool_calls=[
                {"name": "run_command", "args": {"CommandLine": "touch a"}},
                {"name": "run_command", "args": {"CommandLine": "touch b", "WaitMsBeforeAsync": 5000}}]))
            f.write(agy_step(18, "GENERIC", content="Command exited with code 0."))
        n = tdroid_agent.normalizer_for(self.path)
        msgs, off = n.read_tail(50)
        self.assertEqual([m["tool"]["output"] for m in msgs[1:]], ["Command exited with code 0.", None])
        with open(self.path, "a") as f:
            f.write(agy_step(20, "USER_INPUT", "USER_EXPLICIT", content="<USER_REQUEST>\nnext\n</USER_REQUEST>"))
        new, tools, _ = n.read_forward_from(off)
        self.assertEqual([m["text"] for m in new], ["next"])
        self.assertEqual([(t["uuid"], t["tool"]["error"], t["tool"]["output"][:9]) for t in tools],
                         [(msgs[2]["uuid"], True, "Cancelled")])
        self.assertIn("touch b", tools[0]["tool"]["input"])
        msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(50)  # the same when read whole
        self.assertEqual([(m["tool"] or {}).get("error") for m in msgs], [None, False, True, None])

    def test_background_command(self):
        """A command agy sent to the background (its result step RUNNING) stays running until the
        SYSTEM_MESSAGE from its task (sender=<task id>) reports; agy's other notes are still skipped."""
        task = AGY_CONV + "/task-23"
        with open(self.path, "w") as f:
            f.write(agy_step(22, "PLANNER_RESPONSE", tool_calls=[{"name": "run_command", "args": {
                "CommandLine": "sleep 40; echo SLEPT", "WaitMsBeforeAsync": 5000}}]))
            f.write(agy_step(23, "GENERIC", status="RUNNING", content=(
                f"Created At: x\nTool is running as a background task with task id: {task}\nTask Description: "
                f"sleep 40; echo SLEPT\nTask logs are available at: file:///home/u/.gemini/x/{task}.log")))
            f.write(agy_step(24, "PLANNER_RESPONSE", content="Running it in the background."))
        n = tdroid_agent.normalizer_for(self.path)
        msgs, off = n.read_tail(50)
        self.assertEqual([(m["kind"], (m["tool"] or {}).get("output")) for m in msgs],
                         [("tool", None), ("text", None)])
        note = "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n<SYSTEM_MESSAGE>\n" \
               "[Message] timestamp=2026-11-30T18:42:17Z sender={} priority=normal\n{}\n</SYSTEM_MESSAGE>"
        with open(self.path, "a") as f:
            f.write(agy_step(25, "USER_INPUT", "USER_EXPLICIT", content="<USER_REQUEST>\nmeanwhile\n</USER_REQUEST>"))
            f.write(agy_step(26, "SYSTEM_MESSAGE", "SYSTEM", content=note.format(AGY_CONV + "/task-9", "other")))
            f.write(agy_step(27, "SYSTEM_MESSAGE", "SYSTEM", content=note.format(task, "Task finished.\r\nSLEPT\r")))  # \r from the task output
            f.write(agy_step(28, "PLANNER_RESPONSE", content="done"))
        new, tools, _ = n.read_forward_from(off)
        self.assertEqual([m["text"] for m in new], ["meanwhile", "done"])  # not cancelled by your message
        self.assertEqual([(t["uuid"], t["tool"]["output"], t["tool"]["error"]) for t in tools],
                         [(msgs[0]["uuid"], "Task finished.\nSLEPT", False)])

    def test_empty_result_keeps_the_pairing(self):
        with open(self.path, "w") as f:
            f.write(agy_step(1, "PLANNER_RESPONSE", tool_calls=[{"name": "run_command", "args": {"CommandLine": "touch a"}},
                                                               {"name": "run_command", "args": {"CommandLine": "cat b"}}]))
            f.write(agy_step(2, "GENERIC", content=""))
            f.write(agy_step(3, "GENERIC", content="contents of b"))
        msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(50)
        self.assertEqual([(m["tool"]["summary"], m["tool"]["output"]) for m in msgs], [("touch a", ""), ("cat b", "contents of b")])

    def test_image_numbering_and_symlinks(self):
        import base64
        up = os.path.join(self.data, "brain", AGY_CONV, ".user_uploaded")
        os.makedirs(up)
        with open(os.path.join(up, "a.png"), "wb") as f:
            f.write(b"PNG a")
        secret = os.path.join(self.dir, "secret.txt")
        with open(secret, "w") as f:
            f.write("host file")
        os.symlink(secret, os.path.join(up, "evil.png"))
        with open(self.path, "w") as f:  # spaced JSON, an entry without a uri, a non-image
            f.write(json.dumps({"step_index": 4, "type": "USER_INPUT", "content": "<USER_REQUEST>\nx\n</USER_REQUEST>",
                                "media": [{"mime_type": "image/png"}, {"mime_type": "text/plain", "uri": "/n.txt"},
                                          {"mime_type": "image/png", "uri": "/x/a.png"},
                                          {"mime_type": "image/png", "uri": "/x/evil.png"}]}) + "\n")
        msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(50)
        self.assertEqual(msgs[0]["images"], ["s4:1", "s4:2"])
        self.assertEqual(tdroid_agent.image_from_transcript(self.path, "s4:1"), (base64.b64encode(b"PNG a").decode(), "image/png"))
        with self.assertRaises(OSError):  # a symlink in .user_uploaded is refused, not followed
            tdroid_agent.image_from_transcript(self.path, "s4:2")

    def test_cursor_below_a_wrapped_option(self):
        rows = agy_fixture("approval.txt").split("\n")
        i = next(k for k, l in enumerate(rows) if l.startswith("> 1."))
        j = next(k for k, l in enumerate(rows) if l.startswith("  4."))
        rows[i], rows[j] = "  " + rows[i][2:], "> " + rows[j][2:]
        p = tdroid_agent.parse_prompt("\n".join(rows), "agy")
        self.assertEqual(([o["key"] for o in p["options"]], p["options"][3]["selected"]), (["1", "2", "3", "4"], True))
        self.assertEqual(p["options"][0]["keys"], ["Up", "Up", "Up", "Enter"])

    def test_cursor_on_a_row_that_is_not_an_item(self):
        self.assertIsNone(tdroid_agent.parse_agy_menu(["> ◂ x", "  b", "  c", "  ↑/↓ Navigate · enter Select"]))

    def test_closed_menu_above_a_wrapped_draft(self):
        rule = "─" * 110
        text = agy_fixture("model.txt") + "\n" + rule + "\n> a long draft that wraps\n  onto a second row\n" + rule + "\n"
        self.assertIsNone(tdroid_agent.parse_prompt(text, "agy"))

    def test_agy_screens_mean_nothing_in_other_panes(self):
        """A shell or another agent showing agy's text gets no menu card and no busy state."""
        approval, queued = agy_fixture("approval.txt"), agy_fixture("queued.txt")
        self.assertIsNone(tdroid_agent.parse_prompt(approval))
        for harness in ("claude", "pi", "codex"):
            self.assertNotEqual(tdroid_agent.classify_screen_state(approval, harness), "waiting")
        self.assertIsNone(tdroid_agent.parse_status(queued))
        self.assertEqual(tdroid_agent.classify_screen_state(queued, "pi"), "idle")

    def test_intro_beside_the_logo(self):
        """A wide pane draws agy's logo beside its text: only the text column is read."""
        screen = ("    ▄▀▀▄          Antigravity CLI 1.5.8\n"
                  "   ▀▀▀▀▀▀         user@example.com (Google AI Pro)\n"
                  "  ▀▀▀▀▀▀▀▀        Gemini 4 Neon (Medium)\n"
                  " ▄▀▀    ▀▀▄       ~\n"
                  "▄▀▀      ▀▀▄\n\n" + "─" * 60 + "\n>\n" + "─" * 60 + "\n"
                  "? for shortcuts                       auto · Gemini 4 Neon · medium\n")
        intro = tdroid_agent.parse_intro(screen, "agy")
        self.assertEqual((intro["details"], intro["status"]), (["Gemini 4 Neon (Medium)", "~"], ["auto · Gemini 4 Neon · medium"]))

    def test_account_row_hidden_by_position(self):
        rows = agy_fixture("intro.txt").split("\n")
        i = next(k for k, l in enumerate(rows) if "Antigravity CLI" in l)
        rows[i + 1] = "  Signed in (Google AI Pro)"  # no "@" on it
        self.assertEqual(tdroid_agent.parse_intro("\n".join(rows), "agy")["details"], ["Gemini 3.8 Flash (Low)", "/home/user/project"])

    def test_no_lock_no_conversation(self):
        """A fresh agy (no lock) gets no conversation, not the last one in its folder."""
        with open(self.path, "w") as f:
            f.write(agy_step(0, "USER_INPUT", "USER_EXPLICIT", content="<USER_REQUEST>\nhi\n</USER_REQUEST>"))
        info = tdroid_agent.find_agy_session(os.getpid())
        self.assertEqual((info["transcript"], info["sessionId"], info.get("_exact")), (False, None, None))
        with open(os.path.join(self.data, "presence", AGY_CONV + ".lock"), "w"):
            self.assertTrue(tdroid_agent.find_agy_session(os.getpid())["_exact"])

    def test_transcript_rewritten_shorter_reloads(self):
        with open(self.path, "w") as f:
            f.write(agy_step(0, "USER_INPUT", "USER_EXPLICIT", content="<USER_REQUEST>\none\n</USER_REQUEST>"))
            f.write(agy_step(1, "PLANNER_RESPONSE", content="a long reply " * 20))
        n = tdroid_agent.normalizer_for(self.path)
        _, off = n.read_tail(50)
        with open(self.path, "w") as f:  # compacted
            f.write(agy_step(0, "USER_INPUT", "USER_EXPLICIT", content="<USER_REQUEST>\none\n</USER_REQUEST>"))
        n.read_forward_from(off)
        self.assertTrue(n.branched)

    def test_live_block(self):
        rows = tdroid_agent.agy_live_block(agy_fixture("streaming.txt"),
                                           "Write 25 short numbered lines about mountains, plain text, no tools.").split("\n")
        self.assertEqual((rows[0].strip()[:12], rows[-1], len(rows)), ("1. Mountains", "  17.", 17))
        self.assertIsNone(tdroid_agent.agy_live_block(agy_fixture("intro.txt"), "x"))  # not busy

    def ask(self, i, text, t, **kw):
        return agy_step(i, "USER_INPUT", "USER_EXPLICIT", content=f"<USER_REQUEST>\n{text}\n</USER_REQUEST>", created_at=t, **kw)

    def test_rewind(self):
        """/rewind: agy appends the new branch reusing step indexes (… 5, 2, 3). Only the current branch
        shows, ids stay unique, the follower reloads, paging stays on the branch."""
        t1, t2 = "2026-11-30T14:00:00Z", "2026-11-30T14:08:35Z"
        with open(self.path, "w") as f:
            f.write(self.ask(0, "one", t1))
            f.write(agy_step(1, "PLANNER_RESPONSE", content="r1", created_at=t1))
            f.write(self.ask(2, "abandoned", t1))
            f.write(agy_step(3, "PLANNER_RESPONSE", tool_calls=[{"name": "run_command", "args": {"CommandLine": "ls"}}], created_at=t1))
            f.write(agy_step(4, "GENERIC", content="Command exited with code 0.", created_at=t1))
            f.write(agy_step(5, "PLANNER_RESPONSE", content="DONE", created_at=t1))
        n = tdroid_agent.normalizer_for(self.path)
        old, off = n.read_tail(50)
        with open(self.path, "a") as f:
            f.write(self.ask(2, "instead", t2))
            f.write(agy_step(3, "PLANNER_RESPONSE", content="r3", created_at=t2))
        n.read_forward_from(off)
        self.assertTrue(n.branched)
        msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(50)
        self.assertEqual([m["text"] for m in msgs], ["one", "r1", "instead", "r3"])
        self.assertEqual((msgs[2]["uuid"], old[2]["uuid"]), ("s2.20261130140835", "s2.20261130140000"))
        ids = [m["uuid"] for m in old + msgs]
        self.assertEqual(len(set(ids)), len(ids) - 2, ids)  # only "one" and "r1" are in both
        self.assertEqual([m["text"] for m in n.read_before(msgs[3]["uuid"], 5)[0]], ["one", "r1", "instead"])

    def test_step_written_late_is_not_a_rewind(self):
        """Only a message starts a branch: a result step written after a later message stays put."""
        t = "2026-11-30T14:00:00Z"
        with open(self.path, "w") as f:
            f.write(self.ask(0, "go", t))
            f.write(agy_step(1, "PLANNER_RESPONSE", tool_calls=[{"name": "run_command", "args": {"CommandLine": "make"}}], created_at=t))
        n = tdroid_agent.normalizer_for(self.path)
        _, off = n.read_tail(50)
        with open(self.path, "a") as f:
            f.write(self.ask(3, "meanwhile", t))
            f.write(agy_step(2, "GENERIC", content="Command exited with code 0.", created_at=t))
            f.write(agy_step(4, "PLANNER_RESPONSE", content="ok", created_at=t))
        n.read_forward_from(off)
        self.assertFalse(n.branched)
        msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(50)
        self.assertEqual([m["text"] or m["tool"]["summary"] for m in msgs], ["go", "make", "meanwhile", "ok"])

    def test_rewind_beyond_the_tail_window(self):
        with open(self.path, "w") as f:
            for i in range(60):
                f.write(self.ask(2 * i, f"q{i}", "2026-11-30T14:00:00Z"))
                f.write(agy_step(2 * i + 1, "PLANNER_RESPONSE", content=f"r{i} " + "x" * 2000, created_at="2026-11-30T14:00:00Z"))
        n = tdroid_agent.normalizer_for(self.path)
        _, off = n.read_tail(50)
        with open(self.path, "a") as f:
            f.write(self.ask(2, "instead", "2026-11-30T15:00:00Z"))
        n.read_forward_from(off)
        self.assertTrue(n.branched)
        n = tdroid_agent.normalizer_for(self.path)
        msgs, _ = n.read_tail(50)
        self.assertEqual(([m["text"] for m in msgs], n.tail_more), (["instead"], True))
        self.assertEqual([m["text"][:2] for m in n.read_before(msgs[0]["uuid"], 50)[0]], ["q0", "r0"])

    def test_image_after_rewind(self):
        """Each branch's step 3 serves its own image; an id without the time part, the newest."""
        up = os.path.join(self.data, "brain", AGY_CONV, ".user_uploaded")
        os.makedirs(up)
        for name in ("old.png", "new.png"):
            with open(os.path.join(up, name), "wb") as f:
                f.write(name.encode())
        with open(self.path, "w") as f:
            f.write(self.ask(3, "look", "2026-11-30T14:00:00Z", media=[{"mime_type": "image/png", "uri": "/x/old.png"}]))
            f.write(agy_step(4, "PLANNER_RESPONSE", content="red", created_at="2026-11-30T14:00:01Z"))
            f.write(self.ask(3, "look again", "2026-11-30T14:05:00Z", media=[{"mime_type": "image/png", "uri": "/x/new.png"}]))
        import base64
        msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(50)
        self.assertEqual([m["images"] for m in msgs], [["s3.20261130140500:1"]])
        got = lambda i: base64.b64decode(tdroid_agent.image_from_transcript(self.path, i)[0])
        self.assertEqual((got("s3.20261130140500:1"), got("s3.20261130140000:1"), got("s3:1")), (b"new.png", b"old.png", b"new.png"))

    def test_rewind_picker(self):
        """Each message over its "(5m ago)" row (its description) and a blank row; "(current)" last; the page
        position isn't an option."""
        text = agy_fixture("rewind.txt")
        p = tdroid_agent.parse_prompt(text, "agy")
        self.assertEqual((p["question"], p["detail"]), ("Rewind Conversation", "[8-12 of 12 items]"))
        self.assertEqual([(o["label"], o.get("description")) for o in p["options"]][::4],
                         [("Then reply with the single word QUEUEDONE", "(9m ago)"), ("(current)", None)])
        self.assertEqual(([o["selected"] for o in p["options"]], p["options"][0]["keys"]),
                         ([False] * 4 + [True], ["Up"] * 4 + ["Enter"]))
        self.assertEqual(tdroid_agent.classify_screen_state(text, "agy"), "waiting")
        rows = text.split("\n")  # the cursor on a message
        i, j = rows.index("> (current)"), next(k for k, r in enumerate(rows) if r.startswith("  Run 30 separate"))
        rows[i], rows[j] = "  (current)", "> " + rows[j][2:]
        p = tdroid_agent.parse_prompt("\n".join(rows), "agy")
        self.assertEqual([o["selected"] for o in p["options"]], [False] * 3 + [True, False])
        self.assertEqual((p["options"][3]["description"], p["options"][4]["keys"]), ("(5m ago)", ["Down", "Enter"]))

    def test_rewind_chat_only_picker(self):
        """agy 1.6.1's Esc Esc picker has a subtitle under its title, a blank row above the list: the title is
        the question (it read the subtitle as the question and the title as the detail)."""
        p = tdroid_agent.parse_prompt(agy_fixture("rewind-chat-1.6.1.txt"), "agy")
        self.assertEqual((p["question"], p["detail"]),
                         ("Rewind Conversation (chat only)", "Workspace and artifact files are left untouched."))
        self.assertEqual([o["label"] for o in p["options"]][::4], ["Reply with just the word apple.", "(current)"])
        # a question right on its list is still the question
        p = tdroid_agent.parse_prompt(agy_fixture("approval.txt"), "agy")
        self.assertEqual(p["question"], "Run this command?")

    def test_tool_cards(self):
        """write_file / edit_file are Write / Edit cards by path; run_command's CommandLine becomes command
        (not both); a non-zero exit code is an error (agy has no error status for it)."""
        with open(self.path, "w") as f:
            f.write(agy_step(1, "PLANNER_RESPONSE", tool_calls=[
                {"name": "write_file", "args": {"Content": "alpha\n", "Overwrite": True, "Path": "/w/notes.txt"}},
                {"name": "edit_file", "args": {"Path": "/w/notes.txt", "Replacement": "be", "Target": "alpha"}},
                {"name": "run_command", "args": {"CommandLine": "ls /nope", "toolSummary": "List"}},
                {"name": "run_command", "args": {"CommandLine": "true"}}]))
            f.write(agy_step(2, "GENERIC", content="Created file."))
            f.write(agy_step(3, "GENERIC", content="Made 1 replacement"))
            f.write(agy_step(4, "GENERIC", content="Created At: x\nCommand exited with code 2.\n\nCommand output:\nls: no\r\n"))
            f.write(agy_step(5, "GENERIC", content="Command exited with code 0.\n\nCommand output:\nCommand exited with code 2."))
        msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(50)
        self.assertEqual([(m["tool"]["name"], m["tool"]["summary"], m["tool"]["error"]) for m in msgs],
                         [("Write", "/w/notes.txt", False), ("Edit", "/w/notes.txt", False),
                          ("Bash", "ls /nope", True), ("Bash", "true", False)])
        self.assertEqual(list(json.loads(msgs[2]["tool"]["input"])), ["command", "toolSummary"])

    def test_footer_model_and_effort(self):
        """agy writes a model change into the transcript only with your next message: the session
        event follows its screen's footer instead, once seen."""
        f = tdroid_agent.agy_footer
        self.assertEqual(f(agy_fixture("intro.txt").split("\n")), ("Gemini 3.8 Flash", "low"))
        self.assertEqual(f(agy_fixture("approval.txt").split("\n")), ("Gemini 3.8 Flash", "low"))  # no mode in a menu
        self.assertEqual(f(["x", "? for shortcuts      plan · Gemini 4 Neon · medium", ""]), ("Gemini 4 Neon", "medium"))
        self.assertEqual(f(["   auto · Claude Opus 5.5"]), ("Claude Opus 5.5", None))
        # a hyphenated mode, and segments after the effort (a background task count)
        self.assertEqual(f(["  accept-edits · Gemini 4 Neon · medium · 1 task(s) running"]), ("Gemini 4 Neon", "medium"))
        for row in ("user@host:~/w$", "? for shortcuts", "  auto · Gemini 4 Ne…", "  a · b · c", "Signing in..."):
            self.assertIsNone(f([row]), row)
        with open(self.path, "w") as fh:
            fh.write(agy_step(0, "USER_INPUT", "USER_EXPLICIT", content=(
                "<USER_REQUEST>\nhi\n</USER_REQUEST>\nThe user changed setting `Model Selection` from None to "
                "Gemini 4 Neon (High). No need")))
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        srv._open_pane = "%1"
        srv._transcript_norm = tdroid_agent.normalizer_for(self.path)
        srv._transcript_norm.read_tail(50)
        srv._emit_session()
        srv._emit_session({"text": "\x1b[33mauto\x1b[2m\x1b[39m · Gemini 4 Neon · medium\n"})
        srv._emit_session({"text": "user@host:~$ \n"})  # agy exited: the last footer stands
        srv._transcript_norm = tdroid_agent.normalizer_for(self.path)  # reloaded (a rewind): the footer still wins
        srv._transcript_norm.read_tail(50)
        srv._emit_session()
        self.assertEqual([(e["model"], e["effort"]) for e in out.events("session")],
                         [("Gemini 4 Neon", "high"), ("Gemini 4 Neon", "medium")])

    def test_footer_before_the_transcript(self):
        """A fresh agy (no conversation yet) and the pane after /clear, which the app opens again
        having forgotten the model: the footer is sent on each open."""
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        srv._panes_cache = [{"id": "%1", "claude": {"harness": "agy", "transcript": False, "sessionId": None}}]
        snap = {"text": "\x1b[33mauto\x1b[39m · Gemini 4 Neon · medium\n"}
        with mock.patch.object(tdroid_agent, "zoom_for_view", return_value=None), \
                mock.patch.object(tdroid_agent, "snapshot_pane", return_value=snap), \
                mock.patch.object(srv, "_emit_screen", side_effect=lambda pane, s: s):
            for i in (1, 2):
                srv._handle_request(json.dumps({"id": i, "op": "open", "pane": "%1"}))
        self.assertEqual([(e["model"], e["effort"]) for e in out.events("session")], [("Gemini 4 Neon", "medium")] * 2)
        srv._panes_cache[0]["claude"]["harness"] = "pi"  # not agy: its screen's footer means nothing
        srv._open_pane, srv._session_sent, srv._agy_footer = "%1", None, None
        srv._emit_session(snap)
        self.assertEqual(len(out.events("session")), 2)


class TestPaneAgent(unittest.TestCase):
    """The shallowest agent process is the pane's: an agent's own tools don't change it."""

    def test_versioned_claude_binary_counts_as_claude(self):
        """An sbx sandbox starts Claude by its versioned path, so its comm is "2.1.346"."""
        def fake_open(path, *a, **k):
            return io.StringIO({"/proc/7/comm": "2.1.346\n", "/proc/8/comm": "1.2.3\n"}[path])
        exe = {"/proc/7/exe": "/home/u/.local/share/claude/versions/2.1.346", "/proc/8/exe": "/usr/bin/tool"}
        with mock.patch("builtins.open", fake_open), mock.patch("os.readlink", lambda p: exe[p]):
            self.assertEqual(tdroid_agent.get_proc_name(7), "claude")
            self.assertEqual(tdroid_agent.get_proc_name(8), "1.2.3")  # a version-named binary that isn't Claude

    def test_shallowest_agent_wins(self):
        children = {1: [2], 2: [3], 3: [4]}  # bash → antigravity → bash → claude
        names = {1: "bash", 2: "antigravity", 3: "bash", 4: "claude"}
        self.assertEqual(tdroid_agent.find_agent_process(1, (children, names)), (2, "antigravity"))
        names = {1: "bash", 2: "pi", 3: "bash", 4: "codex"}
        self.assertEqual(tdroid_agent.find_agent_process(1, (children, names)), (2, "pi"))
        self.assertEqual(tdroid_agent.find_named_process(1, "codex", (children, names)), 4)
        self.assertEqual(tdroid_agent.find_agent_process(1, ({}, {1: "bash"})), (None, None))


class TestRewind(unittest.TestCase):
    """Claude /rewind or an edited message: the old branch stays in the file but leaves the chat."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "s.jsonl")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def line(self, uuid, parent, role, text):
        content = text if role == "user" else [{"type": "text", "text": text}]
        return json.dumps({"type": role, "uuid": uuid, "parentUuid": parent, "timestamp": "2026-11-01T00:00:00Z",
                           "message": {"role": role, "content": content}}) + "\n"

    def test_tail_and_follow(self):
        with open(self.path, "w") as f:
            f.write(self.line("u1", None, "user", "first"))
            f.write(self.line("a1", "u1", "assistant", "one"))
            f.write(self.line("u2", "a1", "user", "abandoned"))
            f.write(self.line("a2", "u2", "assistant", "two"))
        norm = tdroid_agent.normalizer_for(self.path)
        msgs, off = norm.read_tail(50)
        self.assertEqual([m["text"] for m in msgs], ["first", "one", "abandoned", "two"])
        self.assertFalse(norm.branched)
        with open(self.path, "a") as f:  # the rewind: a new prompt continues from a1
            f.write(self.line("u3", "a1", "user", "instead"))
        norm.read_forward_from(off)
        self.assertTrue(norm.branched)
        msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(50)
        self.assertEqual([m["text"] for m in msgs], ["first", "one", "instead"])

    def test_read_before_current_branch_only(self):
        with open(self.path, "w") as f:
            f.write(self.line("u1", None, "user", "first"))
            f.write(self.line("a1", "u1", "assistant", "one"))
            f.write(self.line("u2", "a1", "user", "abandoned"))
            f.write(self.line("a2", "u2", "assistant", "two"))
            f.write(self.line("u3", "a1", "user", "instead"))
            f.write(self.line("a3", "u3", "assistant", "three"))
        norm = tdroid_agent.normalizer_for(self.path)
        msgs, more = norm.read_before("a3", 2)
        self.assertEqual(([m["text"] for m in msgs], more), (["one", "instead"], True))
        msgs, more = norm.read_before("u3", 5)
        self.assertEqual(([m["text"] for m in msgs], more), (["first", "one"], False))

    def test_rewind_beyond_the_tail_window(self):
        """A rewind to a message more than 50 back: its parent is outside what read_tail() saw."""
        with open(self.path, "w") as f:
            prev = None
            for i in range(60):  # big enough that read_tail stops well short of the start
                f.write(self.line(f"u{i}", prev, "user", f"q{i}"))
                f.write(self.line(f"a{i}", f"u{i}", "assistant", f"r{i} " + "x" * 2000))
                prev = f"a{i}"
        norm = tdroid_agent.normalizer_for(self.path)
        msgs, off = norm.read_tail(50)
        self.assertNotIn("a0", norm._parents)  # outside the window
        with open(self.path, "a") as f:  # normal flow first: not a rewind
            f.write(self.line("u60", "a59", "user", "q60"))
            f.write(self.line("a60", "u60", "assistant", "r60"))
            # a subagent's prompt hangs off its own chain: not a rewind either
            f.write(json.dumps({"type": "user", "uuid": "s1", "parentUuid": "a3", "isSidechain": True,
                                "message": {"role": "user", "content": "sub"}}) + "\n")
        _, _, off = norm.read_forward_from(off)
        self.assertFalse(norm.branched)
        with open(self.path, "a") as f:
            f.write(self.line("u61", "a0", "user", "instead"))
        norm.read_forward_from(off)
        self.assertTrue(norm.branched)
        msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(50)
        self.assertEqual([m["text"] for m in msgs][-1], "instead")
        self.assertNotIn("r59", [m["text"][:3] for m in msgs])

    def test_tool_result_siblings_are_not_a_rewind(self):
        """Parallel tool results point at their tool call, not the previous line: not a rewind."""
        with open(self.path, "w") as f:
            f.write(self.line("u1", None, "user", "go"))
            for uid, parent, tid in (("t1", "u1", "x1"), ("t2", "t1", "x2")):
                f.write(json.dumps({"type": "assistant", "uuid": uid, "parentUuid": parent, "message": {
                    "role": "assistant", "content": [{"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": tid}}]}}) + "\n")
            for uid, parent, tid in (("r1", "t1", "x1"), ("r2", "t2", "x2")):
                f.write(json.dumps({"type": "user", "uuid": uid, "parentUuid": parent, "message": {
                    "role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}}) + "\n")
            f.write(self.line("a1", "r2", "assistant", "done"))
        norm = tdroid_agent.normalizer_for(self.path)
        msgs, _ = norm.read_tail(50)
        self.assertEqual([m["kind"] for m in msgs], ["text", "tool", "tool", "text"])
        self.assertEqual([m["tool"]["output"] for m in msgs if m["kind"] == "tool"], ["ok", "ok"])
        self.assertFalse(norm.branched)

    def parallel(self, *results):
        """u0, a0, u1, then one reply (message id m1): a text, three calls; their results in the order given,
        the reply hanging off the last."""
        out = [self.line("u0", None, "user", "before"), self.line("a0", "u0", "assistant", "ok"),
               self.line("u1", "a0", "user", "go")]
        blocks = [("m", "u1", {"type": "text", "text": "looking"})] + [
            (f"t{i}", "m" if i == 1 else f"t{i - 1}", {"type": "tool_use", "id": f"x{i}", "name": "Bash", "input": {"command": f"c{i}"}})
            for i in (1, 2, 3)]
        for uid, parent, block in blocks:
            out.append(json.dumps({"type": "assistant", "uuid": uid, "parentUuid": parent,
                                   "message": {"id": "m1", "role": "assistant", "content": [block]}}) + "\n")
        for i in results:
            out.append(json.dumps({"type": "user", "uuid": f"r{i}", "parentUuid": f"t{i}", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": f"x{i}", "content": f"out{i}"}]}}) + "\n")
        return out + [self.line("a1", f"r{results[-1]}", "assistant", "done")]

    def shown(self, msgs):
        return [m["text"] or (m["tool"]["summary"], m["tool"]["output"]) for m in msgs]

    def test_parallel_results_out_of_order_keep_their_cards(self):
        """The reply hangs off the result written last, whichever call that was: the calls after that one
        aren't its ancestors (121 of 14,801 cards were missing)."""
        cards = [("c1", "out1"), ("c2", "out2"), ("c3", "out3")]
        for order in ((3, 2, 1), (1, 3, 2), (2, 3, 1), (1, 2, 3)):
            with self.subTest(order=order):
                lines = self.parallel(*order)
                with open(self.path, "w") as f:
                    f.writelines(lines[:4])
                norm = tdroid_agent.normalizer_for(self.path)
                live, off = norm.read_tail(50)
                with open(self.path, "a") as f:
                    f.writelines(lines[4:])
                new, _, _ = norm.read_forward_from(off)
                self.assertFalse(norm.branched)
                want = ["before", "ok", "go", "looking"] + cards + ["done"]
                self.assertEqual(self.shown(live + new), want)
                self.assertEqual(self.shown(tdroid_agent.normalizer_for(self.path).read_tail(50)[0]), want)
                msgs, more = tdroid_agent.normalizer_for(self.path).read_before("a1", 3)
                self.assertEqual((self.shown(msgs), more), (cards, True))
                msgs, more = tdroid_agent.normalizer_for(self.path).read_before("x3", 2)
                self.assertEqual((self.shown(msgs), more), (cards[:2], True))

    def test_rewind_before_parallel_calls_hides_them_all(self):
        with open(self.path, "w") as f:
            f.writelines(self.parallel(3, 2, 1))
        norm = tdroid_agent.normalizer_for(self.path)
        norm.read_tail(50)
        self.assertEqual(norm.rewind_to("go"), "go")  # seen on screen, nothing written yet
        self.assertEqual(self.shown(norm.read_tail(50)[0]), ["before", "ok"])
        with open(self.path, "a") as f:
            f.write(self.line("u2", "a0", "user", "instead"))
        self.assertEqual(self.shown(tdroid_agent.normalizer_for(self.path).read_tail(50)[0]), ["before", "ok", "instead"])
        self.assertEqual(self.shown(tdroid_agent.normalizer_for(self.path).read_before("u2", 50)[0]), ["before", "ok"])

    def test_parallel_calls_across_the_window_start(self):
        """Paging through a long file, wherever a window starts inside a message, shows every card once."""
        with open(self.path, "w") as f:
            prev = None
            for n in range(60):
                calls = [(f"t{n}.{i}", f"x{n}.{i}") for i in range(3)]
                f.write(self.line(f"u{n}", prev, "user", f"q{n} " + "y" * 700))
                prev = f"u{n}"
                for uid, tid in calls:
                    f.write(json.dumps({"type": "assistant", "uuid": uid, "parentUuid": prev, "message": {"id": f"m{n}", "content": [
                        {"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": tid + " " + "x" * 900}}]}}) + "\n")
                    prev = uid
                for uid, tid in reversed(calls):
                    f.write(json.dumps({"type": "user", "uuid": "r" + uid, "parentUuid": uid, "message": {"content": [
                        {"type": "tool_result", "tool_use_id": tid, "content": "z" * 900}]}}) + "\n")
                prev = f"rt{n}.0"
        for page in (1, 7, 50):
            msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(page)
            more = True
            while more:
                older, more = tdroid_agent.normalizer_for(self.path).read_before(msgs[0]["uuid"], page)
                msgs = older + msgs
            self.assertEqual([m["uuid"] for m in msgs],
                             [u for n in range(60) for u in (f"u{n}", f"x{n}.0", f"x{n}.1", f"x{n}.2")])

    def test_replaced_file_reloads(self):
        """Another file moved over it, no shorter: read from the old offset, its messages were lost."""
        self.write_four()
        norm = tdroid_agent.normalizer_for(self.path)
        _, off = norm.read_tail(50)
        norm.read_forward_from(off)
        self.assertFalse(norm.branched)
        with open(self.path + ".new", "w") as f:
            f.write(self.line("n1", None, "user", "x" * off))
        os.replace(self.path + ".new", self.path)
        norm.read_forward_from(off)
        self.assertTrue(norm.branched)

    def write_four(self):
        with open(self.path, "w") as f:
            prev = None
            for i, w in enumerate(["ALPHA", "BRAVO", "CHARLIE"]):
                f.write(self.line(f"u{i}", prev, "user", f"Reply with only the word {w}."))
                f.write(self.line(f"a{i}", f"u{i}", "assistant", w))
                prev = f"a{i}"

    def test_rewind_seen_on_screen(self):
        """Claude's rewind writes nothing: the screen says which message it went back to (its text in the
        input line). The branch ends at that message's parent until a newer entry is written."""
        self.write_four()
        norm = tdroid_agent.normalizer_for(self.path)
        _, off = norm.read_tail(50)
        self.assertIsNone(norm.rewind_to("Reply with only the word DELTA."))  # no such message
        self.assertIsNone(norm.rewind_to(""))
        # as Claude wraps it in its input box: spaces don't count
        self.assertEqual(norm.rewind_to("Reply with only the\nword BRAVO."), "Reply with only the word BRAVO.")
        self.assertEqual(norm.head, ("a2", "a0"))
        msgs, _ = norm.read_tail(50)
        self.assertEqual([m["text"] for m in msgs], ["Reply with only the word ALPHA.", "ALPHA"])
        self.assertEqual(norm.rewind_to("Reply with only the word ALPHA."), "Reply with only the word ALPHA.")
        self.assertEqual(norm.head, ("a2", ""))  # the first message: nothing left
        self.assertEqual(norm.read_tail(50)[0], [])
        self.assertIsNone(norm.rewind_to("Reply with only the word CHARLIE."))  # cut away already
        # the next entry: the follower reloads, and the branch is the file's again
        with open(self.path, "a") as f:
            f.write(self.line("u9", None, "user", "Reply with only the word ECHO."))
        norm.read_forward_from(off)
        self.assertTrue(norm.branched)
        fresh = tdroid_agent.normalizer_for(self.path)
        fresh.head = norm.head  # a stale cut (its leaf is no longer the newest entry) is ignored
        self.assertEqual([m["text"] for m in fresh.read_tail(50)[0]], ["Reply with only the word ECHO."])

    def test_rewind_cut_beyond_the_tail_window(self):
        """read_tail() reads back far enough to hold the cut, and read_before() pages under it."""
        with open(self.path, "w") as f:
            prev = None
            for i in range(60):
                f.write(self.line(f"u{i}", prev, "user", f"q{i}"))
                f.write(self.line(f"a{i}", f"u{i}", "assistant", f"r{i} " + "x" * 2000))
                prev = f"a{i}"
        norm = tdroid_agent.normalizer_for(self.path)
        norm.head = ("a59", "a2")
        msgs, _ = norm.read_tail(50)
        self.assertEqual([m["text"][:2] for m in msgs], ["q0", "r0", "q1", "r1", "q2", "r2"])
        msgs, more = norm.read_before("u2", 2)
        self.assertEqual(([m["text"][:2] for m in msgs], more), (["q1", "r1"], True))

    def test_compact_boundary_from_an_older_message_branches(self):
        """Rewind's "Summarize from here" writes a compact_boundary (no parentUuid; logicalParentUuid the
        message before the one summarized from) and the summary: the live chat must drop the summarized
        branch like a reload does. A plain /compact continues from the newest entry: no reload."""
        self.write_four()
        norm = tdroid_agent.normalizer_for(self.path)
        _, off = norm.read_tail(50)

        def boundary(uid, logical):
            return json.dumps({"type": "system", "subtype": "compact_boundary", "uuid": uid, "parentUuid": None,
                               "logicalParentUuid": logical, "isMeta": False, "content": "Conversation compacted"}) + "\n"
        with open(self.path, "a") as f:
            f.write(boundary("b1", "a2"))
        _, _, off = norm.read_forward_from(off)
        self.assertFalse(norm.branched)
        with open(self.path, "a") as f:
            f.write(boundary("b2", "a0"))
            f.write(json.dumps({"type": "user", "uuid": "s1", "parentUuid": "b2", "isCompactSummary": True,
                                "message": {"role": "user", "content": "summary"}}) + "\n")
        norm.read_forward_from(off)
        self.assertTrue(norm.branched)
        msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(50)
        self.assertEqual([m["text"] for m in msgs],
                         ["Reply with only the word ALPHA.", "ALPHA", "Conversation compacted"])


class TestTranscriptNormalization(unittest.TestCase):
    """Test transcript normalization on synthetic JSONL fixtures."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="tdroid-test-transcript-")
        self.addCleanup(shutil.rmtree, self.tmpdir)

    def _write_fixture(self, lines):
        """Write a list of dicts as JSONL, return the path."""
        path = os.path.join(self.tmpdir, "test.jsonl")
        with open(path, "w") as f:
            for obj in lines:
                f.write(json.dumps(obj) + "\n")
        return path

    def test_text_blocks(self):
        """Assistant text blocks produce kind=text messages."""
        path = self._write_fixture([
            {"type": "assistant", "uuid": "a1", "timestamp": "2026-10-30T10:00:00Z",
             "isSidechain": False,
             "message": {"content": [{"type": "text", "text": "Hello world"}]}},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        with open(path) as f:
            all_msgs = []
            for line in f:
                result = norm.normalize_line(line)
                msgs, _ = result
                all_msgs.extend(msgs)

        self.assertEqual(len(all_msgs), 1)
        m = all_msgs[0]
        self.assertEqual(m["uuid"], "a1")
        self.assertEqual(m["role"], "assistant")
        self.assertEqual(m["kind"], "text")
        self.assertEqual(m["text"], "Hello world")
        self.assertFalse(m["sidechain"])

    def test_thinking_blocks(self):
        """Assistant thinking blocks produce kind=thinking messages."""
        path = self._write_fixture([
            {"type": "assistant", "uuid": "a2", "timestamp": "2026-10-30T10:00:00Z",
             "isSidechain": False,
             "message": {"content": [{"type": "thinking", "thinking": "Let me think..."}]}},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        with open(path) as f:
            all_msgs = []
            for line in f:
                result = norm.normalize_line(line)
                msgs, _ = result
                all_msgs.extend(msgs)

        self.assertEqual(len(all_msgs), 1)
        m = all_msgs[0]
        self.assertEqual(m["kind"], "thinking")
        self.assertEqual(m["text"], "Let me think...")

    def test_tool_use_and_result(self):
        """tool_use produces a tool message; tool_result upserts it."""
        path = self._write_fixture([
            {"type": "assistant", "uuid": "a3", "timestamp": "2026-10-30T10:00:00Z",
             "isSidechain": False,
             "message": {"content": [
                 {"type": "tool_use", "id": "tu1", "name": "Bash",
                  "input": {"command": "ls -la", "description": "list files"}},
             ]}},
            {"type": "user", "uuid": "u1", "timestamp": "2026-10-30T10:00:01Z",
             "isSidechain": False,
             "message": {"content": [
                 {"type": "tool_result", "tool_use_id": "tu1",
                  "content": "file1.txt\nfile2.txt", "is_error": False},
             ]}},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        all_msgs = []
        all_updates = []
        with open(path) as f:
            for line in f:
                result = norm.normalize_line(line)
                msgs, updates = result
                all_msgs.extend(msgs)
                all_updates.extend(updates)

        # Should have one tool message
        tool_msgs = [m for m in all_msgs if m["kind"] == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        tm = tool_msgs[0]
        self.assertEqual(tm["uuid"], "tu1")
        self.assertEqual(tm["role"], "tool")
        self.assertEqual(tm["tool"]["name"], "Bash")
        self.assertEqual(tm["tool"]["summary"], "ls -la")
        self.assertIn("command", tm["tool"]["input"])

        # After upsert, output should be set
        self.assertEqual(len(all_updates), 1)
        updated = all_updates[0]
        self.assertEqual(updated["tool"]["output"], "file1.txt\nfile2.txt")
        self.assertFalse(updated["tool"]["error"])

    def test_tool_result_array_content(self):
        """tool_result with array content extracts text blocks."""
        path = self._write_fixture([
            {"type": "assistant", "uuid": "a4", "timestamp": "2026-10-30T10:00:00Z",
             "isSidechain": False,
             "message": {"content": [
                 {"type": "tool_use", "id": "tu2", "name": "Read",
                  "input": {"file_path": "/tmp/test.py"}},
             ]}},
            {"type": "user", "uuid": "u2", "timestamp": "2026-10-30T10:00:01Z",
             "isSidechain": False,
             "message": {"content": [
                 {"type": "tool_result", "tool_use_id": "tu2",
                  "content": [{"type": "text", "text": "line 1"}, {"type": "text", "text": "line 2"}],
                  "is_error": False},
             ]}},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        all_updates = []
        with open(path) as f:
            for line in f:
                result = norm.normalize_line(line)
                _, updates = result
                all_updates.extend(updates)

        self.assertEqual(len(all_updates), 1)
        self.assertEqual(all_updates[0]["tool"]["output"], "line 1\nline 2")

    def test_user_text(self):
        """User text strings produce user messages."""
        path = self._write_fixture([
            {"type": "user", "uuid": "u3", "timestamp": "2026-10-30T10:00:00Z",
             "isSidechain": False,
             "message": {"content": "Hello from user"}},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        all_msgs = []
        with open(path) as f:
            for line in f:
                result = norm.normalize_line(line)
                msgs, _ = result
                all_msgs.extend(msgs)

        self.assertEqual(len(all_msgs), 1)
        self.assertEqual(all_msgs[0]["role"], "user")
        self.assertEqual(all_msgs[0]["text"], "Hello from user")

    def test_compact_and_interrupt_notices(self):
        """/compact's summary and Claude's interrupt markers (as written by Claude Code 2.1.332) become
        small notices, not your bubbles; the newest real message stays `last_user`."""
        def entry(uid, parent, content, **kw):
            return dict({"type": "user", "uuid": uid, "parentUuid": parent, "timestamp": "2026-11-30T10:00:00Z",
                         "isSidechain": False, "message": {"role": "user", "content": content}}, **kw)
        path = self._write_fixture([
            entry("u1", None, "Count to ten"),
            {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "message": {"content": [{"type": "text", "text": "one"}]}},
            entry("u2", "a1", [{"type": "text", "text": "[Request interrupted by user]"}]),
            entry("u3", "u2", "[Request interrupted by user for tool use]"),
            {"type": "system", "subtype": "compact_boundary", "uuid": "b1", "parentUuid": None, "logicalParentUuid": "u3"},
            entry("u4", "b1", "This session is being continued from a previous conversation…",
                  isCompactSummary=True, isVisibleInTranscriptOnly=True),
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        msgs, _ = norm.read_tail(50)
        self.assertEqual([(m["role"], m["kind"], m["text"]) for m in msgs],
                         [("user", "text", "Count to ten"), ("assistant", "text", "one"),
                          ("system", "notice", "Interrupted"), ("system", "notice", "Interrupted"),
                          ("system", "notice", "Conversation compacted")])
        self.assertEqual([(m["uuid"], m["entry"]) for m in msgs[2:]], [("u2", "u2"), ("u3", "u3"), ("u4", "u4")])
        self.assertEqual(norm.last_user, "Count to ten")
        follower = tdroid_agent.TranscriptNormalizer(path)
        self.assertEqual(len(follower.read_forward_from(0)[0]), 5)
        self.assertFalse(follower.branched)  # the summary continues the chain: no reload

    def test_system_injected_filtered(self):
        """System-injected user text is filtered out."""
        path = self._write_fixture([
            {"type": "user", "uuid": "u4", "timestamp": "2026-10-30T10:00:00Z",
             "isSidechain": False,
             "message": {"content": "<system-reminder>Some system text</system-reminder>"}},
            {"type": "user", "uuid": "u5", "timestamp": "2026-10-30T10:00:01Z",
             "isSidechain": False,
             "message": {"content": "<command-name>/clear</command-name>"}},
            {"type": "user", "uuid": "u6", "timestamp": "2026-10-30T10:00:02Z",
             "isSidechain": False,
             "message": {"content": "<local-command-foo>bar</local-command-foo>"}},
            {"type": "user", "uuid": "u7", "timestamp": "2026-10-30T10:00:03Z",
             "isSidechain": False,
             "message": {"content": "Real user message"}},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        all_msgs = []
        with open(path) as f:
            for line in f:
                result = norm.normalize_line(line)
                msgs, _ = result
                all_msgs.extend(msgs)

        self.assertEqual(len(all_msgs), 1)
        self.assertEqual(all_msgs[0]["text"], "Real user message")

    def test_slash_command_shows_as_typed(self):
        """A typed /command is the user's message: its name and arguments, not the tags."""
        path = self._write_fixture([
            {"type": "user", "uuid": "c1", "timestamp": "2026-12-20T21:56:33Z", "isSidechain": False,
             "message": {"content": "<command-message>vibe-code-auditor</command-message>\n<command-name>/vibe-code-auditor</command-name>"}},
            {"type": "user", "uuid": "c2", "timestamp": "2026-12-20T21:56:33Z", "isSidechain": False, "isMeta": True,
             "message": {"content": [{"type": "text", "text": "Base directory for this skill: …"}]}},
            {"type": "user", "uuid": "c3", "timestamp": "2026-12-20T21:57:00Z", "isSidechain": False,
             "message": {"content": [{"type": "text", "text": "<command-message>review</command-message><command-name>/review</command-name><command-args> src/a.py </command-args>"}]}},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        msgs = []
        with open(path) as f:
            for line in f:
                msgs.extend(norm.normalize_line(line)[0])
        self.assertEqual([(m["uuid"], m["text"]) for m in msgs], [("c1", "/vibe-code-auditor"), ("c3", "/review src/a.py")])

    def test_quoted_command_tags_are_not_a_command(self):
        """Only a record that is a command counts; a prompt that quotes one keeps its words."""
        quoted = ["why does <command-name>/foo</command-name> show?", "<command-name>/foo</command-name> shows, why?",
                  "<command-name>/foo</command-name>" * 30 + " x", "why does <bash-input>ls</bash-input> show?"]
        records = {"<command-name>/model</command-name>\n            <command-message>model</command-message>\n"
                   "            <command-args>opus</command-args>": "/model opus",
                   "<command-message>ask</command-message>\n<command-name>/ask</command-name>\n"
                   "<command-args>what is <command-name>/foo</command-name>?</command-args>": "/ask what is <command-name>/foo</command-name>?"}
        hidden = ["<command-name>/clear</command-name>\n<command-message>clear</command-message>\n<command-args></command-args>"]
        n = tdroid_agent.TranscriptNormalizer("/nonexistent")
        for text, want in [(q, [q]) for q in quoted] + [(r, [w]) for r, w in records.items()] + [(h, []) for h in hidden]:
            for content in (text, [{"type": "text", "text": text}]):
                with self.subTest(content=content):
                    msgs, _ = n.normalize_line(json.dumps({"type": "user", "uuid": "u1", "message": {"content": content}}))
                    self.assertEqual([m["text"] for m in msgs], want)

    def test_isMeta_filtered(self):
        """isMeta: true user lines are filtered."""
        path = self._write_fixture([
            {"type": "user", "uuid": "u8", "timestamp": "2026-10-30T10:00:00Z",
             "isSidechain": False, "isMeta": True,
             "message": {"content": "Meta message"}},
            {"type": "user", "uuid": "u9", "timestamp": "2026-10-30T10:00:01Z",
             "isSidechain": False,
             "message": {"content": "Normal message"}},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        all_msgs = []
        with open(path) as f:
            for line in f:
                result = norm.normalize_line(line)
                msgs, _ = result
                all_msgs.extend(msgs)

        self.assertEqual(len(all_msgs), 1)
        self.assertEqual(all_msgs[0]["text"], "Normal message")

    def test_sidechain_flag(self):
        """Sidechain flag is propagated."""
        path = self._write_fixture([
            {"type": "assistant", "uuid": "a5", "timestamp": "2026-10-30T10:00:00Z",
             "isSidechain": True,
             "message": {"content": [{"type": "text", "text": "Subagent work"}]}},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        all_msgs = []
        with open(path) as f:
            for line in f:
                result = norm.normalize_line(line)
                msgs, _ = result
                all_msgs.extend(msgs)

        self.assertEqual(len(all_msgs), 1)
        self.assertTrue(all_msgs[0]["sidechain"])

    def test_title_lines(self):
        """Title lines update session name without producing messages."""
        path = self._write_fixture([
            {"type": "ai-title", "aiTitle": "AI Generated Title", "sessionId": "s1"},
            {"type": "agent-name", "agentName": "my-agent", "sessionId": "s1"},
            {"type": "custom-title", "customTitle": "My Custom Name", "sessionId": "s1"},
            {"type": "assistant", "uuid": "a6", "timestamp": "2026-10-30T10:00:00Z",
             "isSidechain": False,
             "message": {"content": [{"type": "text", "text": "After titles"}]}},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        all_msgs = []
        with open(path) as f:
            for line in f:
                result = norm.normalize_line(line)
                msgs, _ = result
                all_msgs.extend(msgs)

        # Only the assistant text message
        self.assertEqual(len(all_msgs), 1)
        # custom-title wins
        self.assertEqual(norm.get_name(), "My Custom Name")

    def test_title_priority(self):
        """custom-title > agent-name > ai-title."""
        path = self._write_fixture([
            {"type": "ai-title", "aiTitle": "ai", "sessionId": "s1"},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        with open(path) as f:
            for line in f:
                norm.normalize_line(line)
        self.assertEqual(norm.get_name(), "ai")

        # Add agent-name
        path2 = self._write_fixture([
            {"type": "ai-title", "aiTitle": "ai", "sessionId": "s1"},
            {"type": "agent-name", "agentName": "agent", "sessionId": "s1"},
        ])
        norm2 = tdroid_agent.TranscriptNormalizer(path2)
        with open(path2) as f:
            for line in f:
                norm2.normalize_line(line)
        self.assertEqual(norm2.get_name(), "agent")

        # custom-title wins over all
        path3 = self._write_fixture([
            {"type": "ai-title", "aiTitle": "ai", "sessionId": "s1"},
            {"type": "agent-name", "agentName": "agent", "sessionId": "s1"},
            {"type": "custom-title", "customTitle": "custom", "sessionId": "s1"},
        ])
        norm3 = tdroid_agent.TranscriptNormalizer(path3)
        with open(path3) as f:
            for line in f:
                norm3.normalize_line(line)
        self.assertEqual(norm3.get_name(), "custom")

    def test_skipped_line_types(self):
        """Non-user/non-assistant types produce no messages."""
        path = self._write_fixture([
            {"type": "system", "uuid": "s1"},
            {"type": "attachment", "uuid": "at1"},
            {"type": "mode", "uuid": "m1"},
            {"type": "permission-mode", "uuid": "pm1"},
            {"type": "file-history-snapshot", "uuid": "fh1"},
            {"type": "api-request", "uuid": "ar1"},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        all_msgs = []
        with open(path) as f:
            for line in f:
                result = norm.normalize_line(line)
                msgs, _ = result
                all_msgs.extend(msgs)

        self.assertEqual(len(all_msgs), 0)

    def _texts(self, n):
        return [{"type": "assistant", "uuid": f"a{i}", "timestamp": "2026-10-30T10:00:00Z",
                 "message": {"content": [{"type": "text", "text": f"Message {i}"}]}} for i in range(n)]

    def test_read_tail_more(self):
        """tail_more: older messages exist than read_tail returned."""
        for n, more in ((5, False), (50, False), (51, True), (60, True)):
            norm = tdroid_agent.TranscriptNormalizer(self._write_fixture(self._texts(n)))
            msgs, _ = norm.read_tail(50)
            self.assertEqual(len(msgs), min(n, 50))
            self.assertEqual(norm.tail_more, more, n)
        # A file bigger than one 64 KB chunk: the read stops short of the start.
        path = self._write_fixture([])
        with open(path, "w") as f:
            for i in range(400):
                f.write(self._assistant_line(i, pad=1000))
        norm = tdroid_agent.TranscriptNormalizer(path)
        norm.read_tail(10)
        self.assertTrue(norm.tail_more)

    def test_open_messages_event_carries_more(self):
        for n, more in ((3, False), (60, True)):
            path = self._write_fixture(self._texts(n))
            out = CaptureOut()
            srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
            srv._panes_cache = [{"id": "%1", "claude": {"sessionId": "s1", "transcript": True}}]
            srv._open_pane = "%1"
            with mock.patch.object(tdroid_agent, "find_transcript", return_value=path):
                srv._attach_transcript()
            ev = out.events("messages")[0]
            self.assertTrue(ev["initial"])
            self.assertEqual(len(ev["messages"]), min(n, 50))
            self.assertIs(ev["more"], more)

    def test_tool_messages_capped(self):
        """Only the newest TOOL_KEEP tool calls are kept for result upserts."""
        lines = [{"type": "assistant", "uuid": f"t{i}", "timestamp": "2026-10-30T10:00:00Z",
                  "message": {"content": [{"type": "tool_use", "id": f"toolu_{i}", "name": "Bash",
                                           "input": {"command": f"echo {i}"}}]}} for i in range(400)]
        lines += [{"type": "user", "uuid": f"r{i}", "timestamp": "2026-10-30T10:00:01Z",
                   "message": {"content": [{"type": "tool_result", "tool_use_id": f"toolu_{i}",
                                            "content": f"out {i}"}]}} for i in (0, 395, 399)]
        path = self._write_fixture(lines)
        norm = tdroid_agent.TranscriptNormalizer(path)
        msgs, tools, _ = norm.read_forward_from(0)
        self.assertEqual(len(msgs), 400)
        self.assertLessEqual(len(norm._tool_messages), 300)
        self.assertEqual([t["uuid"] for t in tools], ["toolu_395", "toolu_399"])  # toolu_0 was evicted
        self.assertEqual(tools[-1]["tool"]["output"], "out 399")
        tail = tdroid_agent.TranscriptNormalizer(path)
        tail.read_tail(500)
        self.assertLessEqual(len(tail._tool_messages), 300)

    def test_read_before_pages_to_start(self):
        """Paging back with read_before over a multi-chunk file returns every message once, and
        the first page doesn't parse the whole file."""
        path = self._write_fixture([])
        with open(path, "w") as f:
            for i in range(400):
                f.write(self._assistant_line(i, pad=1000))
        parsed = [0]

        class Counting(tdroid_agent.TranscriptNormalizer):
            def normalize_line(self, raw_line):
                parsed[0] += 1
                return super().normalize_line(raw_line)

        msgs, _ = tdroid_agent.TranscriptNormalizer(path).read_tail(50)
        pages, more = [msgs], True
        while more:
            parsed[0] = 0
            older, more = Counting(path).read_before(pages[0][0]["uuid"], 50)
            if len(pages) == 1:
                self.assertLess(parsed[0], 400)
            pages.insert(0, older)
        self.assertEqual([m["uuid"] for p in pages for m in p], [f"a{i}" for i in range(400)])
        self.assertEqual(len(pages), 8)  # 7 full pages before the tail, the last with more=False

    def test_read_tail(self):
        """read_tail returns the last N messages in chronological order."""
        lines = []
        for i in range(100):
            lines.append({
                "type": "assistant", "uuid": f"a{i}",
                "timestamp": f"2026-10-30T10:{i:02d}:00Z",
                "isSidechain": False,
                "message": {"content": [{"type": "text", "text": f"Message {i}"}]},
            })
        path = self._write_fixture(lines)

        norm = tdroid_agent.TranscriptNormalizer(path)
        msgs, offset = norm.read_tail(10)
        self.assertEqual(len(msgs), 10)
        # Should be the last 10 in chronological order
        self.assertEqual(msgs[0]["uuid"], "a90")
        self.assertEqual(msgs[-1]["uuid"], "a99")

    def test_read_forward_from(self):
        """read_forward_from picks up appended lines."""
        lines = [
            {"type": "assistant", "uuid": "a1", "timestamp": "2026-10-30T10:00:00Z",
             "isSidechain": False,
             "message": {"content": [{"type": "text", "text": "Initial"}]}},
        ]
        path = self._write_fixture(lines)
        initial_size = os.path.getsize(path)

        norm = tdroid_agent.TranscriptNormalizer(path)
        # Read initial
        with open(path) as f:
            for line in f:
                norm.normalize_line(line)

        # Append new line
        with open(path, "a") as f:
            f.write(json.dumps({
                "type": "assistant", "uuid": "a2", "timestamp": "2026-10-30T10:01:00Z",
                "isSidechain": False,
                "message": {"content": [{"type": "text", "text": "Appended"}]},
            }) + "\n")

        new_msgs, updated, new_offset = norm.read_forward_from(initial_size)
        self.assertEqual(len(new_msgs), 1)
        self.assertEqual(new_msgs[0]["uuid"], "a2")
        self.assertEqual(new_msgs[0]["text"], "Appended")

    def _assistant_line(self, i, pad=0):
        return json.dumps({
            "type": "assistant", "uuid": f"a{i}", "timestamp": "2026-10-30T10:00:00Z",
            "isSidechain": False,
            "message": {"content": [{"type": "text", "text": f"Message {i}" + "x" * pad}]},
        }) + "\n"

    def test_read_forward_leaves_partial_line(self):
        """A line still being written is not consumed; it is read once it is complete."""
        path = self._write_fixture([])
        whole, half = self._assistant_line(1), self._assistant_line(2)
        with open(path, "w") as f:
            f.write(whole + half[:20])
        norm = tdroid_agent.TranscriptNormalizer(path)
        msgs, _, off = norm.read_forward_from(0)
        self.assertEqual([m["uuid"] for m in msgs], ["a1"])
        self.assertEqual(off, len(whole.encode()))
        with open(path, "a") as f:
            f.write(half[20:])
        msgs, _, off2 = norm.read_forward_from(off)
        self.assertEqual([m["uuid"] for m in msgs], ["a2"])
        self.assertEqual(off2, os.path.getsize(path))

    def test_read_tail_then_forward_no_gap(self):
        """read_tail's offset excludes a partial last line, so forward reads lose nothing."""
        path = self._write_fixture([])
        last = self._assistant_line(5)
        with open(path, "w") as f:
            f.write("".join(self._assistant_line(i) for i in range(5)) + last[:15])
        norm = tdroid_agent.TranscriptNormalizer(path)
        msgs, off = norm.read_tail(50)
        self.assertEqual([m["uuid"] for m in msgs], [f"a{i}" for i in range(5)])
        with open(path, "a") as f:
            f.write(last[15:])
        msgs, _, _ = norm.read_forward_from(off)
        self.assertEqual([m["uuid"] for m in msgs], ["a5"])

    def test_read_tail_across_chunk_boundaries(self):
        """Lines straddling 64 KB chunk boundaries are not dropped."""
        path = self._write_fixture([])
        with open(path, "w") as f:
            # ~1.1 KB lines, so a 300-message tail spans several 64 KB chunks;
            # one 200 KB line checks the widen-and-retry path.
            for i in range(400):
                f.write(self._assistant_line(i, pad=200_000 if i == 250 else 1000))
        norm = tdroid_agent.TranscriptNormalizer(path)
        msgs, off = norm.read_tail(300)
        self.assertEqual([m["uuid"] for m in msgs], [f"a{i}" for i in range(100, 400)])
        self.assertEqual(off, os.path.getsize(path))

    def test_read_tail_pairs_tool_result_from_earlier_chunk(self):
        """A tool_use in an earlier chunk still gets its result attached."""
        path = self._write_fixture([])
        with open(path, "w") as f:
            f.write(json.dumps({
                "type": "assistant", "uuid": "t1", "timestamp": "2026-10-30T10:00:00Z",
                "message": {"content": [{"type": "tool_use", "id": "toolu_1", "name": "Bash",
                                         "input": {"command": "ls"}}]},
            }) + "\n")
            for i in range(80):
                f.write(self._assistant_line(i, pad=1000))
            f.write(json.dumps({
                "type": "user", "uuid": "r1", "timestamp": "2026-10-30T10:05:00Z",
                "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_1",
                                         "content": "file.txt"}]},
            }) + "\n")
        norm = tdroid_agent.TranscriptNormalizer(path)
        msgs, _ = norm.read_tail(100)
        tool = [m for m in msgs if m["uuid"] == "toolu_1"]
        self.assertEqual(len(tool), 1)
        self.assertEqual(tool[0]["tool"]["output"], "file.txt")

    def test_history_pagination(self):
        """read_before paginates history."""
        lines = []
        for i in range(20):
            lines.append({
                "type": "assistant", "uuid": f"msg{i:03d}",
                "timestamp": f"2026-10-30T10:{i:02d}:00Z",
                "isSidechain": False,
                "message": {"content": [{"type": "text", "text": f"Message {i}"}]},
            })
        path = self._write_fixture(lines)

        norm = tdroid_agent.TranscriptNormalizer(path)
        msgs, more = norm.read_before("msg015", limit=5)
        self.assertEqual(len(msgs), 5)
        self.assertEqual(msgs[0]["uuid"], "msg010")
        self.assertEqual(msgs[-1]["uuid"], "msg014")
        self.assertTrue(more)

    def test_truncation(self):
        """Long tool input/output is truncated."""
        big_input = {"command": "x" * 5000}
        big_output = "y" * 10000
        path = self._write_fixture([
            {"type": "assistant", "uuid": "a10", "timestamp": "2026-10-30T10:00:00Z",
             "isSidechain": False,
             "message": {"content": [
                 {"type": "tool_use", "id": "tu10", "name": "Bash", "input": big_input},
             ]}},
            {"type": "user", "uuid": "u10", "timestamp": "2026-10-30T10:00:01Z",
             "isSidechain": False,
             "message": {"content": [
                 {"type": "tool_result", "tool_use_id": "tu10",
                  "content": big_output, "is_error": False},
             ]}},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        all_msgs = []
        all_updates = []
        with open(path) as f:
            for line in f:
                result = norm.normalize_line(line)
                msgs, updates = result
                all_msgs.extend(msgs)
                all_updates.extend(updates)

        tool_msg = [m for m in all_msgs if m["kind"] == "tool"][0]
        self.assertLessEqual(len(tool_msg["tool"]["input"]), 4097 + 10)  # 4096 + ellipsis margin
        self.assertTrue(tool_msg["tool"]["truncated"])

        updated = all_updates[0]
        self.assertLessEqual(len(updated["tool"]["output"]), 8193 + 10)

    def test_mixed_content_blocks(self):
        """An assistant line with multiple block types produces multiple messages."""
        path = self._write_fixture([
            {"type": "assistant", "uuid": "amix", "timestamp": "2026-10-30T10:00:00Z",
             "isSidechain": False,
             "message": {"content": [
                 {"type": "thinking", "thinking": "Hmm..."},
                 {"type": "text", "text": "Here's the answer"},
                 {"type": "tool_use", "id": "tumix", "name": "Bash",
                  "input": {"command": "echo test"}},
             ]}},
        ])
        norm = tdroid_agent.TranscriptNormalizer(path)
        all_msgs = []
        with open(path) as f:
            for line in f:
                result = norm.normalize_line(line)
                msgs, _ = result
                all_msgs.extend(msgs)

        self.assertEqual(len(all_msgs), 3)
        self.assertEqual(all_msgs[0]["kind"], "thinking")
        self.assertEqual(all_msgs[1]["kind"], "text")
        self.assertEqual(all_msgs[2]["kind"], "tool")


# ===================================================================
# Claude session discovery tests
# ===================================================================

class TestClaudeDiscovery(unittest.TestCase):
    """Test Claude session discovery against a fake CLAUDE_DIR."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="tdroid-test-claude-")
        self.addCleanup(shutil.rmtree, self.tmpdir)

        # Save and override CLAUDE_DIR
        self._orig_claude_dir = tdroid_agent.CLAUDE_DIR
        tdroid_agent.CLAUDE_DIR = self.tmpdir

        # Create directory structure
        self.reg_dir = os.path.join(self.tmpdir, "clatter", "registry")
        os.makedirs(self.reg_dir)
        self.projects_dir = os.path.join(self.tmpdir, "projects")
        os.makedirs(self.projects_dir)

    def tearDown(self):
        tdroid_agent.CLAUDE_DIR = self._orig_claude_dir

    def test_registry_discovery(self):
        """Registry entries are loaded correctly."""
        entry = {
            "sessionId": "abc-123-def",
            "pid": 99999,
            "cwd": "/home/test/workspace",
            "machine": "testhost",
            "mode": "auto",
            "started": "2026-10-30T10:00:00Z",
        }
        with open(os.path.join(self.reg_dir, "abc-123-def.json"), "w") as f:
            json.dump(entry, f)

        entries = tdroid_agent.load_registry()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["sessionId"], "abc-123-def")

    def test_pi_sessions_skipped(self):
        """Pi harness sessions are skipped."""
        entry = {
            "sessionId": "pi-session",
            "pid": 99999,
            "cwd": "/home/test",
            "harness": "pi",
            "started": "2026-10-30T10:00:00Z",
        }
        with open(os.path.join(self.reg_dir, "pi-session.json"), "w") as f:
            json.dump(entry, f)

        entries = tdroid_agent.load_registry()
        self.assertEqual(len(entries), 0)

    def test_transcript_found(self):
        """find_transcript locates a transcript file by session ID."""
        proj_dir = os.path.join(self.projects_dir, "-home-test-workspace")
        os.makedirs(proj_dir)
        tpath = os.path.join(proj_dir, "abc-123.jsonl")
        with open(tpath, "w") as f:
            f.write('{"type":"system"}\n')

        result = tdroid_agent.find_transcript("abc-123")
        self.assertEqual(result, tpath)

    def test_transcript_not_found(self):
        """find_transcript returns None when no match."""
        result = tdroid_agent.find_transcript("nonexistent-session")
        self.assertIsNone(result)

    def test_session_name_from_titles(self):
        """get_session_name extracts names from title lines."""
        proj_dir = os.path.join(self.projects_dir, "-home-test-workspace")
        os.makedirs(proj_dir)
        tpath = os.path.join(proj_dir, "sid1.jsonl")
        with open(tpath, "w") as f:
            f.write(json.dumps({"type": "ai-title", "aiTitle": "AI Title", "sessionId": "sid1"}) + "\n")
            f.write(json.dumps({"type": "custom-title", "customTitle": "Custom Name", "sessionId": "sid1"}) + "\n")

        name = tdroid_agent.get_session_name("sid1", tpath)
        self.assertEqual(name, "Custom Name")

    def claude_proc(self, home, cwd):
        """A process named claude (sleep under that name) with its own HOME, in `cwd`."""
        bindir = os.path.join(self.tmpdir, "bin")
        if not os.path.isdir(bindir):
            os.makedirs(bindir)
            os.symlink(shutil.which("sleep"), os.path.join(bindir, "claude"))
        p = subprocess.Popen([os.path.join(bindir, "claude"), "30"], cwd=cwd, env=dict(os.environ, HOME=home))
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        time.sleep(0.2)
        return p.pid

    def record(self, home, pid, sid, cwd, **kw):
        """Claude 2.1.332's <config>/sessions/<pid>.json, with the process's real procStart."""
        with open(f"/proc/{pid}/stat") as f:
            ticks = f.read().rsplit(")", 1)[1].split()[19]
        d = os.path.join(home, ".claude", "sessions")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{pid}.json"), "w") as f:
            json.dump(dict({"pid": pid, "sessionId": sid, "cwd": cwd, "procStart": ticks, "status": "idle",
                            "kind": "interactive", "version": "2.1.332"}, **kw), f)

    def test_sessions_record_wins_over_the_newest_file(self):
        """Two claudes in one folder: each pane gets the session its own record names, also a resumed one
        whose file is older than the process, and follows a /clear (new id, no file yet) at once."""
        cwd, home = os.path.join(self.tmpdir, "proj"), os.path.join(self.tmpdir, "home")
        os.makedirs(cwd)
        proj = os.path.join(home, ".claude", "projects", re.sub(r"[^A-Za-z0-9]", "-", cwd))
        os.makedirs(proj)
        old = os.path.join(proj, "sess-old.jsonl")
        with open(old, "w") as f:
            f.write(json.dumps({"type": "custom-title", "customTitle": "Old talk"}) + "\n")
        os.utime(old, (time.time() - 3600, time.time() - 3600))
        first, second = self.claude_proc(home, cwd), self.claude_proc(home, cwd)
        open(os.path.join(proj, "sess-new.jsonl"), "w").close()  # newest file: what a guess would pick
        self.record(home, first, "sess-old", cwd)
        self.record(home, second, "sess-new", cwd, status="busy")
        a = tdroid_agent.find_claude_session(None, first, cwd, registry=[])
        b = tdroid_agent.find_claude_session(None, second, cwd, registry=[])
        self.assertEqual((a["sessionId"], a["name"], a["transcript"], a["_exact"]), ("sess-old", "Old talk", True, True))
        self.assertEqual(tdroid_agent.find_transcript("sess-old"), old)
        self.assertEqual((b["sessionId"], b["state"]), ("sess-new", "working"))  # no screen: the record's status
        self.assertEqual(a["state"], "idle")
        # a branch's file can end with the original's title: a name the user gave comes from the record
        for source, name in (("user", "Old talk (branch)"), ("auto", "Old talk")):
            self.record(home, first, "sess-old", cwd, name="Old talk (branch)", nameSource=source)
            self.assertEqual(tdroid_agent.find_claude_session(None, first, cwd, registry=[])["name"], name)
        self.record(home, first, "sess-cleared", cwd)  # /clear: a new id before its file exists
        a = tdroid_agent.find_claude_session(None, first, cwd, registry=[])
        self.assertEqual((a["sessionId"], a["transcript"], a["name"]), ("sess-cleared", False, None))
        self.record(home, first, "sess-cleared", cwd, status="waiting", waitingFor="dialog open")  # /cost's Settings
        self.assertEqual(tdroid_agent.find_claude_session(None, first, cwd, registry=[])["state"], "waiting")

    def test_sandboxed_claude_record_found_by_start_time(self):
        """An sbx sandbox's Claude files its record under its inner pid (11.json): for a process in another
        pid namespace, the record whose procStart matches is its own."""
        cwd, home = os.path.join(self.tmpdir, "proj"), os.path.join(self.tmpdir, "home")
        os.makedirs(cwd)
        pid = self.claude_proc(home, cwd)
        self.record(home, pid, "sess-sbx", cwd)
        sessions = os.path.join(home, ".claude", "sessions")
        os.rename(os.path.join(sessions, f"{pid}.json"), os.path.join(sessions, "11.json"))
        self.assertIsNone(tdroid_agent.claude_session_record(pid))  # same namespace: no scan
        with mock.patch.object(tdroid_agent, "_other_pid_ns", return_value=True):
            self.assertEqual(tdroid_agent.claude_session_record(pid)["sessionId"], "sess-sbx")
            with open(os.path.join(sessions, "12.json"), "w") as f:  # a second record with the same start: ambiguous
                json.dump(json.load(open(os.path.join(sessions, "11.json"))), f)
            self.assertIsNone(tdroid_agent.claude_session_record(pid))

    def test_stale_sessions_record_is_ignored(self):
        """A leftover record of a dead process whose pid was reused (procStart differs): the guesses run."""
        cwd, home = os.path.join(self.tmpdir, "proj"), os.path.join(self.tmpdir, "home")
        os.makedirs(cwd)
        pid = self.claude_proc(home, cwd)
        self.record(home, pid, "sess-dead", cwd, procStart="12")
        info = tdroid_agent.find_claude_session(None, pid, cwd, registry=[])
        self.assertIsNone(info["sessionId"])
        self.assertNotIn("_exact", info)


# ===================================================================
# Screen state classification tests
# ===================================================================



    def test_registry_match_when_pane_process_is_claude(self):
        """tmux new-window claude: the registry pid IS the pane pid."""
        d = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(d, "clatter", "registry"))
            os.makedirs(os.path.join(d, "projects", "-x"))
            pid = os.getpid()
            with open(os.path.join(d, "clatter", "registry", "sid-self.json"), "w") as f:
                json.dump({"sessionId": "sid-self", "pid": pid, "cwd": "/x", "started": "2026-10-30T00:00:00"}, f)
            open(os.path.join(d, "projects", "-x", "sid-self.jsonl"), "w").close()
            old = tdroid_agent.CLAUDE_DIR
            tdroid_agent.CLAUDE_DIR = d
            try:
                info = tdroid_agent.find_claude_session(None, pid, "/x")
            finally:
                tdroid_agent.CLAUDE_DIR = old
            self.assertEqual(info["sessionId"], "sid-self")
            self.assertTrue(info["transcript"])
        finally:
            shutil.rmtree(d)


class TestScreenState(unittest.TestCase):
    """Test the screen-fallback heuristic for Claude state."""

    def test_idle_input_box(self):
        """An idle Claude shows ❯ between two ─ rules."""
        # Note: ❯ followed by U+00A0 (NO-BREAK SPACE)
        screen = (
            "Some output text\n"
            "────────────────────────────────────────────── comms ─\n"
            "❯ \n"
            "───────────────────────────────────────────────────────\n"
        )
        self.assertEqual(tdroid_agent.classify_screen_state(screen), "idle")

    def test_idle_with_text_in_input(self):
        """Input box with typed text is still idle."""
        screen = (
            "Some output\n"
            "──────────────────────────────────────────────────────\n"
            "❯ hello world\n"
            "──────────────────────────────────────────────────────\n"
        )
        self.assertEqual(tdroid_agent.classify_screen_state(screen), "idle")

    def test_settings_dialog_waits(self):
        """/cost (Claude Code 2.1.332) opens the Settings dialog under a ▔ rule where the input box was:
        it holds Claude until closed, and Claude's own record says waiting. Closed, the box is back."""
        top = [" ▐▛███▛█   Claude Code v2.1.332", "▝▜██████▀  Opus 5.5 with high effort · Claude Ultra",
               " ▝▝   ▝▝   /home/user/proj", ""]
        dialog = top + ["▔" * 60, "  Settings  Status   Config   Usage   Stats", "", "  Session",
                        "  Estimated cost:         $0.0000", "  Total duration (API):   0s", "",
                        "  Current week (all models)", "  ████████                 12% used", "",
                        "  Esc to cancel"]
        self.assertEqual(tdroid_agent.classify_screen_state("\n".join(dialog)), "waiting")
        self.assertIsNone(tdroid_agent.parse_prompt("\n".join(dialog)))
        closed = top + ["─" * 60, "❯ ", "─" * 60, "  ⏵⏵ auto mode on"]
        self.assertEqual(tdroid_agent.classify_screen_state("\n".join(closed)), "idle")

    def test_waiting_permission_prompt(self):
        """A permission prompt with indented ❯ options → waiting."""
        screen = (
            "Allow Bash: ls -la?\n"
            "\n"
            "  ❯ 1. Yes\n"
            "    2. No\n"
            "    3. Always allow\n"
            "\n"
            " Esc to cancel · Tab to amend\n"
        )
        self.assertEqual(tdroid_agent.classify_screen_state(screen), "waiting")

    def test_echoed_numbered_message_is_not_a_menu(self):
        """Claude echoes your message with "❯ "; one starting "1." must not become menu buttons."""
        rule = "─" * 60
        screen = "\n".join([
            "Still screen-only: plain shells like the bash pane in your first screenshot.",
            "",
            "❯ 1. If I rewind a harness convo in the tui, chat mode shows the old transcript",
            "  2. Pi is still showing only the bottom half of the tui.",
            "  3. I'd like a shortcut key that pulls up an F key menu",
            "",
            "✻ Philosophizing… (36s · thinking some more with high effort)",
            "  ⎿  Tip: Run /ultrareview for a cloud-based multi-agent review",
            "",
            rule, "❯\u00a0", rule,
            "  user@host:/home/user/project",
            "  ⏵⏵ auto mode on (shift+tab to cycle) · ← 4 agents",
        ])
        self.assertIsNone(tdroid_agent.parse_prompt(screen))
        self.assertEqual(tdroid_agent.classify_screen_state(screen), "working")

    def test_working_esc_to_interrupt(self):
        """'esc to interrupt' → working."""
        screen = (
            "⠹ Running...\n"
            "  esc to interrupt\n"
        )
        self.assertEqual(tdroid_agent.classify_screen_state(screen), "working")

    # The fixtures below are the bottom of real Claude Code 2.1.314 screens, captured
    # 2026-10-30 from a probe session on a private tmux server (paths shortened).
    RULE = "─" * 110
    DASH = "╌" * 110
    NB = "\u00a0"

    def _box(self):
        return [self.RULE, f"❯{self.NB}", self.RULE, "  user@host:/tmp/probe", "  ⏸ manual mode on · ← 4 agents"]

    def test_real_working_screen(self):
        """Spinner line sits above the input box, not in the last lines."""
        screen = "\n".join([
            "❯ Reply with just the word PONG.",
            "  This second line is part of the same message.",
            "· Concocting… (2s)",
            "  ⎿  Tip: Use Plan Mode to prepare for a complex request before making changes.",
            " " * 96 + "50065 tokens",
        ] + self._box())
        self.assertEqual(tdroid_agent.classify_screen_state(screen), "working")

    def test_real_working_with_tokens(self):
        screen = "\n".join(["✽ Nucleating… (5s · ↓ 93 tokens · thinking with high effort)"] + self._box())
        self.assertEqual(tdroid_agent.classify_screen_state(screen), "working")

    def test_real_done_screen_is_idle(self):
        """A finished turn ('✻ Brewed for 6s · done') is idle, not working."""
        screen = "\n".join(["● PONG", "✻ Sautéed for 2s · done 7:54 PM", " " * 96 + "50138 tokens"] + self._box())
        self.assertEqual(tdroid_agent.classify_screen_state(screen), "idle")

    def _dialog(self):
        return "\n".join([
            "● Bash(rm -f ./no-such-file.tmp)",
            self.RULE,
            " Bash command",
            ' Tip: auto mode handles these prompts for you — choose "switch to auto mode" below',
            " Remove a nonexistent temp file",
            self.DASH,
            " rm -f ./no-such-file.tmp",
            self.DASH,
            " Do you want to proceed?",
            " ❯ 1. Yes",
            "   2. Yes, and always allow access to /tmp/claude-1000/-home-user-workspace-project/0b1c2d3e-4f50-4a6b-8c7d-9",
            "      826-12086d342f75/scratchpad/claude-probe from this project",
            "   3. Yes, and switch to auto mode · auto mode handles these prompts for you",
            "   4. No",
            " Esc to cancel · Tab to amend",
        ])

    def test_real_permission_dialog(self):
        self.assertEqual(tdroid_agent.classify_screen_state(self._dialog()), "waiting")
        p = tdroid_agent.parse_prompt(self._dialog())
        self.assertEqual(p["question"], "Do you want to proceed?")
        self.assertEqual(p["detail"], "Bash command\nRemove a nonexistent temp file\nrm -f ./no-such-file.tmp")
        self.assertEqual([o["key"] for o in p["options"]], ["1", "2", "3", "4"])
        self.assertEqual([o["selected"] for o in p["options"]], [True, False, False, False])
        self.assertEqual(p["options"][0]["label"], "Yes")
        self.assertTrue(p["options"][1]["label"].endswith("claude-probe from this project"))
        self.assertEqual(p["options"][3]["label"], "No")

    def test_numbered_list_in_output_is_not_a_prompt(self):
        """Claude's own numbered lists have no ❯ cursor."""
        screen = "\n".join(["● Steps:", "  1. Build", "  2. Test", "  3. Ship"] + self._box())
        self.assertIsNone(tdroid_agent.parse_prompt(screen))
        self.assertEqual(tdroid_agent.classify_screen_state(screen), "idle")

    def test_unknown_generic(self):
        """Generic screen content → unknown."""
        screen = "$ ls\nfile1 file2\n$\n"
        self.assertEqual(tdroid_agent.classify_screen_state(screen), "unknown")


# ===================================================================
# State from hook file tests
# ===================================================================

    def test_working_while_input_box_visible(self):
        """Claude keeps its input box on screen while working; working must win."""
        nb = "\u00a0"
        screen = "\n".join([
            "⏺ Reading files…",
            "✻ Thinking… (12s · esc to interrupt)",
            "─" * 40,
            f"❯{nb}",
            "─" * 40,
        ])
        self.assertEqual(tdroid_agent.classify_screen_state(screen), "working")


class TestHookState(unittest.TestCase):
    """Test state detection from hook state files."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="tdroid-test-state-")
        self.addCleanup(shutil.rmtree, self.tmpdir)
        self._orig_state_dir = tdroid_agent.STATE_DIR
        tdroid_agent.STATE_DIR = self.tmpdir

    def tearDown(self):
        tdroid_agent.STATE_DIR = self._orig_state_dir

    def test_working_state(self):
        """UserPromptSubmit event → working."""
        sid = "test-session-1"
        state_file = os.path.join(self.tmpdir, f"{sid}.json")
        with open(state_file, "w") as f:
            json.dump({"event": "UserPromptSubmit", "t": time.time()}, f)

        # We need to avoid the screen fallback since we don't have a real pane
        state = tdroid_agent.get_session_state(sid, None)
        self.assertEqual(state, "working")

    def test_idle_state(self):
        """Stop event → idle."""
        sid = "test-session-2"
        state_file = os.path.join(self.tmpdir, f"{sid}.json")
        with open(state_file, "w") as f:
            json.dump({"event": "Stop", "t": time.time()}, f)

        state = tdroid_agent.get_session_state(sid, None)
        self.assertEqual(state, "idle")

    def test_notification_idle_only_with_the_input_box(self):
        """Notification → idle only when the screen shows the input box (Claude also sends it when a
        session has just sat idle); a menu, or a screen the parser can't place (an unrecognised dialog
        hiding the input box), is waiting."""
        sid = "test-session-3"
        state_file = os.path.join(self.tmpdir, f"{sid}.json")
        with open(state_file, "w") as f:
            json.dump({"event": "Notification", "t": time.time()}, f)
        with mock.patch.object(tdroid_agent, "get_state_from_screen", return_value="idle"):
            self.assertEqual(tdroid_agent.get_session_state(sid, "%1"), "idle")
        with mock.patch.object(tdroid_agent, "get_state_from_screen", return_value="waiting"):
            self.assertEqual(tdroid_agent.get_session_state(sid, "%1"), "waiting")
        with mock.patch.object(tdroid_agent, "get_state_from_screen", return_value="unknown"):
            self.assertEqual(tdroid_agent.get_session_state(sid, "%1"), "waiting")

    def test_stale_state_file(self):
        """A state file older than 60s falls through to screen."""
        sid = "test-session-4"
        state_file = os.path.join(self.tmpdir, f"{sid}.json")
        with open(state_file, "w") as f:
            json.dump({"event": "Stop", "t": time.time() - 120}, f)

        # With a None pane_id, screen fallback returns "unknown"
        state = tdroid_agent.get_session_state(sid, None)
        self.assertEqual(state, "unknown")

    HOOK = os.path.join(AGENT_DIR, "hooks", "tdroid-state-hook.sh")

    def run_hook(self, data, state_dir):
        env = dict(os.environ, TDROID_STATE_DIR=state_dir)
        return subprocess.run(["sh", self.HOOK], input=data, env=env, capture_output=True, timeout=10)

    def test_hook_script_writes_state(self):
        """The shipped hook writes the file get_session_state reads, creating the directory."""
        state_dir = os.path.join(self.tmpdir, "new", "state")
        tdroid_agent.STATE_DIR = state_dir
        sid = "0b5e2c1a-1111-4222-8333-444455556666"
        for event, state in (("UserPromptSubmit", "working"), ("PreToolUse", "working"),
                             ("Notification", "waiting"), ("Stop", "idle")):  # no pane here: screen "unknown"
            data = json.dumps({"session_id": sid, "hook_event_name": event, "cwd": "/tmp",
                               "transcript_path": "/tmp/x.jsonl"}).encode()
            r = self.run_hook(data, state_dir)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))
            self.assertEqual(tdroid_agent.get_session_state(sid, None), state, event)
        self.assertEqual(os.listdir(state_dir), [f"{sid}.json"])  # no temp files left

    def test_hook_script_ignores_bad_input(self):
        state_dir = os.path.join(self.tmpdir, "bad")
        for data in (b"", b"not json", b"[1, 2]", b'{"hook_event_name": "Stop"}',
                     b'{"session_id": "../escape", "hook_event_name": "Stop"}',
                     b'{"session_id": "s1", "hook_event_name": 5}'):
            r = self.run_hook(data, state_dir)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""), data)
        self.assertFalse(os.path.exists(state_dir))
        self.assertFalse(os.path.exists(os.path.join(self.tmpdir, "escape.json")))

    def test_hook_script_unwritable_dir_exits_0(self):
        blocker = os.path.join(self.tmpdir, "file")
        open(blocker, "w").close()  # a file where the directory should be
        r = self.run_hook(b'{"session_id": "s1", "hook_event_name": "Stop"}', os.path.join(blocker, "state"))
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))


# ===================================================================
# Mode op test
# ===================================================================

class TestSearch(unittest.TestCase):
    def test_search_transcript(self):
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "t.jsonl")
            lines = [
                {"type": "user", "uuid": "u1", "message": {"content": "Fix the Jellyfin transcoding issue"}},
                {"type": "assistant", "uuid": "a1", "message": {"content": [
                    {"type": "text", "text": "Jellyfin uses NVENC; checking the transcoding log."},
                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "jellyfin transcoding"}}]}},
                {"type": "user", "uuid": "u2", "message": {"content": "<system-reminder>jellyfin transcoding</system-reminder>"}},
                {"type": "ai-title", "aiTitle": "jellyfin transcoding"},
                {"type": "user", "uuid": "u3", "message": {"content": "unrelated"}},
            ]
            with open(path, "w") as f:
                f.write("".join(json.dumps(l) + "\n" for l in lines))
            n, snips = tdroid_agent.search_transcript(path, "JELLYFIN transcoding")
            self.assertEqual(n, 2)  # user + assistant text; not the tool input, reminder or title
            self.assertEqual([x["role"] for x in snips], ["user", "assistant"])
            self.assertEqual(tdroid_agent.search_transcript(path, "jellyfin nope")[0], 0)
        finally:
            shutil.rmtree(d)

    def test_search_sees_what_the_chat_shows(self):
        """A Codex rollout after a rewind: the segment it continues, up to the rewind point (not the
        turn abandoned there); notices don't count. agy: your messages and its replies."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        day = os.path.join(d, "sessions", "2026", "11", "30")
        os.makedirs(day)

        def rollout(name, sid, lines, base=None):
            meta = {"id": sid, "cwd": "/p", "cli_version": "0.172.0"}
            if base:
                meta["history_base"] = {"thread_id": base[0], "end_byte_offset": base[1]}
            path = os.path.join(day, name)
            with open(path, "w") as f:
                f.writelines([codex_line("session_meta", meta)] + lines)
            return path
        thread = rollout("rollout-1-thread-0001.jsonl", "thread-0001",
                         [codex_user("u1", "where is the kiwi config"), codex_reply("a1", "The kiwi config is in etc.")])
        cut = os.path.getsize(thread)
        with open(thread, "a") as f:
            f.write(codex_user("u2", "abandoned kiwi question"))
        seg = rollout("rollout-2-thread-0001_segment-0002.jsonl", "thread-0001",
                      [codex_user("u3", "and the kiwi tests?"),
                       codex_line("event", {"type": "turn_aborted", "turn_id": "t3", "reason": "interrupted"})],
                      ("thread-0001", cut))
        n, snips = tdroid_agent.search_transcript(seg, "kiwi")
        self.assertEqual((n, [s["text"] for s in snips]),
                         (3, ["where is the kiwi config", "The kiwi config is in etc.", "and the kiwi tests?"]))
        self.assertEqual(tdroid_agent.search_transcript(seg, "interrupted")[0], 0)
        agy = os.path.join(d, "transcript_full.jsonl")
        with open(agy, "w") as f:
            f.write(agy_step(0, "USER_INPUT", source="USER",
                             content="<USER_REQUEST>\nrename the mango module\n</USER_REQUEST>"))
            f.write(agy_step(1, "PLANNER_RESPONSE", content="Renamed the mango module.",
                             tool_calls=[{"name": "run_command", "args": {"CommandLine": "git mv mango.py m.py"}}]))
            f.write(agy_step(2, "GENERIC", content="mango done"))
        n, snips = tdroid_agent.search_transcript(agy, "MANGO")
        self.assertEqual((n, [s["role"] for s in snips]), (2, ["user", "assistant"]))
        claude = os.path.join(d, "c.jsonl")  # Claude's interrupt marker and /compact summary are notices
        with open(claude, "w") as f:
            for o in ({"type": "user", "uuid": "u1", "parentUuid": None, "message": {"content": "the papaya bug"}},
                      {"type": "user", "uuid": "u2", "parentUuid": "u1", "message": {"content": "[Request interrupted by user]"}},
                      {"type": "user", "uuid": "u3", "parentUuid": "u2", "isCompactSummary": True,
                       "message": {"content": "Summary: the papaya bug was interrupted"}}):
                f.write(json.dumps(o) + "\n")
        self.assertEqual(tdroid_agent.search_transcript(claude, "papaya")[0], 1)
        self.assertEqual(tdroid_agent.search_transcript(claude, "interrupted")[0], 0)

    def test_search_current_branch_only(self):
        """A message a rewind left behind stays in the file but not in the chat: search skips it too
        (seen: Claude "Pomegranate", agy "numbered rivers" found, opening a thread without them)."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        claude = os.path.join(d, "c.jsonl")
        with open(claude, "w") as f:
            for uid, parent, role, text in (("u1", None, "user", "fruit list please"), ("a1", "u1", "assistant", "Apple, fig."),
                                            ("u2", "a1", "user", "add pomegranate"), ("a2", "u2", "assistant", "Pomegranate added."),
                                            ("u3", "a1", "user", "add a pear instead"), ("a3", "u3", "assistant", "Pear added.")):
                content = text if role == "user" else [{"type": "text", "text": text}]
                f.write(json.dumps({"type": role, "uuid": uid, "parentUuid": parent, "message": {"role": role, "content": content}}) + "\n")
        self.assertEqual(tdroid_agent.search_transcript(claude, "pomegranate"), (0, []))
        self.assertEqual(tdroid_agent.search_transcript(claude, "added")[0], 1)
        self.assertEqual(tdroid_agent.search_transcript(claude, "fruit")[0], 1)
        agy = os.path.join(d, "transcript_full.jsonl")
        with open(agy, "w") as f:  # /rewind to step 2: the new message reuses its index
            f.write(agy_step(0, "USER_INPUT", source="USER", content="<USER_REQUEST>\nname three rivers\n</USER_REQUEST>"))
            f.write(agy_step(1, "PLANNER_RESPONSE", content="Nile, Amazon, Yangtze."))
            f.write(agy_step(2, "USER_INPUT", source="USER", content="<USER_REQUEST>\nnow numbered rivers\n</USER_REQUEST>"))
            f.write(agy_step(3, "PLANNER_RESPONSE", content="1. Nile 2. Amazon"))
            f.write(agy_step(2, "USER_INPUT", source="USER", created_at="2026-11-27T06:41:00Z",
                             content="<USER_REQUEST>\nnow some lakes\n</USER_REQUEST>"))
        self.assertEqual(tdroid_agent.search_transcript(agy, "numbered rivers")[0], 0)
        self.assertEqual(tdroid_agent.search_transcript(agy, "rivers")[0], 1)
        self.assertEqual(tdroid_agent.search_transcript(agy, "lakes")[0], 1)


    def test_search_escaped_and_accented_text(self):
        """The byte check runs on the raw JSON, where a quote, a backslash or & may be escaped and only
        ASCII letters fold."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "c.jsonl")
        texts = ['set foo="bar" now', r"open C:\dir\file", "À L’ÉCOLE", "make && make install", "a/b", "ПРИВЕТ"]
        for ascii_only in (False, True):
            with open(path, "w") as f:
                for i, t in enumerate(texts):
                    f.write(json.dumps({"type": "user", "uuid": f"u{i}", "message": {"content": t}}, ensure_ascii=ascii_only)
                            .replace("&", "\\u0026").replace("/", "\\/") + "\n")
                f.write(json.dumps({"type": "user", "uuid": "b", "message": {"content": "<bash-input>ls -a</bash-input>"}}) + "\n")
            for query, want in (('bar"', 0), (r"c:\dir", 1), ("école", 2), ("&&", 3), ("make &&", 3), ("a/b", 4), ("привет", 5)):
                with self.subTest(query=query, ascii_only=ascii_only):
                    n, snips = tdroid_agent.search_transcript(path, query)
                    self.assertEqual((n, snips[0]["text"]), (1, texts[want]))
            self.assertEqual(tdroid_agent.search_transcript(path, "! ls")[0], 1)  # shown as "! ls -a"
            self.assertEqual(tdroid_agent.search_transcript(path, "u0026")[0], 0)

    def test_search_applies_a_rewind_seen_on_screen(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        claude, agy = os.path.join(d, "c.jsonl"), os.path.join(d, "transcript_full.jsonl")
        with open(claude, "w") as f:
            for uid, parent, text in (("u1", None, "a fig"), ("u2", "u1", "a plum"), ("u3", "u2", "a fig and a plum")):
                f.write(json.dumps({"type": "user", "uuid": uid, "parentUuid": parent, "message": {"content": text}}) + "\n")
        steps = [agy_step(0, "USER_INPUT", source="USER", content="<USER_REQUEST>\na fig\n</USER_REQUEST>"),
                 agy_step(1, "PLANNER_RESPONSE", content="A plum.")]
        with open(agy, "w") as f:
            f.writelines(steps)
        ids = [tdroid_agent.agy_uid(json.loads(l)) for l in steps]
        with mock.patch.object(tdroid_agent, "REWIND_FILE", os.path.join(d, "rewind.json")):
            self.assertEqual(tdroid_agent.search_transcript(claude, "plum")[0], 2)
            self.assertEqual(tdroid_agent.search_transcript(agy, "plum")[0], 1)
            tdroid_agent.save_rewind_head(claude, ("u3", "u1"))
            tdroid_agent.save_rewind_head(agy, (ids[1], ids[0]))
            for path in (claude, agy):
                self.assertEqual(tdroid_agent.search_transcript(path, "plum")[0], 0)
                self.assertEqual(tdroid_agent.search_transcript(path, "fig")[0], 1)
            with open(claude, "a") as f:  # a newer entry ends the cut
                f.write(json.dumps({"type": "user", "uuid": "u4", "parentUuid": "u3", "message": {"content": "pear"}}) + "\n")
            self.assertEqual(tdroid_agent.search_transcript(claude, "plum")[0], 2)

    def test_search_finds_a_parallel_call_s_text(self):
        """A text block written after a call the reply doesn't descend from is on the branch too."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "c.jsonl")
        use = lambda i: [{"type": "tool_use", "id": i, "name": "Bash", "input": {}}]
        res = lambda i: [{"type": "tool_result", "tool_use_id": i, "content": "ok"}]
        with open(path, "w") as f:
            for uid, parent, role, mid, content in (
                    ("u1", None, "user", None, "go"), ("t1", "u1", "assistant", "m1", use("x1")),
                    ("p1", "t1", "assistant", "m1", [{"type": "text", "text": "and the quince"}]),
                    ("t2", "p1", "assistant", "m1", use("x2")), ("r2", "t2", "user", None, res("x2")),
                    ("r1", "t1", "user", None, res("x1")), ("a1", "r1", "assistant", "m2", [{"type": "text", "text": "done"}])):
                f.write(json.dumps({"type": role, "uuid": uid, "parentUuid": parent, "message": {"id": mid, "content": content}}) + "\n")
        self.assertEqual(tdroid_agent.search_transcript(path, "quince")[0], 1)


class TestIdleWatchdog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        kill_test_server()
        tmux("new-session", "-d", "-s", "test", "-x", "80", "-y", "24")
        time.sleep(0.3)

    @classmethod
    def tearDownClass(cls):
        kill_test_server()
        time.sleep(0.3)

    def test_exits_without_requests(self):
        """With no requests, serve exits after TDROID_IDLE_TIMEOUT even though stdin stays open."""
        env = dict(os.environ, TDROID_TMUX_SOCKET=SOCKET_NAME, TDROID_IDLE_TIMEOUT="2")
        p = subprocess.Popen([sys.executable, AGENT_SCRIPT, "serve"], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        try:
            p.wait(timeout=12)
        except subprocess.TimeoutExpired:
            p.kill()
            self.fail("agent did not exit on idle timeout")
        finally:
            p.stdin.close()

    def test_pings_keep_it_alive(self):
        env = dict(os.environ, TDROID_TMUX_SOCKET=SOCKET_NAME, TDROID_IDLE_TIMEOUT="3")
        p = subprocess.Popen([sys.executable, AGENT_SCRIPT, "serve"], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, text=True)
        try:
            for i in range(4):  # 6 s of pings at 1.5 s intervals, past the 3 s timeout
                time.sleep(1.5)
                p.stdin.write(json.dumps({"id": i, "op": "ping"}) + "\n")
                p.stdin.flush()
            self.assertIsNone(p.poll(), "agent exited despite pings")
        finally:
            p.stdin.close()
            p.wait(timeout=10)

    def test_makes_way_for_an_updated_helper(self):
        """A replaced install (a new copy, or its symlink made again) ends it, so the app reconnects to the new
        one; an edit of the symlink's target doesn't, nor does an update while it is in use."""
        with tempfile.TemporaryDirectory() as d:
            target, link, copy = (os.path.join(d, n) for n in ("target.py", "link", "copy"))
            shutil.copy(AGENT_SCRIPT, target)
            shutil.copy(AGENT_SCRIPT, copy)
            os.symlink(target, link)
            env = dict(os.environ, TDROID_TMUX_SOCKET=SOCKET_NAME, TDROID_STATE_DIR=os.path.join(d, "state"))
            ps = [subprocess.Popen([sys.executable, f, "serve"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, env=env, text=True) for f in (link, copy, link)]
            linked, copied, used = ps
            try:
                time.sleep(1)
                with open(target, "a") as f:
                    f.write("# edited\n")
                for _ in range(11):
                    time.sleep(1)
                    for p in ps:
                        p.stdin.write('{"id": 1, "op": "ping"}\n')
                        p.stdin.flush()
                self.assertEqual([p.poll() for p in ps], [None] * 3)  # an edit, and nothing installed
                os.symlink(target, link + ".new")
                os.replace(link + ".new", link)
                shutil.copy(AGENT_SCRIPT, copy + ".new")
                os.replace(copy + ".new", copy)
                for _ in range(8):
                    used.stdin.write('{"id": 2, "op": "sessions"}\n')
                    used.stdin.flush()
                    time.sleep(1)
                self.assertEqual([linked.wait(timeout=5), copied.wait(timeout=5), used.poll()], [0, 0, None])
                self.assertEqual(used.wait(timeout=15), 0)  # once it is left alone
            finally:
                for p in ps:
                    p.kill()
                    p.stdin.close()
                    p.wait()


class TestModeOp(unittest.TestCase):
    """Test the mode switching operation."""

    @classmethod
    def setUpClass(cls):
        kill_test_server()
        tmux("new-session", "-d", "-s", "test", "-x", "80", "-y", "24")
        time.sleep(0.3)

    @classmethod
    def tearDownClass(cls):
        kill_test_server()

    def test_mode_switch(self):
        """Mode can be switched between foreground and background."""
        env = os.environ.copy()
        env["TDROID_TMUX_SOCKET"] = SOCKET_NAME
        agent = AgentProcess(extra_env={"TDROID_TMUX_SOCKET": SOCKET_NAME})
        self.addCleanup(agent.kill)

        agent.read_lines(timeout=2, count=2)

        agent.send({"id": 1, "op": "mode", "mode": "background"})
        lines = agent.read_until(lambda o: o.get("id") == 1, timeout=3)
        reply = None
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 1:
                reply = obj
                break
        self.assertIsNotNone(reply)
        self.assertTrue(reply["ok"])

        agent.send({"id": 2, "op": "mode", "mode": "foreground"})
        lines = agent.read_until(lambda o: o.get("id") == 2, timeout=3)
        reply = None
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 2:
                reply = obj
                break
        self.assertIsNotNone(reply)
        self.assertTrue(reply["ok"])

        # Invalid mode
        agent.send({"id": 3, "op": "mode", "mode": "invalid"})
        lines = agent.read_until(lambda o: o.get("id") == 3, timeout=3)
        reply = None
        for l in lines:
            obj = json.loads(l)
            if obj.get("id") == 3:
                reply = obj
                break
        self.assertIsNotNone(reply)
        self.assertFalse(reply["ok"])
        agent.close()


def tearDownModule():
    kill_test_server()
    shutil.rmtree(TEST_HOME, ignore_errors=True)
    try:  # kill-server can leave the socket file behind
        os.unlink(os.path.join(f"/tmp/tmux-{os.getuid()}", SOCKET_NAME))
    except OSError:
        pass


if __name__ == "__main__":
    unittest.main()


MOUSE_RECORDER = r"""
import os, sys, tty
mode = sys.argv[2]
tty.setraw(0)
sys.stdout.write("\x1b[?1049h" + ("\x1b[?1000h" if mode != "off" else "") + ("\x1b[?1006h" if mode == "sgr" else ""))
sys.stdout.flush()
with open(sys.argv[1], "ab", buffering=0) as f:
    while True:
        b = os.read(0, 1024)
        if not b:
            break
        f.write(b)
"""


class TestWheelOp(unittest.TestCase):
    """`wheel` sends mouse-wheel bytes to a program that turned on mouse reporting."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        kill_test_server()
        self.addCleanup(kill_test_server)
        script = os.path.join(self.dir, "rec.py")
        with open(script, "w") as f:
            f.write(MOUSE_RECORDER)
        self.panes = {}
        for i, mode in enumerate(("sgr", "x10", "off")):
            out = os.path.join(self.dir, mode)
            cmd = f"exec python3 -I {script} {out} {mode}"
            if i == 0:
                tmux("new-session", "-d", "-s", "w", "-x", "80", "-y", "24", cmd)
            else:
                tmux("new-window", "-t", "w", cmd)
            pid = tmux("display-message", "-p", "-t", f"w:{i}", "#{pane_id}").strip()
            self.panes[mode] = (pid, out)
        time.sleep(0.5)
        self.agent = AgentProcess()
        self.addCleanup(self.agent.kill)
        self.agent.read_lines(timeout=2, count=2)

    def call(self, rid, **req):
        self.agent.send({"id": rid, **req})
        for l in self.agent.read_until(lambda o: o.get("id") == rid, timeout=3):
            o = json.loads(l)
            if o.get("id") == rid:
                return o

    def recorded(self, mode):
        time.sleep(0.3)
        with open(self.panes[mode][1], "rb") as f:
            return f.read()

    def test_sgr(self):
        self.assertTrue(self.call(1, op="wheel", pane=self.panes["sgr"][0], up=True, count=2)["ok"])
        self.assertTrue(self.call(2, op="wheel", pane=self.panes["sgr"][0], up=False)["ok"])
        self.assertEqual(self.recorded("sgr"), b"\x1b[<64;41;13M" * 2 + b"\x1b[<65;41;13M")

    def test_x10(self):
        self.assertTrue(self.call(1, op="wheel", pane=self.panes["x10"][0], up=True)["ok"])
        self.assertEqual(self.recorded("x10"), b"\x1b[M" + bytes([96, 32 + 41, 32 + 13]))

    def test_no_mouse_mode_refused(self):
        self.assertFalse(self.call(1, op="wheel", pane=self.panes["off"][0], up=True)["ok"])
        self.assertFalse(self.call(2, op="wheel", pane=self.panes["sgr"][0], up=True, count=0)["ok"])
        self.assertEqual(self.recorded("off"), b"")

    def test_screen_reports_mouse(self):
        self.assertTrue(tdroid_agent.snapshot_pane(self.panes["sgr"][0])["mouse"])
        self.assertFalse(tdroid_agent.snapshot_pane(self.panes["off"][0])["mouse"])


class TestZoomForView(unittest.TestCase):
    """An opened pane is zoomed to fill its window; leaving puts the window back as it was."""

    def setUp(self):
        kill_test_server()
        self.addCleanup(kill_test_server)
        tmux("new-session", "-d", "-s", "z", "-x", "100", "-y", "30")
        tmux("split-window", "-t", "z:0")
        self.a, self.b = tmux("list-panes", "-t", "z:0", "-F", "#{pane_id}").split()
        tmux("select-pane", "-t", self.a)
        tmux("new-window", "-t", "z")
        self.solo = tmux("list-panes", "-t", "z:1", "-F", "#{pane_id}").strip()

    def state(self):
        out = tmux("list-panes", "-t", "z:0", "-F", "#{window_zoomed_flag} #{pane_active} #{pane_id}")
        zoomed = out.split()[0] == "1"
        active = next(l.split()[2] for l in out.splitlines() if l.split()[1] == "1")
        return zoomed, active

    def agent(self):
        a = AgentProcess()
        self.addCleanup(a.kill)
        a.read_lines(timeout=2, count=2)
        return a

    def call(self, agent, rid, **req):
        agent.send({"id": rid, **req})
        for l in agent.read_until(lambda o: o.get("id") == rid, timeout=3):
            o = json.loads(l)
            if o.get("id") == rid:
                return o

    def test_open_zooms_close_restores(self):
        ag = self.agent()
        self.call(ag, 1, op="open", pane=self.b)
        self.assertEqual(self.state(), (True, self.b))
        self.call(ag, 2, op="close", pane=self.b)
        self.assertEqual(self.state(), (False, self.a))
        self.assertEqual(tmux("show-options", "-wqv", "-t", "z:0", "@tdroid-zoom").strip(), "")

    def test_users_own_zoom_kept(self):
        tmux("resize-pane", "-Z", "-t", self.b)
        ag = self.agent()
        self.call(ag, 1, op="open", pane=self.b)
        self.call(ag, 2, op="close", pane=self.b)
        self.assertEqual(self.state(), (True, self.b))

    def test_other_pane_zoom_comes_back(self):
        tmux("resize-pane", "-Z", "-t", self.a)
        ag = self.agent()
        self.call(ag, 1, op="open", pane=self.b)
        self.assertEqual(self.state(), (True, self.b))
        self.call(ag, 2, op="close", pane=self.b)
        self.assertEqual(self.state(), (True, self.a))

    def test_user_change_meanwhile_is_left_alone(self):
        ag = self.agent()
        self.call(ag, 1, op="open", pane=self.b)
        tmux("resize-pane", "-Z", "-t", self.b)  # the user unzooms on the laptop
        self.call(ag, 2, op="close", pane=self.b)
        self.assertEqual(self.state(), (False, self.b))

    def test_switching_and_background(self):
        ag = self.agent()
        self.call(ag, 1, op="open", pane=self.b)
        self.call(ag, 2, op="open", pane=self.solo)  # one-pane window: nothing to zoom
        self.assertEqual(self.state(), (False, self.a))
        self.call(ag, 3, op="open", pane=self.b)
        self.call(ag, 4, op="mode", mode="background")
        self.assertEqual(self.state(), (False, self.a))

    def test_exit_restores(self):
        ag = self.agent()
        self.call(ag, 1, op="open", pane=self.b)
        ag.proc.stdin.close()
        ag.proc.wait(5)
        self.assertEqual(self.state(), (False, self.a))
        ag2 = self.agent()
        self.call(ag2, 1, op="open", pane=self.b)
        ag2.proc.send_signal(signal.SIGTERM)
        ag2.proc.wait(5)
        self.assertEqual(self.state(), (False, self.a))

    def test_takeover_after_reconnect(self):
        """A second helper (the app reconnected) adopts the zoom; the first one exiting leaves it."""
        ag1, ag2 = self.agent(), self.agent()
        self.call(ag1, 1, op="open", pane=self.b)
        self.call(ag2, 1, op="open", pane=self.b)
        ag1.proc.stdin.close()
        ag1.proc.wait(5)
        self.assertEqual(self.state(), (True, self.b))
        self.call(ag2, 2, op="close", pane=self.b)
        self.assertEqual(self.state(), (False, self.a))

    def test_orphan_cleaned_at_start(self):
        ag = self.agent()
        self.call(ag, 1, op="open", pane=self.b)
        ag.proc.kill()  # SIGKILL: no chance to restore
        ag.proc.wait(5)
        self.assertEqual(self.state(), (True, self.b))
        self.agent()
        self.assertEqual(self.state(), (False, self.a))


class TestQueuedMessages(unittest.TestCase):
    """Messages typed while Claude works: pending until delivered, then shown as user messages."""

    def lines(self, *objs):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "s.jsonl")
        with open(path, "w") as f:
            for o in objs:
                f.write(json.dumps(o) + "\n")
        return path

    def test_queued_command_text_from_the_screen(self):
        """Claude records no text for a queued /command (or image): the app shows the screen's text."""
        screen = ("● Working on it\n\n❯ /clat recv\n  ⎿  Queued · ctrl+x ctrl+s to send now\n\n"
                  "✻ Undulating… (16s · ↓ 905 tokens)\n" + "─" * 40 + "\n❯ Press up to edit queued messages\n" + "─" * 40 + "\n")
        plain = screen.split("\n")
        self.assertEqual(tdroid_agent.claude_pending(plain), ["/clat recv"])
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        srv._open_pane = "%1"
        srv._transcript_norm = tdroid_agent.TranscriptNormalizer("/nonexistent")
        srv._transcript_norm.queued = [None]
        srv._claude_screen_queue = tdroid_agent.claude_pending(plain)
        srv._emit_queued()
        self.assertEqual(out.events("queued")[-1]["messages"], ["/clat recv"])
        srv._claude_screen_queue = []  # the screen doesn't list it (scrolled, another layout)
        srv._emit_queued()
        self.assertEqual(out.events("queued")[-1]["messages"], ["(queued message)"])

    def test_codex_shaded_composer_without_rules(self):
        """Codex 0.179 on a terminal whose background it knows: a shaded block, no ─ rules. Its input line was
        never read there: text a rewind put back showed nowhere in the chat view."""
        shade, w = "\x1b[38;5;250m\x1b[48;5;234m", 60
        def screen(*rows, dim=""):
            first = f"\x1b[1m›\x1b[0m{shade} {dim}" + rows[0].ljust(w - 2)
            return "\n".join(["• Conversation reverted to this point.", "", shade + " " * w, first] + [("  " + r if r else "").ljust(w) for r in rows[1:]]
                             + [" " * w, "\x1b[39m\x1b[49m  \x1b[38;5;223mGPT-6.3-Astra xhigh\x1b[38;5;243m · \x1b[38;5;151m~/proj\x1b[39m",
                                "  ← for agents · ? for shortcuts", ""])
        f = lambda *a, **k: tdroid_agent.parse_input(screen(*a, **k), "codex")
        self.assertEqual(f("Ask Codex to do anything", dim="\x1b[2m"), "")
        self.assertEqual(f("Some new placeholder", dim="\x1b[2m"), "")
        self.assertEqual(f("helium should be codex"), "helium should be codex")  # its text is a grey too
        self.assertEqual(f("this sentence is long enough that it has to wrap on to", "a second row"),
                         "this sentence is long enough that it has to wrap on to a second row")
        self.assertEqual(f("first part", "", "second part"), "first part\n\nsecond part")
        self.assertEqual(tdroid_agent.classify_screen_state(tdroid_agent.ANSI_RE.sub("", screen("a draft")), "codex"), "idle")

    def test_model_and_effort_set_by_a_command(self):
        """After /model the header kept the last reply's model until Claude's next one."""
        n = tdroid_agent.TranscriptNormalizer("/nonexistent")
        def after(out, **k):
            text = f"<local-command-stdout>{out}</local-command-stdout>"
            n.normalize_line(json.dumps(dict({"type": "user", "uuid": "u", "message": {"role": "user", "content": text}}, **k)))
            return n.model, n.effort
        n.normalize_line(json.dumps({"type": "assistant", "uuid": "a", "effort": "high", "message": {"id": "m", "role": "assistant", "model": "claude-fable-5-2", "content": []}}))
        self.assertEqual(after("Kept model as `Fable 5.2`"), ("claude-fable-5-2", "high"))
        self.assertEqual(after("Set effort level to max (this session only): Maximum capability"), ("claude-fable-5-2", "max"))
        self.assertEqual(after("Set model to \x1b[1mOpus 5.6\x1b[22m and saved as your default for new sessions"), ("Opus 5.6", None))
        self.assertEqual(after("Set model to `Haiku 5.5` for this session only with `xhigh` effort"), ("Haiku 5.5", "xhigh"))
        self.assertEqual(after("Set model to `Opus 5.6 (default)` and saved as your default for new sessions · `max` effort for this session only"), ("Opus 5.6", "max"))
        out = "<local-command-stdout>Set model to Sonnet 5.6 (1M context) and saved as your default for new sessions</local-command-stdout>"
        self.assertEqual(after("", type="system", subtype="local_command", content=out, message=None), ("Sonnet 5.6 (1M context)", None))
        n.normalize_line(json.dumps({"type": "assistant", "uuid": "b", "effort": "low", "message": {"id": "o", "role": "assistant", "model": "claude-opus-5-6", "content": []}}))
        self.assertEqual((n.model, n.effort), ("claude-opus-5-6", "low"))

    def test_long_text_back_in_claudes_input(self):
        """Esc right after sending a long message: its input box scrolls ("─── ↑ 137 more ───") or shows a paste's
        label. The first read as a busy line ("137 more"), and the text showed nowhere."""
        msg = "\n".join(f"Line {i}: a plain sentence about plum number {i}." for i in range(1, 121)) + "\nThe very last line."
        rule, foot = "─" * 60, "  user@host:~/p\n  ⏵⏵ auto mode on (shift+tab to cycle)\n"
        rows = ["  " + l for l in msg.split("\n")]
        end = "● Stopped.\n\n─── ↑ 137 more " + "─" * 40 + "\n" + "\n".join(rows[-8:]) + f"\n{rule}\n{foot}"
        middle = "● Stopped.\n\n─── ↑ 90 more " + "─" * 40 + "\n" + "\n".join(rows[60:68]) + "\n─── ↓ 47 more " + "─" * 40 + f"\n{foot}"
        top = f"● Stopped.\n\n{rule}\n❯ " + "\n".join(rows[:8])[2:] + "\n─── ↓ 137 more " + "─" * 40 + f"\n{foot}"
        label = f"● Stopped.\n\n{rule}\n❯ [Pasted text #1 +120 lines]\n{rule}\n{foot}"
        for text, hidden in ((end, (137, 0)), (middle, (90, 47)), (top, (0, 137)), (label, (0, 0))):
            self.assertEqual(tdroid_agent.classify_screen_state(text), "idle")
            self.assertIsNone(tdroid_agent.parse_status(text, "claude"))
            self.assertEqual(tdroid_agent.input_hidden(text), hidden)
            held = tdroid_agent.parse_input(text, "claude")
            self.assertTrue(held)
            self.assertEqual(tdroid_agent.whole_input(held, any(hidden), ["Another message", msg, "older"]), msg)
            self.assertIsNone(tdroid_agent.whole_input(held, any(hidden), ["Another message"]))
        f = tdroid_agent.whole_input
        self.assertEqual(f("see [Pasted text #2 +2 lines] ok?", False, ["see a\nb\nc ok?"]), "see a\nb\nc ok?")
        self.assertIsNone(f("see [Pasted text #2 +3 lines] ok?", False, ["see a\nb\nc ok?"]))
        self.assertEqual(f("[Pasted text #1]", False, ["two\nlines", "one long line"]), "one long line")
        self.assertIsNone(f("[Image #1] what is this", False, ["what is this"]))  # the image would be lost

    def test_claudes_shell_mode(self):
        """`!` typed first in Claude turns its prompt into "!": it read "unknown", with no word that a message
        sent there would run as a command."""
        rule = "─" * 60
        for row, held in (("! ", "!"), ("! ls -a", "! ls -a"), ("❯ ", "")):
            text = f"● Done.\n\n{rule}\n{row}\n{rule}\n  ! for shell mode\n"
            self.assertEqual((tdroid_agent.classify_screen_state(text), tdroid_agent.parse_input(text, "claude")), ("idle", held))

    def test_several_queued_commands(self):
        """Claude puts its "Queued" row under the last one only: all showed as "(queued message)"."""
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        srv._open_pane = "%1"
        srv._transcript_norm = tdroid_agent.TranscriptNormalizer("/nonexistent")
        def shown(screen, queued):
            srv._claude_screen_queue = tdroid_agent.claude_pending(screen.split("\n"))
            srv._transcript_norm.queued = queued
            srv._queued_sent = None
            srv._emit_queued()
            return out.events("queued")[-1]["messages"]
        two = "❯ /clat recv\n\n❯ /clat mode auto\n  now please\n  ⎿  Queued · ctrl+x ctrl+s to send now\n\n✢ Marinating… (1h 11m)\n"
        self.assertEqual(shown("  ⎿  Running in the background\n\n" + two, [None, None]), ["/clat recv", "/clat mode auto"])
        # a delivered message right above looks the same: matched from the newest up
        self.assertEqual(shown("❯ delivered\n\n" + two, [None, "typed text"]), ["/clat recv", "typed text"])
        self.assertEqual(shown(two, [None, None, None]), ["(queued message)", "/clat recv", "/clat mode auto"])

    def test_claudes_own_notices_are_not_queued_messages(self):
        """Claude queues its notices with the user's messages: they showed as "Queued" bubbles."""
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        srv._open_pane = "%1"
        n = srv._transcript_norm = tdroid_agent.TranscriptNormalizer("/nonexistent")
        n._queue_op("enqueue", "<task-notification>\n<summary>1 watch paused</summary>\n</task-notification>")
        n._queue_op("enqueue", "fix the axis note")
        srv._emit_queued()
        self.assertEqual(out.events("queued")[-1]["messages"], ["fix the axis note"])
        n._queue_op("dequeue", None)  # Claude takes the user's message first, though the notice is older
        srv._emit_queued()
        self.assertEqual(out.events("queued")[-1]["messages"], [])

    def test_delivered_or_taken_back_is_not_queued(self):
        n = tdroid_agent.TranscriptNormalizer("/nonexistent")
        for m in ("one", "two", "three"):
            n._queue_op("enqueue", m)
        n.normalize_line(json.dumps({"type": "user", "uuid": "u1", "promptSource": "queued", "message": {"role": "user", "content": "two"}}))
        self.assertEqual(n.queued, ["one", "three"])
        n._queue_op("popAll", "one\nthree")  # ↑ in Claude: back in the input box
        self.assertEqual(n.queued, [])

    def test_typed_bash_command_and_its_output(self):
        """`! cmd` in Claude: its <bash-input> and <bash-stdout> tags showed in the chat."""
        n = tdroid_agent.TranscriptNormalizer("/nonexistent")
        def one(text):
            return n.normalize_line(json.dumps({"type": "user", "uuid": "u1", "message": {"role": "user", "content": text}}))[0][0]
        m = one("<bash-input> ls -a</bash-input>")
        self.assertEqual((m["role"], m["kind"], m["text"]), ("user", "text", "! ls -a"))
        m = one("<bash-stdout>\n\x1b[1ma.txt\x1b[0m\nb.txt\n</bash-stdout><bash-stderr>warn: c</bash-stderr>")
        self.assertEqual((m["role"], m["tool"]["name"], m["tool"]["summary"], m["tool"]["output"]), ("tool", "Output", "a.txt", "a.txt\nb.txt\nwarn: c"))
        self.assertEqual(one("<bash-stdout></bash-stdout><bash-stderr></bash-stderr>")["tool"]["summary"], "(none)")
        self.assertEqual(one("why does <bash-stdout>x</bash-stdout> show?")["text"], "why does <bash-stdout>x</bash-stdout> show?")

    def test_pending_then_absorbed_mid_turn(self):
        q = lambda op, c: {"type": "queue-operation", "operation": op, "content": c, "timestamp": "2026-11-10T15:00:00Z"}
        prompt = {"type": "user", "uuid": "u1", "parentUuid": None, "timestamp": "2026-11-10T15:00:00Z",
                  "message": {"role": "user", "content": "start"}}
        path = self.lines(prompt, q("enqueue", "first"), q("enqueue", None), q("enqueue", "third"))
        n = tdroid_agent.normalizer_for(path)
        msgs, off = n.read_tail(50)
        self.assertEqual(n.queued, ["first", None, "third"])  # a /command or an image: no text recorded
        with open(path, "a") as f:
            att = lambda u, p: {"type": "attachment", "uuid": u, "parentUuid": "u1", "timestamp": "2026-11-10T15:01:00Z",
                                "attachment": {"type": "queued_command", "prompt": p, "humanTurn": True, "origin": {"kind": "human"}}}
            f.write(json.dumps(att("a1", "first")) + "\n")
            f.write(json.dumps(att("a2", [{"type": "image", "source": {}}, {"type": "text", "text": "look"}])) + "\n")
            f.write(json.dumps(q("remove", "first")) + "\n")
            f.write(json.dumps(q("remove", None)) + "\n")
            f.write(json.dumps({"type": "attachment", "uuid": "a3", "parentUuid": "a2", "attachment":
                                {"type": "queued_command", "prompt": "from a task", "origin": {"kind": "task-notification"}}}) + "\n")
        new, _, _ = n.read_forward_from(off)
        self.assertEqual([m["text"] for m in new], ["first", "look"])
        self.assertEqual(new[1]["images"], ["a2:0"])
        self.assertEqual(n.queued, ["third"])

    def test_dequeue_at_end_of_turn(self):
        path = self.lines({"type": "queue-operation", "operation": "enqueue", "content": "next"},
                          {"type": "queue-operation", "operation": "dequeue"})
        n = tdroid_agent.normalizer_for(path)
        n.read_tail(50)
        self.assertEqual(n.queued, [])


class TestUpload(unittest.TestCase):
    """`upload` saves a file for an agent to read and replies with its path."""

    def test_upload(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        kill_test_server()
        tmux("new-session", "-d", "-s", "u", "-x", "80", "-y", "24")
        self.addCleanup(kill_test_server)
        ag = AgentProcess(extra_env={"TDROID_STATE_DIR": os.path.join(d, "state")})
        self.addCleanup(ag.kill)
        ag.read_lines(timeout=2, count=2)
        import base64
        def call(rid, **req):
            ag.send({"id": rid, "op": "upload", **req})
            for l in ag.read_until(lambda o: o.get("id") == rid, timeout=3):
                o = json.loads(l)
                if o.get("id") == rid:
                    return o
        r = call(1, name="shot.PNG", data=base64.b64encode(b"\x89PNG fake").decode())
        self.assertTrue(r["ok"], r)
        self.assertEqual(os.path.dirname(r["path"]), os.path.join(d, "uploads"))
        self.assertTrue(r["path"].endswith(".png"))
        with open(r["path"], "rb") as f:
            self.assertEqual(f.read(), b"\x89PNG fake")
        self.assertEqual(os.stat(r["path"]).st_mode & 0o777, 0o600)
        self.assertTrue(call(2, name="../../x.sh;rm", data="aGk=")["path"].endswith(".bin"))
        self.assertFalse(call(3, name="a.png", data="not base64!")["ok"])


class TestChunkedUpload(unittest.TestCase):
    """`upload` with a `token` takes the file in parts: first, middle..., last."""

    def setUp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = mock.patch.object(tdroid_agent, "UPLOAD_DIR", os.path.join(d, "uploads"))
        p.start()
        self.addCleanup(p.stop)
        self.dir = tdroid_agent.UPLOAD_DIR
        self.out = CaptureOut()
        self.srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=self.out)
        self.n = 0

    def call(self, raw, **req):
        import base64
        self.n += 1
        self.srv._handle_request(json.dumps({"id": self.n, "op": "upload", "data": base64.b64encode(raw).decode(), **req}))
        return next(o for o in map(json.loads, self.out.lines) if o.get("id") == self.n)

    def parts(self):
        return [f for f in os.listdir(self.dir) if f.startswith(".part-")]

    def test_single_shot_unchanged(self):
        r = self.call(b"one", name="a.txt")
        self.assertEqual(set(r), {"id", "ok", "path"})
        with open(r["path"], "rb") as f:
            self.assertEqual(f.read(), b"one")
        self.assertTrue(r["path"].endswith(".txt"))

    def test_three_parts(self):
        tok = "abcDEF123"
        self.assertEqual(self.call(b"one-", token=tok, part="first", name="x.png"), {"id": 1, "ok": True})
        self.assertEqual(os.stat(os.path.join(self.dir, ".part-" + tok)).st_mode & 0o777, 0o600)
        self.assertEqual(self.call(b"two-", token=tok, part="middle", name="x.png"), {"id": 2, "ok": True})
        r = self.call(b"three", token=tok, part="last", name="x.png")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["path"].endswith(".png"))
        self.assertEqual(os.path.dirname(r["path"]), self.dir)
        with open(r["path"], "rb") as f:
            self.assertEqual(f.read(), b"one-two-three")
        self.assertEqual(os.stat(r["path"]).st_mode & 0o777, 0o600)
        self.assertEqual(self.parts(), [])
        self.assertFalse(self.call(b"again", token=tok, part="last")["ok"])  # finished: unknown now

    def test_first_twice_is_an_error(self):
        self.call(b"a", token="tok12345", part="first")
        r = self.call(b"b", token="tok12345", part="first")
        self.assertFalse(r["ok"])
        self.assertIn("already started", r["error"])

    def test_unknown_token(self):
        for part in ("middle", "last"):
            r = self.call(b"x", token="nosuch99", part=part)
            self.assertFalse(r["ok"])
            self.assertIn("unknown upload", r["error"])
        self.assertEqual(self.parts(), [])

    def test_bad_token_or_part(self):
        for req in ({"token": "short", "part": "first"}, {"token": "../../etc1", "part": "first"},
                    {"token": 12345678, "part": "first"}, {"token": "a" * 33, "part": "first"},
                    {"token": "goodtoken", "part": "all"}, {"token": "goodtoken"}):
            self.assertFalse(self.call(b"x", **req)["ok"], req)
        self.assertEqual(os.listdir(self.dir) if os.path.isdir(self.dir) else [], [])

    def test_over_the_cap(self):
        with mock.patch.object(tdroid_agent, "UPLOAD_MAX", 10):
            self.assertTrue(self.call(b"123456", token="capped01", part="first")["ok"])
            r = self.call(b"7890X", token="capped01", part="middle")
            self.assertFalse(r["ok"])
            self.assertIn("too large", r["error"])
            self.assertEqual(self.parts(), [])  # deleted
            self.assertFalse(self.call(b"1", token="capped01", part="last")["ok"])
            self.assertFalse(self.call(b"12345678901", token="capped02", part="first")["ok"])
            self.assertEqual(self.parts(), [])

    def test_stale_parts_removed(self):
        self.call(b"old", token="stale001", part="first")
        self.call(b"new", token="fresh001", part="first")
        old = os.path.join(self.dir, ".part-stale001")
        t = time.time() - tdroid_agent.UPLOAD_PART_MAX_AGE - 60
        os.utime(old, (t, t))
        self.call(b"x", name="a.png")  # any upload call cleans up
        self.assertEqual(self.parts(), [".part-fresh001"])
        self.assertFalse(self.call(b"x", token="stale001", part="last")["ok"])


class TestPromptImages(unittest.TestCase):
    """A prompt with pasted images is one message: placeholders gone, images listed and fetchable."""

    def test_images(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "s.jsonl")
        uid = "36f33bd8-1705-4137-8ba9-b91f0d5f50aa"
        with open(path, "w") as f:
            f.write(json.dumps({"type": "user", "uuid": uid, "parentUuid": None, "timestamp": "2026-11-10T16:00:00Z",
                                "message": {"role": "user", "content": [
                                    {"type": "text", "text": "[Image #4] [Image #5]look at these"},
                                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}},
                                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "REVG"}}]}},
                               separators=(",", ":")) + "\n")
            f.write(json.dumps({"type": "user", "uuid": "7f00aa00-0000-0000-0000-000000000001", "parentUuid": uid, "isMeta": True,
                                "message": {"role": "user", "content": [{"type": "text", "text": "[Image: source: /x.png]"}]}},
                               separators=(",", ":")) + "\n")
        msgs, _ = tdroid_agent.normalizer_for(path).read_tail(50)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["text"], "look at these")
        self.assertEqual(msgs[0]["images"], [f"{uid}:1", f"{uid}:2"])
        self.assertEqual(tdroid_agent.image_from_transcript(path, f"{uid}:2"), ("REVG", "image/jpeg"))
        with self.assertRaises(ValueError):
            tdroid_agent.image_from_transcript(path, f"{uid}:0")  # a text block
        with self.assertRaises(ValueError):
            tdroid_agent.image_from_transcript(path, "../etc:1")


class TestImageOp(unittest.TestCase):
    """The `image` op over the wire: its argument must not clash with the request id."""

    def test_round_trip(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        uid = "11111111-2222-3333-4444-555555555555"
        claude = os.path.join(d, "claude")
        proj = os.path.join(claude, "projects", "-x")
        os.makedirs(proj)
        with open(os.path.join(proj, "sess.jsonl"), "w") as f:
            f.write(json.dumps({"type": "user", "uuid": uid, "parentUuid": None, "message": {"role": "user", "content": [
                {"type": "text", "text": "[Image #1]hi"},
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}]}},
                separators=(",", ":")) + "\n")
        ag = AgentProcess(extra_env={"TDROID_CLAUDE_DIR": claude})
        self.addCleanup(ag.kill)
        ag.read_lines(timeout=2, count=2)
        ag.send({"id": 7, "op": "image", "image": f"{uid}:1"})
        lines = ag.read_until(lambda o: o.get("id") == 7, timeout=3)
        reply = next(json.loads(l) for l in lines if json.loads(l).get("id") == 7)
        self.assertFalse(reply["ok"])  # nothing open yet: an error reply, but a reply to request 7
        self.assertIn("no transcript", reply["error"])


class TestFileOp(unittest.TestCase):
    """`file`: a linked file, resolved against the pane's agent folder, read-only, in chunks."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.makedirs(os.path.join(self.dir, "sub"))
        for name, data in [("notes.md", b"# T\n[a](sub/a.txt)\n"), ("sub/a.txt", b"one\ntwo\n"),
                           ("pic.png", b"\x89PNG\r\n\x1a\n\0\0"), ("b.zip", b"PK\x03\x04\0\0"), ("My Notes.md", b"x")]:
            with open(os.path.join(self.dir, name), "wb") as f:
                f.write(data)
        p = mock.patch.object(tdroid_agent, "pane_agent_folder", return_value=(self.dir, None))
        p.start()
        self.addCleanup(p.stop)
        self.out = CaptureOut()
        self.srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=self.out)

    def call(self, rid, **req):
        self.srv._op_file(rid, {"pane": "%1", **req})
        deadline = time.time() + 5
        while time.time() < deadline:
            for r in map(json.loads, list(self.out.lines)):
                if r.get("id") == rid:
                    return r
            time.sleep(0.02)
        self.fail("no reply")

    def test_resolve(self):
        home = os.path.expanduser("~")
        for target, want in [
            ("notes.md", ("/b/notes.md", None)),
            ("./sub/../x.py:12", ("/b/x.py", 12)),
            ("x.py:12:5", ("/b/x.py", 12)),
            ("/abs/y.lean#L7", ("/abs/y.lean", 7)),
            ("y.md#L3-L9", ("/b/y.md", 3)),
            ("README.md#install", ("/b/README.md", None)),
            ("~/n.txt", (os.path.join(home, "n.txt"), None)),
            ("file:///a%20b/c.md#L3", ("/a b/c.md", 3)),
            ("file://host/a/c.py:4", ("/a/c.py", 4)),
            ("audits/notes.txt#L3", ("/b/audits/notes.txt", 3)),  # Codex 0.177's rollout form
            ("vscode://file/abs/y.py:12:5", ("/abs/y.py", 12)),  # Codex's file_opener URIs
            ("Cursor://file/a%20b/c.md", ("/a b/c.md", None)),
            (" report.md ", ("/b/report.md", None)),
            ("sandbox:/w/audits/pack-2026-12-20.zip", ("/w/audits/pack-2026-12-20.zip", None)),  # Codex's download links
            ("sandbox:/mnt/data/a.md#L2", ("/mnt/data/a.md", 2)),
        ]:
            self.assertEqual(tdroid_agent.resolve_file_link(target, "/b"), want, target)
        self.assertRaises(ValueError, tdroid_agent.resolve_file_link, "#L3", "/b")

    def test_kind(self):
        k = tdroid_agent.file_kind
        self.assertEqual(k("a.PNG", b"anything"), "image")
        self.assertEqual(k("a.md", b"# hi"), "markdown")
        self.assertEqual(k("a.lean", "théorème".encode()), "text")
        self.assertEqual(k("a", "é".encode()[:1]), "text")  # a character cut by the 8 KB head
        self.assertEqual(k("a.txt", b"a\0b"), "other")
        self.assertEqual(k("a.pdf", b"%PDF-1.7\n%\xe2\xe3\xcf\xd3"), "other")
        self.assertEqual(k("empty.log", b""), "text")

    def test_busy_when_reads_are_stuck(self):
        self.srv._file_reads = 4  # four reads hung on a dead mount
        self.assertIn("busy", self.call(1, path="notes.md")["error"])
        self.srv._file_reads = 0
        self.assertTrue(self.call(2, path="notes.md")["ok"])

    def test_reads(self):
        import base64
        r = self.call(1, path="notes.md")
        self.assertEqual((r["kind"], r["size"], r["line"], r["path"]), ("markdown", 19, None, os.path.join(self.dir, "notes.md")))
        self.assertEqual(base64.b64decode(r["data"]), b"# T\n[a](sub/a.txt)\n")
        r = self.call(2, path="a.txt#L2", base=os.path.join(self.dir, "sub"))  # a link inside a viewed file
        self.assertEqual((r["kind"], r["line"], base64.b64decode(r["data"])), ("text", 2, b"one\ntwo\n"))
        self.assertEqual(self.call(3, path=f"file://{self.dir}/pic.png")["kind"], "image")
        self.assertEqual(self.call(4, path="b.zip")["kind"], "other")
        self.assertEqual(self.call(5, path="My%20Notes.md")["path"], os.path.join(self.dir, "My Notes.md"))

    def test_chunks(self):
        import base64
        with mock.patch.object(tdroid_agent, "FILE_CHUNK", 3):
            parts = [self.call(i, path="sub/a.txt", offset=o) for i, o in enumerate([0, 3, 6], 1)]
        self.assertEqual(b"".join(base64.b64decode(p["data"]) for p in parts), b"one\ntwo\n")
        self.assertEqual([p["offset"] for p in parts], [0, 3, 6])
        self.assertEqual(base64.b64decode(self.call(9, path="sub/a.txt", offset=100)["data"]), b"")

    def test_errors(self):
        def err(rid, **req):
            r = self.call(rid, **req)
            self.assertFalse(r["ok"], r)
            return r["error"]
        self.assertIn("not found: " + os.path.join(self.dir, "nope.md"), err(1, path="nope.md"))
        self.assertIn("it is a folder", err(2, path="sub"))
        with mock.patch.object(tdroid_agent, "FILE_MAX", 5):
            self.assertIn("too big (19 bytes, max 5)", err(3, path="notes.md"))
        os.mkfifo(os.path.join(self.dir, "fifo"))
        self.assertIn("not a regular file", err(4, path="fifo"))
        if os.geteuid() != 0:  # root reads it anyway
            locked = os.path.join(self.dir, "locked.txt")
            with open(locked, "w") as f:
                f.write("x")
            os.chmod(locked, 0)
            self.assertIn("can't read it", err(5, path="locked.txt"))
        self.assertEqual(err(6, path=" "), "missing 'path'")
        self.assertEqual(err(7, path="a", offset=-1), "'offset' must be a whole number, 0 or more")
        self.srv._op_file(8, {"path": "a"})
        self.assertIn("missing 'pane'", self.out.lines[-1])

    def test_pane_folder(self):
        """A pane with no agent: its current path."""
        kill_test_server()
        tmux("new-session", "-d", "-s", "f", "-x", "80", "-y", "24", "-c", self.dir)
        self.addCleanup(kill_test_server)
        pane = tmux("display-message", "-p", "-t", "f", "#{pane_id}").strip()
        mock.patch.stopall()
        self.assertEqual(tdroid_agent.pane_agent_folder(pane), (os.path.realpath(self.dir), None))


class TestPiPending(unittest.TestCase):
    """pi's queued messages come from its screen and stay out of the live bubble."""

    SCREEN = "\n".join([
        " > what about timing?",
        "",
        " Thinking about the runs",
        " Elapsed 14m 0s",
        "",
        " Steering: do we vary timing within a run?",
        " Follow-up: then summarise",
        " ↳ Alt+Up to edit all queued messages",
        "",
        "── ⠋ Working ──────────────────────────",
        "",
        "────────────────────────────────────────",
    ])

    def test_pending_and_live(self):
        plain = self.SCREEN.split("\n")
        start, texts = tdroid_agent.pi_pending(plain)
        self.assertEqual(texts, ["do we vary timing within a run?", "then summarise"])
        self.assertEqual(plain[start].strip(), "Steering: do we vary timing within a run?")
        live = tdroid_agent.pi_live_block(self.SCREEN, "what about timing?")
        self.assertEqual(live.split("\n"), [" Thinking about the runs", " Elapsed 14m 0s"])

    def test_none(self):
        plain = self.SCREEN.replace(" ↳ Alt+Up to edit all queued messages", "").split("\n")
        self.assertEqual(tdroid_agent.pi_pending(plain)[1], [])


class TestBadInput(unittest.TestCase):
    """Odd or broken transcript lines are skipped or reported, never stall the chat or a reply."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "s.jsonl")
        self.out = CaptureOut()
        self.srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=self.out)
        patcher = mock.patch.object(tdroid_agent, "log", lambda m: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, *objs, mode="w"):
        with open(self.path, mode) as f:
            for o in objs:
                f.write((o if isinstance(o, str) else json.dumps(o)) + "\n")

    def user(self, uuid, text):
        return {"type": "user", "uuid": uuid, "timestamp": "2026-11-01T00:00:00Z",
                "message": {"role": "user", "content": text}}

    def test_odd_shapes_dont_raise(self):
        self.write(
            {"type": "attachment", "uuid": "q1", "attachment": {"type": "queued_command", "origin": "human",
                                                                   "prompt": "x"}},
            {"type": "attachment", "uuid": "q2", "attachment": "not a dict"},
            {"type": "assistant", "uuid": "a1", "message": {"content": ["a string block", 5, {"type": "text", "text": "ok"}]}},
            {"type": "user", "uuid": "u1", "message": "a string message"},
            self.user("u2", "fine"),
        )
        norm = tdroid_agent.normalizer_for(self.path)
        msgs, _ = norm.read_tail(50)
        self.assertEqual([m["text"] for m in msgs], ["ok", "fine"])
        self.assertEqual(norm.line_errors, [])
        self.assertEqual(tdroid_agent.search_transcript(self.path, "fine")[0], 1)
        # pi: a message that is a string
        self.assertEqual(tdroid_agent.pi_to_claude({"type": "message", "id": "e", "message": "str"}), [])
        pi = os.path.join(self.dir, "pi.jsonl")
        with open(pi, "w") as f:
            f.write(json.dumps({"type": "session", "id": "p"}) + "\n")
            f.write(json.dumps({"type": "message", "id": "e1", "parentId": None, "message": "str"}) + "\n")
            f.write(json.dumps({"type": "message", "id": "e2", "parentId": "e1",
                                "message": {"role": "user", "content": "hi"}}) + "\n")
        msgs, _ = tdroid_agent.normalizer_for(pi).read_tail(50)
        self.assertEqual([m["text"] for m in msgs], ["hi"])
        self.assertEqual(tdroid_agent.search_transcript(pi, "hi")[0], 1)

    def open_transcript(self):
        self.srv._open_pane = "%1"
        self.srv._transcript_path = self.path
        self.srv._transcript_norm = tdroid_agent.normalizer_for(self.path)
        _, self.srv._transcript_offset = self.srv._transcript_norm.read_tail(50)

    def test_failing_line_is_skipped_and_reported_once(self):
        self.write(self.user("u1", "first"))
        self.open_transcript()
        real = tdroid_agent.TranscriptNormalizer.normalize_obj

        def flaky(norm, obj):
            if obj.get("uuid") == "bad":
                raise KeyError("boom")
            return real(norm, obj)

        with mock.patch.object(tdroid_agent.TranscriptNormalizer, "normalize_obj", flaky):
            self.write(self.user("bad", "x"), self.user("u2", "second"), mode="a")
            self.srv._poll_transcript()
            self.srv._poll_transcript()
            self.write(self.user("bad", "x"), self.user("u3", "third"), mode="a")
            self.srv._poll_transcript()
        texts = [m["text"] for e in self.out.events("messages") for m in e["messages"]]
        self.assertEqual(texts, ["second", "third"])  # nothing stalls behind the bad line
        self.assertEqual(self.out.events("error"),
                         [{"ev": "error", "error": "KeyError: 'boom'", "where": "_poll_transcript"}])

    def test_unreadable_transcript_reported_once(self):
        self.write(self.user("u1", "first"))
        self.open_transcript()
        with mock.patch.object(self.srv._transcript_norm, "read_forward_from", side_effect=PermissionError("denied")):
            for _ in range(3):
                self.srv._poll_transcript()
        self.assertEqual(len(self.out.events("error")), 1)

    def test_one_bad_transcript_doesnt_stop_activity(self):
        other = os.path.join(self.dir, "t.jsonl")
        self.write(self.user("u1", "first"))
        with open(other, "w") as f:
            f.write(json.dumps(self.user("v1", "x")) + "\n")
        self.srv._panes_cache = [{"id": "%1", "claude": {"sessionId": "s"}}, {"id": "%2", "claude": {"sessionId": "t"}}]
        self.srv._transcript_paths = {"s": self.path, "t": other}
        real = self.srv._transcripts.latest

        def latest(path):
            if path == self.path:
                raise ValueError("bad file")
            return real(path)

        self.srv._transcripts.latest = latest
        self.srv._check_claude_activity(emit=False)
        self.assertIn("%2", self.srv._pane_activity)
        self.assertEqual([e["where"] for e in self.out.events("error")], ["_check_claude_activity"])

    def test_search_always_replies(self):
        self.write(self.user("u1", "needle"))
        self.srv._panes_cache = [{"id": "%1", "claude": {"sessionId": "s"}}]
        tdroid_agent.SESSION_FILES["s"] = self.path
        self.addCleanup(tdroid_agent.SESSION_FILES.pop, "s", None)
        self.srv._op_search(7, {"query": "needle", "limit": "lots"})
        with mock.patch.object(tdroid_agent, "search_transcript", side_effect=AttributeError("x")):
            self.srv._op_search(8, {"query": "needle"})
            deadline = time.time() + 5
            while len([l for l in self.out.lines if '"id"' in l]) < 2 and time.time() < deadline:
                time.sleep(0.02)
        replies = {r["id"]: r for r in map(json.loads, self.out.lines) if "id" in r}
        self.assertFalse(replies[7]["ok"])
        self.assertEqual((replies[8]["ok"], replies[8]["results"]), (True, []))


class TestHistoryOp(unittest.TestCase):
    """`history` runs off the request thread, always replies, and reports `more` as it is."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "h.jsonl")
        with open(self.path, "w") as f:
            for i in range(3):
                f.write(json.dumps({"type": "user", "uuid": f"u{i}", "message": {"content": f"m{i}"}}) + "\n")
        tdroid_agent.SESSION_FILES["h"] = self.path
        self.addCleanup(tdroid_agent.SESSION_FILES.pop, "h", None)
        self.out = CaptureOut()
        self.srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=self.out)
        self.srv._panes_cache = [{"id": "%1", "claude": {"sessionId": "h", "transcript": True}}]

    def replies(self, n):
        deadline = time.time() + 5
        while time.time() < deadline:
            got = {r["id"]: r for r in map(json.loads, list(self.out.lines)) if "id" in r}
            if len(got) >= n:
                return got
            time.sleep(0.02)
        self.fail("no reply")

    def test_history(self):
        self.srv._op_history(1, {"pane": "%1"})
        self.srv._op_history(2, {"pane": "%1", "limit": 2})
        self.srv._op_history(3, {"pane": "%1", "limit": "x"})
        self.srv._op_history(4, {"pane": "%9"})
        r = self.replies(4)
        self.assertEqual(([m["text"] for m in r[1]["messages"]], r[1]["more"]), (["m0", "m1", "m2"], False))
        self.assertEqual(([m["text"] for m in r[2]["messages"]], r[2]["more"]), (["m1", "m2"], True))
        self.assertFalse(r[3]["ok"])
        self.assertEqual((r[4]["messages"], r[4]["more"]), ([], False))

    def test_session_name_partial_line(self):
        """A title line still being written is read once it is complete."""
        line = json.dumps({"type": "custom-title", "customTitle": "named"})
        with open(self.path, "a") as f:
            f.write(line[:10])
        self.assertIsNone(tdroid_agent.get_session_name("h", self.path))
        with open(self.path, "a") as f:
            f.write(line[10:] + "\n")
        self.assertEqual(tdroid_agent.get_session_name("h", self.path), "named")


class TestSharedCwd(unittest.TestCase):
    """Two agents in one directory with no registry entry must not both get the same session file."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def session(self, sid, stamp):
        path = os.path.join(self.dir, f"{sid}.jsonl")
        with open(path, "w") as f:
            f.write(json.dumps({"type": "user", "uuid": "u", "timestamp": stamp,
                                "message": {"role": "user", "content": "x"}}) + "\n")
        tdroid_agent.SESSION_FILES[sid] = path
        self.addCleanup(tdroid_agent.SESSION_FILES.pop, sid, None)
        return path

    def pane(self, pid_, sid, agent_pid=None, exact=False):
        info = {"sessionId": sid, "name": "n", "transcript": True, "state": "idle", "harness": "pi"}
        info.update({"_exact": True} if exact else {"_pid": agent_pid})
        return {"id": pid_, "claude": info}

    def run_pass(self, panes, starts):
        with mock.patch.object(tdroid_agent, "_proc_start_time", lambda pid: starts.get(pid)), \
                mock.patch.object(tdroid_agent, "get_state_from_screen", lambda pane, h="claude": "screen"):
            tdroid_agent.one_pane_per_transcript(panes)
        return [p["id"] for p in panes if p["claude"]["transcript"]]

    def test_latest_started_before_the_file_wins(self):
        self.session("s", "2026-11-10T12:00:10Z")
        t = tdroid_agent._iso_to_epoch("2026-11-10T12:00:10Z")
        panes = [self.pane("%1", "s", 101), self.pane("%2", "s", 102), self.pane("%3", "s", 103)]
        # %2 started last before the file; %3 started after it was begun, so it can't have written it
        self.assertEqual(self.run_pass(panes, {101: t - 60, 102: t - 5, 103: t + 30}), ["%2"])
        loser = panes[0]["claude"]
        self.assertEqual((loser["sessionId"], loser["name"], loser["state"]), (None, None, "screen"))
        self.assertNotIn("_pid", panes[0])

    def test_all_started_after_the_file_and_unknown_starts(self):
        self.session("s", "2026-11-10T12:00:10Z")
        t = tdroid_agent._iso_to_epoch("2026-11-10T12:00:10Z")
        panes = [self.pane("%4", "s", 104), self.pane("%5", "s", 105), self.pane("%6", "s", None)]
        self.assertEqual(self.run_pass(panes, {104: t + 50, 105: t + 20}), ["%5"])
        panes = [self.pane("%8", "s", None), self.pane("%7", "s", None)]
        self.assertEqual(self.run_pass(panes, {}), ["%7"])  # same answer every poll

    def test_registry_match_keeps_its_file(self):
        self.session("s", "2026-11-10T12:00:10Z")
        t = tdroid_agent._iso_to_epoch("2026-11-10T12:00:10Z")
        panes = [self.pane("%1", "s", 101), self.pane("%2", "s", exact=True)]
        self.assertEqual(self.run_pass(panes, {101: t - 1}), ["%2"])

    def test_different_files_untouched(self):
        self.session("s", "2026-11-10T12:00:10Z")
        self.session("t", "2026-11-10T12:00:10Z")
        panes = [self.pane("%1", "s", 101), self.pane("%2", "t", 102)]
        self.assertEqual(self.run_pass(panes, {}), ["%1", "%2"])

    def test_two_claudes_in_one_directory(self):
        """End to end: two `claude` processes (sleep under that name) with one HOME and cwd; the
        transcript, begun after both started, goes to the one started last."""
        kill_test_server()
        self.addCleanup(kill_test_server)
        cwd, home, bindir = (os.path.join(self.dir, n) for n in ("proj", "home", "bin"))
        for d in (cwd, home, bindir):
            os.makedirs(d)
        os.symlink(shutil.which("sleep"), os.path.join(bindir, "claude"))
        cmd = f"exec env HOME={home} {bindir}/claude 60"
        tmux("new-session", "-d", "-s", "c", "-x", "80", "-y", "24", "-c", cwd, cmd)
        time.sleep(1.2)
        second = tmux("new-window", "-t", "c:", "-c", cwd, "-P", "-F", "#{pane_id}", cmd).strip()
        time.sleep(0.3)
        proj = os.path.join(home, ".claude", "projects", re.sub(r"[^A-Za-z0-9]", "-", cwd))
        os.makedirs(proj)
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with open(os.path.join(proj, "sess-1.jsonl"), "w") as f:
            f.write(json.dumps({"type": "user", "uuid": "u", "timestamp": stamp,
                                "message": {"role": "user", "content": "x"}}) + "\n")
        panes = [p for p in tdroid_agent.list_panes() if p["claude"]]
        self.assertEqual(len(panes), 2)
        self.assertEqual([p["id"] for p in panes if p["claude"]["transcript"]], [second])
        self.assertTrue(all("_pid" not in p["claude"] and "_exact" not in p["claude"] for p in panes))

    def test_cwd_scan_reads_each_file_once(self):
        old = tdroid_agent.CLAUDE_DIR
        tdroid_agent.CLAUDE_DIR = self.dir
        self.addCleanup(setattr, tdroid_agent, "CLAUDE_DIR", old)
        proj = os.path.join(self.dir, "projects", "-p")
        os.makedirs(proj)
        for sid, cwd in (("a", "/p"), ("b", "/q")):
            with open(os.path.join(proj, f"{sid}.jsonl"), "w") as f:
                f.write(json.dumps({"type": "summary"}) + "\n" + json.dumps({"type": "user", "cwd": cwd}) + "\n")
        self.assertEqual(tdroid_agent.find_transcript_by_cwd("/p")[1], "a")
        self.assertEqual(tdroid_agent.find_transcript_by_cwd("/q")[1], "b")
        with mock.patch("builtins.open", side_effect=AssertionError("re-read")):
            self.assertEqual(tdroid_agent.find_transcript_by_cwd("/p")[1], "a")
            self.assertEqual(tdroid_agent.find_transcript_by_cwd("/q")[1], "b")


class TestScreenStream(unittest.TestCase):
    """The open pane's screen and scrollback stay exact while output pours in."""

    def setUp(self):
        kill_test_server()
        self.addCleanup(kill_test_server)
        tmux("new-session", "-d", "-s", "st", "-x", "80", "-y", "10", "bash --norc --noprofile")
        self.pane = tmux("list-panes", "-t", "st", "-F", "#{pane_id}").strip()
        self.out = CaptureOut()
        self.srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=self.out)
        self.srv._open_pane = self.pane
        patcher = mock.patch.object(tdroid_agent, "log", lambda m: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_scrollback_exact_under_fast_output(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        script = os.path.join(d, "count.py")
        with open(script, "w") as f:  # lines keep scrolling off while the helper captures
            f.write("import time\nfor i in range(1, 1501):\n    print(i, flush=True)\n"
                    "    if i % 3 == 0: time.sleep(0.002)\nprint('end')\n")
        tmux("send-keys", "-t", self.pane, f"clear; python3 -I {script}", "Enter")
        deadline = time.time() + 15
        while time.time() < deadline:
            self.srv._poll_screen()
            if any(l.strip() == "end" for l in (self.out.events("screen") or [{"text": ""}])[-1]["text"].splitlines()):
                break
        history = []
        for ev in self.out.events("screen"):
            if ev.get("historyReset"):
                history = ev["history"].splitlines()
            history += (ev.get("historyAppend") or "").splitlines()
        plain = [tdroid_agent.ANSI_RE.sub("", l).strip() for l in history + ev["text"].splitlines()]  # chunks start with a reset
        nums = [int(l) for l in plain if l.isdigit()]
        self.assertTrue(nums and nums[-1] == 1500)
        self.assertEqual(nums, list(range(nums[0], 1501)))  # no line lost or repeated
        chunks = [ev.get("historyAppend") or ev.get("history") for ev in self.out.events("screen")]
        chunks = [c for c in chunks if c]  # under fast output they may all be resets
        self.assertTrue(chunks and all(c.startswith("\x1b[0m") for c in chunks))  # each chunk from the defaults

    def test_intro_once_the_agent_is_recognised(self):
        """A fresh agent's screen doesn't change once drawn: when the pane refresh recognises the
        agent after the first screen event, the screen goes out again, now with the intro card."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        with open(os.path.join(d, "intro.txt"), "w") as f:
            f.write(">_ OpenAI Codex (v0.172.0)\n/home/user/project\n\n› Ask Codex to do anything\n"
                    "  GPT-6-Astra max · /home/user/project\n")
        tmux("send-keys", "-t", self.pane, f"clear; cat {d}/intro.txt", "Enter")
        deadline = time.time() + 5
        while time.time() < deadline and "OpenAI Codex" not in tmux("capture-pane", "-p", "-t", self.pane):
            time.sleep(0.1)
        time.sleep(0.3)
        self.srv._poll_screen()
        self.assertIsNone(self.out.events("screen")[-1]["intro"])
        self.srv._poll_screen()
        self.assertEqual(len(self.out.events("screen")), 1)  # nothing changed
        self.srv._panes_cache = [{"id": self.pane, "claude": {"harness": "codex", "sessionId": None}}]
        self.srv._poll_screen()
        screens = self.out.events("screen")
        self.assertEqual((len(screens), screens[-1]["intro"]["agent"]), (2, "Codex"))

    def test_agent_leaving_the_foreground_lists_the_panes_at_once(self):
        """^C ^C on Claude: the app kept the chat view until the next 5 s refresh."""
        snap = lambda cmd: {**tdroid_agent.snapshot_pane(self.pane), "cmd": cmd}
        polls = [("claude", False), ("claude", False), ("bash", True)]
        self.srv._panes_cache = [{"id": self.pane, "claude": {"harness": "claude"}}]
        for cmd, due in polls:
            with mock.patch.object(tdroid_agent, "snapshot_pane", return_value=snap(cmd)):
                self.srv._poll_screen()
            self.assertEqual(self.srv._panes_due, due, cmd)
        self.srv._panes_due, self.srv._panes_cache = False, [{"id": self.pane, "claude": None}]
        with mock.patch.object(tdroid_agent, "snapshot_pane", return_value=snap("vim")):
            self.srv._poll_screen()
        self.assertFalse(self.srv._panes_due)  # a shell pane running a command: the usual refresh
        self.assertEqual(tdroid_agent.snapshot_pane(self.pane)["cmd"], tmux("display-message", "-p", "-t", self.pane, "#{pane_current_command}").strip())

    def test_dead_pane_backs_off(self):
        self.srv._poll_screen()
        self.assertEqual(len(self.out.events("screen")), 1)
        tmux("new-session", "-d", "-s", "keep")  # keeps the server up
        tmux("kill-pane", "-t", self.pane)
        for _ in range(3):
            self.srv._poll_screen()
        self.assertGreaterEqual(self.srv._screen_interval, 2)
        self.assertEqual(self.out.events("error"), [])  # a closed pane isn't an error: the app shows it's gone
        self.srv._screen_failing = False
        with mock.patch.object(tdroid_agent, "snapshot_pane", side_effect=RuntimeError("tmux error (1): no server running")):
            self.srv._poll_screen()
        self.assertEqual([e["where"] for e in self.out.events("error")], ["_poll_screen"])  # other failures still are


class TestIntroWhileChatEmpty(unittest.TestCase):
    """screen.intro is set while the open pane's chat is empty: no session file yet, or one with no
    messages yet (Claude 2.1.332 writes its new file at once after /clear: meta lines and the hidden
    /clear command). Seen: "Loading…" and no intro card until the next message."""

    def test_intro_after_clear(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "s.jsonl")
        with open(path, "w") as f:
            f.write(json.dumps({"type": "user", "uuid": "m1", "parentUuid": None, "isMeta": True,
                                "message": {"role": "user", "content": "<local-command-caveat>Caveat</local-command-caveat>"}}) + "\n")
            f.write(json.dumps({"type": "user", "uuid": "m2", "parentUuid": "m1",
                                "message": {"role": "user", "content": "<command-name>/clear</command-name>"}}) + "\n")
        screen = "\n".join([" ▐▛███▛█   Claude Code v2.1.332", "▝▜██████▀  Opus 5.5 with high effort · Claude Max",
                            " ▝▝   ▝▝   ~/proj", "", "─" * 40, "❯ ", "─" * 40, "  ⏵⏵ auto mode on (shift+tab to cycle)"])
        snap = {"text": screen, "width": 80, "height": 24, "cursor": {"x": 0, "y": 0}, "prompt": None,
                "status": None, "alt": True, "mouse": False, "historySize": 0, "historyLimit": 0}
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        srv._panes_cache = [{"id": "%1", "claude": {"sessionId": "s1", "transcript": True}}]
        srv._open_pane = "%1"
        with mock.patch.object(tdroid_agent, "find_transcript", return_value=path), \
                mock.patch.object(tdroid_agent, "snapshot_pane", return_value=snap):
            srv._attach_transcript()
            srv._poll_screen()
            srv._poll_screen()
            with open(path, "a") as f:
                f.write(json.dumps({"type": "user", "uuid": "u1", "parentUuid": "m2", "message": {"role": "user", "content": "hi"}}) + "\n")
            srv._poll_transcript()
            srv._poll_screen()
        self.assertEqual(out.events("messages")[0]["messages"], [])
        self.assertEqual([(s["intro"] or {}).get("version") for s in out.events("screen")], ["2.1.332", None])


class TestStateReuse(unittest.TestCase):
    """The 5 s state check uses the states list_panes just read instead of capturing every screen again."""

    def test_states_from_the_refresh(self):
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        states = iter(["idle", "working"])

        def fake_list(session=None):
            return [{"id": "%1", "activity": 0, "claude": {"sessionId": "s", "state": next(states)}}]

        with mock.patch.object(tdroid_agent, "list_panes", fake_list), \
                mock.patch.object(tdroid_agent, "get_session_state", side_effect=AssertionError("captured again")):
            for _ in range(2):
                srv._refresh_panes()
                srv._check_states()
        self.assertEqual([(e["state"], e["prev"]) for e in out.events("state")], [("working", "idle")])
        with mock.patch.object(tdroid_agent, "get_session_state", return_value="waiting") as gs, \
                mock.patch.object(tdroid_agent, "tmux_run", return_value=""):
            srv._check_states()  # no refresh since: read here
        self.assertEqual(gs.call_count, 1)
        self.assertEqual(out.events("state")[-1]["state"], "waiting")


class TestActivityFile(unittest.TestCase):
    """Saving activity merges with what other helpers saved, and a tmux restart resets it."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for name, value in (("ACTIVITY_FILE", os.path.join(self.dir, "activity.json")),
                            ("tmux_server_start", lambda: self.server)):
            patcher = mock.patch.object(tdroid_agent, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = "S1"
        self.out = CaptureOut()
        self.srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=self.out)
        self.srv._load_activity()

    def saved(self):
        with open(tdroid_agent.ACTIVITY_FILE) as f:
            return json.load(f)

    def test_merge_keeps_newer_times(self):
        with open(tdroid_agent.ACTIVITY_FILE, "w") as f:  # a newer helper's save
            json.dump({"server": "S1", "panes": {"%1": {"t": 200, "h": "theirs", "alt": False, "s": 150},
                                                 "%2": {"t": 50, "h": "x", "alt": True, "s": 40}}}, f)
        self.srv._pane_activity = {"%1": 100, "%3": 10}
        self.srv._sweeper._hashes["%1"], self.srv._sweeper.seen["%1"] = "ours", 300  # looked later
        self.srv._save_activity(force=True)
        panes = self.saved()["panes"]
        self.assertEqual((panes["%1"]["t"], panes["%1"]["h"]), (200, "ours"))
        self.assertEqual(panes["%2"]["t"], 50)
        self.assertEqual(panes["%3"]["t"], 10)
        self.assertEqual(self.saved()["server"], "S1")

    def test_other_servers_file_is_replaced(self):
        with open(tdroid_agent.ACTIVITY_FILE, "w") as f:
            json.dump({"server": "S0", "panes": {"%1": {"t": 999}}}, f)
        self.srv._pane_activity = {"%1": 5}
        self.srv._save_activity(force=True)
        self.assertEqual(self.saved()["panes"]["%1"]["t"], 5)

    def test_concurrent_saves(self):
        self.srv._pane_activity = {"%1": 1}
        errors = []

        def save():
            try:
                for _ in range(30):
                    self.srv._save_activity(force=True)
            except Exception as e:  # pragma: no cover - the failure being tested for
                errors.append(e)
        threads = [threading.Thread(target=save) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.saved()["panes"]["%1"]["t"], 1)
        self.assertEqual(sorted(os.listdir(self.dir)), ["activity.json", "activity.json.lock"])

    def test_tmux_restart_resets_activity(self):
        self.srv._pane_activity, self.srv._live = {"%1": 5}, {"%1"}
        self.srv._sweeper._hashes["%1"] = "old"
        self.server = "S2"
        new = [{"id": "%1", "activity": 77, "claude": None}]
        with mock.patch.object(tdroid_agent, "list_panes", lambda session=None: [dict(p) for p in new]):
            self.srv._panes_cache = [dict(new[0], activity=5)]
            self.srv._refresh_panes()
        self.assertEqual(self.srv._pane_activity, {"%1": 77})
        self.assertEqual(self.srv._live, set())
        self.assertIsNone(self.srv._sweeper.hash_of("%1"))
        self.assertEqual(len(self.out.events("panes")), 1)
        self.srv._save_activity(force=True)
        self.assertEqual(self.saved()["server"], "S2")


class TestSendBuffer(unittest.TestCase):
    """`send` pastes through a buffer of this helper's own, and never leaves one behind."""

    def test_buffer_name_and_cleanup(self):
        kill_test_server()
        self.addCleanup(kill_test_server)
        tmux("new-session", "-d", "-s", "sb", "-x", "80", "-y", "24", "cat")
        pane = tmux("list-panes", "-t", "sb", "-F", "#{pane_id}").strip()
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        loads = []
        real = tdroid_agent.tmux_run

        def spy(*args, **kw):
            if args[0] == "load-buffer":
                loads.append(args[2])
            return real(*args, **kw)

        with mock.patch.object(tdroid_agent, "tmux_run", spy):
            srv._handle_request(json.dumps({"id": 1, "op": "send", "pane": pane, "text": "hi", "enter": False}))
            srv._drain_inputs()
            srv._handle_request(json.dumps({"id": 2, "op": "send", "pane": "%99", "text": "lost", "enter": False}))
            srv._drain_inputs()
        replies = {r["id"]: r for r in map(json.loads, out.lines) if "id" in r}
        self.assertTrue(replies[1]["ok"])
        self.assertFalse(replies[2]["ok"])
        self.assertEqual(loads, [f"tdroid-paste-{os.getpid()}"] * 2)
        self.assertEqual(tmux("list-buffers", "-F", "#{buffer_name}").split(), [])


INPUT_RECORDER = r"""
import os, sys, tty
tty.setraw(0)
sys.stdout.write("\x1b[?2004hready")
sys.stdout.flush()
with open(sys.argv[1], "ab", buffering=0) as f:
    while True:
        f.write(os.read(0, 1024))
"""


class TestInputDelivery(unittest.TestCase):
    """What a pane's program receives, byte for byte: a raw-mode recorder with bracketed paste on."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        kill_test_server()
        self.addCleanup(kill_test_server)
        self.out, script = os.path.join(self.dir, "out"), os.path.join(self.dir, "rec.py")
        with open(script, "w") as f:
            f.write(INPUT_RECORDER)
        tmux("new-session", "-d", "-s", "in", "-x", "80", "-y", "24", f"exec python3 -I {script} {self.out}")
        self.pane = tmux("list-panes", "-t", "in", "-F", "#{pane_id}").strip()
        wait_for_text(self.pane, "ready")

    def agent(self, **env):
        ag = AgentProcess(env)
        self.addCleanup(ag.kill)
        ag.read_until(lambda o: o.get("ev") == "panes", timeout=10)
        return ag

    def received(self, end):
        """The bytes the program got, once they end with `end` (or after 5 s)."""
        deadline = time.time() + 5
        while True:
            with open(self.out, "rb") as f:
                got = f.read()
            if got.endswith(end) or time.time() > deadline:
                return got
            time.sleep(0.05)

    def test_multi_line_send_is_one_bracketed_paste(self):
        ag = self.agent()
        ag.send({"id": 1, "op": "send", "pane": self.pane, "text": "one\ntwo", "enter": True})
        self.assertEqual(self.received(b"~\r"), b"\x1b[200~one\rtwo\x1b[201~\r")

    def test_order_across_ops(self):
        """send, type, keys: the pane gets them in the order they came, not the slow ones last."""
        ag = self.agent()
        want = b""
        for i in range(8):
            ag.send({"id": 1, "op": "type", "pane": self.pane, "text": f"a{i}"})
            ag.send({"id": 2, "op": "keys", "pane": self.pane, "keys": ["BSpace"]})
            ag.send({"id": 3, "op": "type", "pane": self.pane, "text": "b"})
            ag.send({"id": 4, "op": "send", "pane": self.pane, "text": "s", "enter": True})
            want += b"a%d\x7fb\x1b[200~s\x1b[201~\r" % i
        ag.send({"id": 5, "op": "type", "pane": self.pane, "text": "END"})
        self.assertEqual(self.received(b"END"), want + b"END")

    def test_semicolon_and_half_an_emoji(self):
        """tmux reads an argument's trailing `;` as the end of its command; a lone surrogate isn't UTF-8."""
        ag = self.agent()
        for i, text in enumerate(("a", ";", "b;", "c\\;", "\ud83d", "\ud83d\ude00")):
            ag.send({"id": i, "op": "type", "pane": self.pane, "text": text})
        ag.send({"id": 7, "op": "keys", "pane": self.pane, "keys": [";", "x;"]})
        ag.send({"id": 8, "op": "send", "pane": self.pane, "text": "p\ud83d;", "enter": False})
        self.assertEqual(self.received(b"\x1b[201~").decode(), "a;b;c\\;\ufffd\U0001f600;x;\x1b[200~p\ufffd;\x1b[201~")

    def test_sent_when_the_link_closes_right_after(self):
        ag = self.agent()
        for i in range(3):
            ag.send({"id": i, "op": "send", "pane": self.pane, "text": f"m{i}", "enter": True})
        ag.close(timeout=15)
        self.assertEqual(self.received(b"m2\x1b[201~\r"), b"".join(b"\x1b[200~m%d\x1b[201~\r" % i for i in range(3)))

    def test_sent_when_stdout_closed_first(self):
        """A dropped link can close the helper's stdout before its stdin has been read to the end."""
        ag = subprocess.Popen([sys.executable, AGENT_SCRIPT, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(ag.wait)
        self.addCleanup(ag.kill)
        while json.loads(ag.stdout.readline())["ev"] != "panes":
            pass
        ag.stdout.close()
        for req in ({"id": 1, "op": "ping"}, {"id": 2, "op": "send", "pane": self.pane, "text": "late", "enter": False}):
            ag.stdin.write(json.dumps(req) + "\n")
            ag.stdin.flush()
            time.sleep(0.3)
        ag.stdin.close()
        self.assertEqual(self.received(b"\x1b[201~"), b"\x1b[200~late\x1b[201~")

    def test_sent_before_a_signal_ends_the_helper(self):
        """SIGTERM and the idle timeout leave through the same _leave."""
        ag = self.agent()
        for i in range(3):
            ag.send({"id": i, "op": "send", "pane": self.pane, "text": f"m{i}", "enter": True})
        ag.read_until(lambda o: o.get("id") == 0, timeout=5)
        ag.proc.send_signal(signal.SIGTERM)
        self.assertEqual(ag.proc.wait(timeout=15), 0)
        self.assertEqual(self.received(b"m2\x1b[201~\r"), b"".join(b"\x1b[200~m%d\x1b[201~\r" % i for i in range(3)))


class TestPiLiveAccumulation(unittest.TestCase):
    """pi's live turn: rows that scroll off its screen are kept, and its own wrapping is undone."""

    def merge(self, polls):
        acc, start = [], 0
        for w in polls:
            acc, start = tdroid_agent.pi_merge_live(acc, w, start)
        return acc

    def test_merge_sliding_window(self):
        rows = [f" row {i}" for i in range(30)]
        self.assertEqual(self.merge([rows[s:s + 10] for s in range(21)]), rows)

    def test_merge_scroll_of_several_rows(self):
        rows = [f" row {i}" for i in range(30)]
        self.assertEqual(self.merge([rows[0:10], rows[4:14], rows[12:22], rows[20:30]]), rows)

    def test_merge_growing_last_row(self):
        self.assertEqual(self.merge([[" a", " b", " c", " d par"], [" b", " c", " d partial line", " e"]]),
                         [" a", " b", " c", " d partial line", " e"])

    def test_merge_redrawn_bottom_rows_are_replaced(self):
        """pi redraws the block it is writing (markdown styled once a span closes): the bottom rows
        change text, not just grow. They're replaced, not appended as a second copy (seen on a real
        pi: every section duplicated 2-5 times)."""
        polls = [[" ## Section 1", "", " Para has **bold wor"],
                 [" ## Section 1", "", " Para has bold words that", " span a while"],
                 ["", " Para has bold words that", " span a while", "", " - item a"]]
        self.assertEqual(self.merge(polls),
                         [" ## Section 1", "", " Para has bold words that", " span a while", "", " - item a"])

    def test_merge_redrawn_top_row_tolerated(self):
        """One of the top rows redrawn too (a table finishing): 2 of 3 agreeing still lines up."""
        polls = [[" | a | b |", " |---|---|", " | x | y |", " more"],
                 [" | a | b |", " ├───┼───┤", " | x | y |", " more", " next"]]
        self.assertEqual(self.merge(polls), [" | a | b |", " ├───┼───┤", " | x | y |", " more", " next"])

    def test_merge_no_overlap_keeps_everything(self):
        """A burst that scrolled past a whole window: nothing dropped, a gap row between."""
        old = [f" old {i}" for i in range(10)]
        self.assertEqual(self.merge([old, [" new 0", " new 1", " new 2"]]), old + [" …", " new 0", " new 1", " new 2"])

    def test_merge_repeated_rows_prefer_the_least_scroll(self):
        self.assertEqual(self.merge([[" same", " same", " x"], [" same", " same", " x", " y"]]),
                         [" same", " same", " x", " y"])

    def test_colours_at_a_cut(self):
        """capture-pane -e sets a colour once and carries it over the rows after: a block cut at a
        row gets the codes in effect there, and a window merged after coloured rows starts reset."""
        lines = ["\x1b[1m\x1b[34m> hi", "  wrapped", "\x1b[0m  reply", "\x1b[0;2mdim", "  more dim"]
        self.assertEqual([tdroid_agent._sgr_at(lines, i) for i in range(5)],
                         ["", "\x1b[1m\x1b[34m", "\x1b[1m\x1b[34m", "", "\x1b[0;2m"])
        acc, start = tdroid_agent.pi_merge_live([" a", "\x1b[1m b", " c"], [" c", " d"])
        self.assertEqual((acc, start), ([" a", "\x1b[1m b", "\x1b[0m c", " d"], 2))
        acc, _ = tdroid_agent.pi_merge_live(["\x1b[1m old"], [" new"])
        self.assertEqual(acc, ["\x1b[1m old", "\x1b[0m …", " new"])

    def test_agy_long_reply(self):
        """A reply taller than the screen, from a real agy's screens (agy 1.5.8): the 60 lines once
        each, none of your message's rows, and none drawn in its bold blue (seen: the echo's
        wrapped tail repeated in the bubble, and the lines after it all bold blue)."""
        with open(os.path.join(AGY_FIXTURES, "live-long.frames")) as f:
            frames = [fr.split("\n", 1)[1].rstrip("\n") for fr in f.read().split("=== frame ")[1:]]
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=CaptureOut())
        srv._transcript_norm = tdroid_agent.AgyNormalizer("/nonexistent")
        srv._transcript_norm.last_user = ("Without using any tools, write 60 numbered lines, each like: N. a plain "
                                          "sentence of about twelve words about the sea. No preamble.")
        for fr in frames:
            live = srv._pi_live({"text": fr, "width": 100}, "agy")
        rows = live.split("\n")
        plain = [tdroid_agent.ANSI_RE.sub("", r).strip() for r in rows]
        self.assertEqual([r.split(".")[0] for r in plain], [str(i) for i in range(1, 61)])
        self.assertEqual([tdroid_agent._sgr_at(rows, i) for i in range(len(rows))], [""] * 60)  # default colours throughout

    def test_reflow(self):
        w = 30  # text width 28
        rows = [" The quick brown fox jumps",   # 26 + " over" = 31 > 28: wrapped
                " over the lazy dog.",
                "",
                " Short line.",                 # "Next" would have fitted: a real break
                " Next paragraph.",
                " - a list item that is long",  # 27 + " and" > 28
                "   and continues here",
                " \x1b[2mdim text that goes on\x1b[0m",   # 22 + " and" = 26 <= 28: kept
                " \x1b[2mand on\x1b[0m"]
        out = [tdroid_agent.ANSI_RE.sub("", r) for r in tdroid_agent.pi_reflow(rows, w)]
        self.assertEqual(out, [" The quick brown fox jumps over the lazy dog.", "", " Short line.", " Next paragraph.",
                               " - a list item that is long and continues here", " dim text that goes on", " and on"])

    def test_reflow_keeps_tables_and_code(self):
        """Table/box rows and code lines are full-width rows too, but they aren't wrapped prose."""
        w = 40  # text width 38
        table = [" | Name             | Value              |",
                 " | ---------------- | ------------------ |",
                 " | alpha            | first              |",
                 " ┌──────────────────────────────────────┐",
                 " │ boxed text that fills the whole box  │",
                 " └──────────────────────────────────────┘"]
        self.assertEqual(tdroid_agent.pi_reflow(table, w), table)
        code = [" const total = computeTotal(items, tax);",   # 39 > 38 once "return" is added
                " return total;",
                " if (total > limit && notified == false) {",
                " notify(total);",
                " ```",
                " ```"]
        self.assertEqual(tdroid_agent.pi_reflow(code, w), code)

    def test_reflow_codex_lists(self):
        """Codex uses the whole width and goes on under a list item's text: "• 1. " (a reply's first
        item) at column 5, items 10 and up one column short of theirs (rows from a real codex-cli
        0.172 screen, 100 wide). Nested bullets and the next item stay rows of their own."""
        rows = ["• 1. A sea otter floats on its back and balances a stone on its chest, where it can crack a mussel",
                "     without losing the pieces.",
                "  42. A common swift spends much of the year in flight, catching airborne insects and drinking by",
                "     skimming low enough to touch its bill to water.",
                "  43. A fiddler crab waves its oversized claw near the entrance to its burrow while its smaller claw",
                "     remains available for picking food from sediment.",
                "  50. A pufferfish draws water into its expandable stomach when threatened, swelling until its",
                "     widened body becomes difficult for a predator to grasp or swallow.",
                "      • NOTE Inflation changes the fish’s outline within seconds.",
                "  51. A praying mantis sways gently on its perch, then snaps its spined front legs shut around an",
                "     insect that has wandered within striking distance."]
        out = tdroid_agent.pi_reflow(rows, 100, tdroid_agent.REFLOW_MARGIN["codex"])
        self.assertEqual([r.split(".")[0].strip() for r in out], ["• 1", "42", "43", "50", "• NOTE Inflation changes the fish’s outline within seconds", "51"])
        self.assertTrue(out[0].endswith("crack a mussel without losing the pieces."))
        self.assertTrue(out[1].endswith("drinking by skimming low enough to touch its bill to water."))
        # a word that would have fitted in the full width: a real break, even near the edge
        self.assertEqual(len(tdroid_agent.pi_reflow(["x" * 96, "to x"], 100, 0)), 2)

    def test_reflow_agy(self):
        """agy wraps 3 columns short of the width, and its list items go on at their own indent:
        the next item is never joined to one that ends near the edge (seen: "…prey. 8. Deep …")."""
        row = "  " + " ".join(["wordy"] * 25) + " a"
        self.assertEqual(len(row), 153)
        self.assertEqual(len(tdroid_agent.pi_reflow([row, "  over the lazy dog"], 160, 3)), 1)  # "over" would end at 158
        short = "  " + " ".join(["wordy"] * 24) + " abcd"
        self.assertEqual(len(short), 150)
        self.assertEqual(len(tdroid_agent.pi_reflow([short, "  over the lazy dog"], 160, 3)), 2)  # it would have fitted
        item7 = "  7. Curious red foxes step silently through dry fallen leaves while searching for morning prey."
        self.assertEqual(len(item7), 96)
        rows = [item7, "  8. Deep twisting roots anchor towering trunks firmly into rich dark soil beneath our feet."]
        self.assertEqual(tdroid_agent.pi_reflow(rows, 100, 3), rows)
        wrapped = ["  7. Curious red foxes step silently through dry fallen leaves while searching for the morning",
                   "  prey at dawn."]
        self.assertEqual(len(tdroid_agent.pi_reflow(wrapped, 100, 3)), 1)

    def test_reflow_keeps_colours(self):
        rows = [" \x1b[2mabcdefghij klmnopqrst\x1b[0m   ", " \x1b[2muvw\x1b[0m"]
        out = tdroid_agent.pi_reflow(rows, 24)  # width 22: 21 + 1 + 3 > 22
        self.assertEqual(len(out), 1)
        self.assertEqual(tdroid_agent.ANSI_RE.sub("", out[0]), " abcdefghij klmnopqrst uvw")
        self.assertIn("\x1b[2muvw", out[0])


class TestPastedContent(unittest.TestCase):
    """Claude's <pasted_content> wrapper tags don't show in chat or in the queued list."""

    def test_tags_removed(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "s.jsonl")
        text = 'look:\n\n<pasted_content id="415a">\nline one\nline two\n</pasted_content id="415a">'
        with open(path, "w") as f:
            f.write(json.dumps({"type": "user", "uuid": "u1", "parentUuid": None, "message": {"role": "user", "content": text}}) + "\n")
            f.write(json.dumps({"type": "queue-operation", "operation": "enqueue",
                                "content": '<pasted_content id="9f0c">\nqueued paste\n</pasted_content id="9f0c">'}) + "\n")
        n = tdroid_agent.normalizer_for(path)
        msgs, _ = n.read_tail(50)
        self.assertEqual(msgs[0]["text"], "look:\n\nline one\nline two")
        self.assertEqual(n.queued, ["queued paste"])
        self.assertEqual(tdroid_agent.clean_user_text("plain <b>text</b>"), "plain <b>text</b>")


class TestResumedSessionActivity(unittest.TestCase):
    """A resumed sandboxed pi (new process, same session id) gets a new file path; activity follows it."""

    def write(self, path, ts):
        with open(path, "w") as f:
            f.write(json.dumps({"type": "session", "version": 3, "id": "s1", "cwd": "/x"}) + "\n")
            f.write(json.dumps({"type": "message", "id": "e1", "parentId": None, "timestamp": ts,
                                "message": {"role": "user", "content": "hello"}}) + "\n")

    def test_path_change(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        old, new = os.path.join(d, "old.jsonl"), os.path.join(d, "new.jsonl")
        self.write(old, "2026-11-10T12:00:00.000Z")
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=CaptureOut())
        srv._panes_cache = [{"id": "%5", "activity": 0, "claude": {"sessionId": "s1", "harness": "pi", "transcript": True}}]
        self.addCleanup(tdroid_agent.SESSION_FILES.pop, "s1", None)
        tdroid_agent.SESSION_FILES["s1"] = old
        srv._check_claude_activity(emit=False)
        t1 = srv._pane_activity["%5"]
        os.remove(old)  # the old process (and its /proc/<pid>/root view) is gone
        self.write(new, "2026-11-12T12:00:00.000Z")
        tdroid_agent.SESSION_FILES["s1"] = new
        srv._check_claude_activity(emit=False)
        self.assertGreater(srv._pane_activity["%5"], t1)
        self.assertEqual(srv._pane_activity["%5"], tdroid_agent._iso_to_epoch("2026-11-12T12:00:00.000Z"))


class TestMakeDir(unittest.TestCase):
    """`make-dir` creates one folder for the folder picker, and refuses anything else."""

    def test_make_dir(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        kill_test_server()
        tmux("new-session", "-d", "-s", "m", "-x", "80", "-y", "24")
        self.addCleanup(kill_test_server)
        ag = AgentProcess()
        self.addCleanup(ag.kill)
        ag.read_lines(timeout=2, count=2)
        def call(rid, **req):
            ag.send({"id": rid, "op": "make-dir", **req})
            for l in ag.read_until(lambda o: o.get("id") == rid, timeout=3):
                o = json.loads(l)
                if o.get("id") == rid:
                    return o
        r = call(1, path=d, name="new project")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["path"], os.path.join(d, "new project"))
        self.assertTrue(os.path.isdir(r["path"]))
        self.assertIn("already exists", call(2, path=d, name="new project")["error"])
        for bad in ("", "a/b", "..", ".", "  "):
            self.assertFalse(call(3, path=d, name=bad)["ok"], bad)
        self.assertFalse(call(4, path=os.path.join(d, "missing"), name="x")["ok"])
        self.assertEqual(sorted(os.listdir(d)), ["new project"])


CLAUDE_FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "claude")


class TestAskQuestionPreview(unittest.TestCase):
    """AskUserQuestion with previews (captured from Claude Code 2.1.323): the preview box drawn beside
    the options stays out of their labels and comes back as `preview`."""

    def test_review_step_of_several_questions(self):
        """The last step of a multi-question AskUserQuestion: the arrow-framed tab row sits above the
        answers, far from the Submit / Cancel options, and there is no Esc hint."""
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "claude", "askq-review.txt")) as f:
            text = f.read()
        p = tdroid_agent.parse_prompt(text)
        self.assertEqual((p["question"], [o["label"] for o in p["options"]]), ("Review your answers", ["Submit answers", "Cancel"]))
        self.assertTrue(p["detail"].startswith("● (1) Install"))
        self.assertEqual(tdroid_agent.classify_screen_state(text, "claude"), "waiting")

    def parse(self, n):
        with open(os.path.join(CLAUDE_FIXTURES, f"askq-preview-{n}.txt")) as f:
            return tdroid_agent.parse_prompt(f.read())

    def test_short_preview(self):
        p = self.parse(1)
        self.assertEqual(p["question"], "Which fruit?")
        self.assertEqual([(o["label"], o["selected"]) for o in p["options"]],
                         [("Apple", True), ("Banana", False), ("Cherry", False)])
        self.assertEqual(p["preview"], "line one\nline two of the apple preview")

    def test_preview_taller_than_options(self):
        p = self.parse(2)
        self.assertEqual([o["label"] for o in p["options"]],
                         ["Approve this one step", "Switch to manual mode", "I will run it myself", "Skip the VM for now"])
        self.assertEqual(len(p["preview"].splitlines()), 10)
        self.assertTrue(p["preview"].startswith("cd /home/user/project/vendor/tool-v1"))

    def test_long_question_with_bars(self):
        p = self.parse(4)
        self.assertEqual(p["question"], "The classifier blocked the first boot of the test VM. Everything needed is built and "
                         "checked, and nothing ran, so the machine is unchanged until the run comes back. How do you want to proceed?")
        self.assertEqual([o["label"] for o in p["options"]], ["Approve this one run", "Switch to manual mode", "Stop here for now"])
        self.assertEqual(p["preview"], "cd /home/user/proj\nmkdir -p build/out\nrun the thing")

    def test_bottom_rows_off_the_pane(self):
        """A tall question can push "Chat about this" and the Esc hint below the pane's last row."""
        for n in (1, 2, 4):
            with open(os.path.join(CLAUDE_FIXTURES, f"askq-preview-{n}.txt")) as f:
                lines = f.read().rstrip("\n").split("\n")
            short = "\n".join(lines[:next(i for i, l in enumerate(lines) if "└" in l) + 1])
            p = tdroid_agent.parse_prompt(short)
            self.assertIsNotNone(p, n)
            self.assertTrue(p["options"][0]["selected"])

    def test_todo_list_above_an_echoed_list_is_not_a_menu(self):
        screen = "\n".join([
            " ☐ Fix the parser", " ☐ Add tests", "",
            "❯ 1. first thing", "  2. second thing", "",
            "● Done.", "", "─" * 40, "❯ ", "─" * 40, "  ⏵⏵ auto mode on"])
        self.assertIsNone(tdroid_agent.parse_prompt(screen))

    def test_codex_plan_above_an_echoed_list_is_not_a_menu(self):
        """Codex's ✔ plan rows above an echoed "› 1. … / 2. …" message (and no input box on screen)."""
        screen = "\n".join([
            "• Updated Plan", "  └ ✔ Read the parser", "    ✔ Fix the bug", "    ✔ Run the tests", "",
            "› 1. first thing", "  2. second thing", "", "• Done, both items handled.", "", "",
            "  gpt-5.5 high · 80% context left"])
        self.assertIsNone(tdroid_agent.parse_prompt(screen, "codex"))

    def test_header_far_above_the_question_is_not_a_menu(self):
        screen = "\n".join([" ☐ Fix the parser", "", "some output", "more output", "", "Which one?", "",
                             "❯ 1. first thing", "  2. second thing"])
        self.assertIsNone(tdroid_agent.parse_prompt(screen))
        near = "\n".join([" ☐ Pick", "", "Which one?", "", "❯ 1. first thing", "  2. second thing"])
        self.assertIsNotNone(tdroid_agent.parse_prompt(near))

    def test_cut_preview(self):
        """A preview taller than the box is cut by a "├─── ✂ ─── 2 lines hidden ───┤" row (Claude Code
        2.1.332): it and the bottom border stay out of the last option's description."""
        with open(os.path.join(CLAUDE_FIXTURES, "askq-preview-cut.txt")) as f:
            p = tdroid_agent.parse_prompt(f.read())
        self.assertEqual([o["label"] for o in p["options"]], ["Ocean Blue", "Ember Orange", "Moss Green"])
        self.assertTrue(all("description" not in o for o in p["options"]))
        self.assertEqual(p["preview"].split("\n")[-2:], ["| Use      | Links, buttons |", "✂ 2 lines hidden"])
        self.assertTrue(p["question"].startswith("Which colour would you like"))

    def test_cut_preview_in_a_narrow_pane(self):
        """At 45 columns the cut row wraps ("├─── ✂ ─── 21 lines", "hidden ┤"), and so does the Notes
        row: both stay out of the last option and the rows left over; the preview ends "✂ 21 lines hidden"."""
        with open(os.path.join(CLAUDE_FIXTURES, "askq-preview-narrow.txt")) as f:
            text = f.read()
        lines, preview, _ = tdroid_agent._split_preview(tdroid_agent._normalize_screen(text))
        self.assertEqual(preview[-2:], ["line 19", "✂ 21 lines hidden"])
        self.assertFalse([l for l in lines if "hidden" in l or "┘" in l or "add notes" == l.strip()])
        p = tdroid_agent.parse_prompt(text)
        self.assertEqual([o["label"] for o in p["options"]], ["Apple", "Mango", "Banana"])
        self.assertTrue(all("description" not in o for o in p["options"]))
        self.assertEqual(p["preview"].split("\n")[-1], "✂ 21 lines hidden")
        # wrapped before its dashes instead ("├─── ✂", "─── 21 lines hidden ┤")
        other = text.replace("├─── ✂ ─── 21 lines\n" + " " * 25 + "hidden ┤", "├─── ✂\n" + " " * 25 + "─── 21 lines hidden ┤")
        self.assertNotEqual(other, text)
        self.assertEqual(tdroid_agent.parse_prompt(other)["preview"].split("\n")[-1], "✂ 21 lines hidden")

    def test_option_without_preview(self):
        p = self.parse(3)
        self.assertEqual([o["label"] for o in p["options"]][3], "Skip the VM for now")
        self.assertTrue(p["options"][1]["selected"])
        self.assertNotIn("preview", p)

    def test_preview_options_need_enter(self):
        """With previews a digit only moves the highlight: each option sends its digit, then Enter
        (also while the highlighted one shows "No preview available")."""
        for n in (1, 3):
            p = self.parse(n)
            self.assertEqual([o["keys"] for o in p["options"]][:2], [["1", "Enter"], ["2", "Enter"]], n)

    def test_descriptions_apart_from_labels(self):
        """Without previews each option's description sits on the rows under its label: it goes to
        `description`, the label stays alone, and the digit alone answers (no `keys`)."""
        with open(os.path.join(CLAUDE_FIXTURES, "askq-descriptions.txt")) as f:
            p = tdroid_agent.parse_prompt(f.read())
        self.assertEqual([o["label"] for o in p["options"]], ["Apple", "Mango", "Banana", "Type something."])
        self.assertEqual(p["options"][0]["description"], "Crisp, sweet-tart, keeps the doctor away (allegedly).")
        self.assertNotIn("description", p["options"][3])
        self.assertTrue(all("keys" not in o for o in p["options"]))
        ask = {"questions": [{"question": "Which fruit do you pick?", "options": [
            {"label": "Apple", "description": "x"}, {"label": "Mango", "description": "y"},
            {"label": "Banana", "description": "z"}]}]}
        self.assertEqual(tdroid_agent.enrich_prompt(p, ask)["question"], "Which fruit do you pick?")  # labels match now

    def test_permission_option_wraps_into_its_label(self):
        """A permission dialog's long option wraps onto rows at column 5: still one label."""
        screen = "\n".join(["─" * 40, " Bash command", "", "   touch x", "", " Do you want to proceed?",
                            " ❯ 1. Yes", "   2. Yes, and don't ask again for touch commands in",
                            "     /home/user/proj", "   3. No", "", " Esc to cancel"])
        p = tdroid_agent.parse_prompt(screen)
        self.assertEqual(p["options"][1]["label"], "Yes, and don't ask again for touch commands in /home/user/proj")
        self.assertNotIn("description", p["options"][1])


class TestRewindMenus(unittest.TestCase):
    """Claude's /rewind (captured from Claude Code 2.1.332): a card and Needs you for both steps."""

    def fixture(self, name):
        with open(os.path.join(CLAUDE_FIXTURES, name)) as f:
            return f.read()

    def test_confirmation_without_esc_hint(self):
        """Its last row is "4. Never mind", with no Esc hint: the ▔ rule above the dialog makes it live."""
        text = self.fixture("rewind-confirm.txt")
        p = tdroid_agent.parse_prompt(text)
        self.assertEqual([o["label"] for o in p["options"]],
                         ["Restore conversation", "Summarize from here", "Summarize up to here", "Never mind"])
        self.assertTrue(p["options"][0]["selected"])
        self.assertNotIn("▔", p["detail"])
        self.assertEqual(tdroid_agent.classify_screen_state(text, "claude"), "waiting")
        # the row over the options is no question: the dialog's title is, and the rest is the detail
        self.assertEqual((p["question"], p["detail"].split("\n")),
                         ("Rewind", ["Restore to the point before you sent this message:", "│ Reply with just ok",
                                     "│ (1m ago)", "The conversation goes back to before this message.",
                                     "The code will be unchanged."]))

    def test_confirmation_353_code_and_warning(self):
        """Claude Code 2.1.353, code to restore: six options, and the warning drawn under them goes to the
        end of the detail (the card had cut "The code will be restored…" and never showed the warning)."""
        p = tdroid_agent.parse_prompt(self.fixture("rewind-confirm-353.txt"))
        self.assertEqual([o["label"] for o in p["options"]],
                         ["Restore code and conversation", "Restore conversation", "Restore code",
                          "Summarize from here", "Summarize up to here", "Never mind"])
        self.assertEqual(p["detail"].split("\n")[-2:],
                         ["The code will be restored +1 -1 in note.txt.",
                          "⚠ Restored files go back whole, losing later changes by anyone. Bash changes to other "
                          "files are not undone."])

    def test_list_353_current_is_an_item(self):
        """2.1.353 draws "(current)" as an item of its own, highlighted when the list opens."""
        p = tdroid_agent.parse_prompt(self.fixture("rewind-list-353.txt"))
        self.assertEqual([(o["label"][:30], o.get("description"), o["selected"]) for o in p["options"]][-2:],
                         [("Reply with only the word DELTA", "No code changes", False), ("(current)", None, True)])
        self.assertEqual(p["options"][1]["keys"], ["Up"] * 3 + ["Enter"])

    def test_summarizing_works(self):
        """"Summarize from here" summarizes inside the dialog, "✢ Summarizing…" over "esc to cancel": working
        with that busy line (it showed Needs you), and no card."""
        text = self.fixture("rewind-summarizing-353.txt")
        self.assertIsNone(tdroid_agent.parse_prompt(text))
        self.assertEqual(tdroid_agent.classify_screen_state(text, "claude"), "working")
        self.assertEqual(tdroid_agent.parse_status(text), "Summarizing…")
        self.assertIsNone(tdroid_agent.parse_status(text, "pi"))

    def test_message_list(self):
        """The first step: your messages, unnumbered, the highlighted one marked "  ❯ "; arrows + Enter pick."""
        text = self.fixture("rewind-list.txt")
        p = tdroid_agent.parse_prompt(text)
        self.assertEqual((p["question"], p["detail"]),
                         ("Rewind", "Restore the code and/or conversation to the point before…"))
        self.assertEqual([(o["label"], o["selected"], o["keys"]) for o in p["options"]],
                         [("Reply with just the word hi", False, ["Up", "Enter"]),
                          ("Reply with just ok", True, ["Enter"]), ("(current)", False, ["Down", "Enter"])])
        self.assertEqual(p["options"][0]["description"], "No code changes")
        self.assertNotIn("description", p["options"][2])
        self.assertEqual(tdroid_agent.classify_screen_state(text, "claude"), "waiting")

    def test_scrolled_message_list(self):
        """A long list scrolls: its "↑ 9 more" row is detail, not an option, and the first item shown
        (a prompt over "No code changes") stays one option, five Ups above (current)."""
        p = tdroid_agent.parse_prompt(self.fixture("rewind-list-scrolled.txt"))
        self.assertEqual(p["detail"], "Restore the code and/or conversation to the point before…\n↑ 9 more")
        first = p["options"][0]
        self.assertEqual((first["label"], first["description"], first["keys"]),
                         ("Write a 600-word story about a lighthouse keeper. Minimal thinking, no tools.",
                          "No code changes", ["Up"] * 5 + ["Enter"]))
        self.assertEqual([o["label"] for o in p["options"]][-1], "(current)")
        self.assertEqual(len(p["options"]), 6)
        # the cursor right under the "↑" row, and a "↓" row under the last item
        lines = self.fixture("rewind-list.txt").rstrip("\n").split("\n")
        top = lines[:29] + ["    ↑ 2 more", "  ❯ Reply with just the word hi", "    No code changes", "",
                            "    Reply with just ok", "    No code changes", "    ↓ 1 more"] + lines[36:]
        p = tdroid_agent.parse_prompt("\n".join(top))
        self.assertEqual([(o["label"], o.get("description"), o["keys"]) for o in p["options"]],
                         [("Reply with just the word hi", "No code changes", ["Enter"]),
                          ("Reply with just ok", "No code changes", ["Down", "Enter"])])
        self.assertTrue(p["detail"].endswith("↑ 2 more\n↓ 1 more"))

    def test_scrolled_list_highlight_mid(self):
        """With the highlight mid-list Claude draws two blank rows above "↓ 7 more": the hint still goes
        to the detail, never an option, and the arrows count items only."""
        p = tdroid_agent.parse_prompt(self.fixture("rewind-list-mid.txt"))
        self.assertEqual((p["question"], p["detail"]), ("Rewind", "Restore the code and/or conversation to the "
                                                                  "point before…\n↑ 3 more\n↓ 7 more"))
        self.assertEqual([(o["label"], o["keys"]) for o in p["options"]][::5],
                         [("Reply with only the word tok01zz", ["Up"] * 5 + ["Enter"]),
                          ("Reply with only the word tok06zz", ["Enter"])])
        self.assertEqual(len(p["options"]), 6)
        self.assertTrue(p["options"][-1]["selected"])

    def test_trust_prompt(self):
        """The folder trust prompt (also shown by `claude --resume` in a new folder) is unnumbered too:
        single-row items, " ❯ " at column 1. A fresh Claude sitting in it needs you."""
        text = self.fixture("trust.txt")
        p = tdroid_agent.parse_prompt(text)
        self.assertEqual(p["question"], "Accessing workspace:")
        self.assertTrue(p["detail"].startswith("/home/user/proj\nQuick safety check"))
        self.assertEqual([(o["label"], o["keys"]) for o in p["options"]],
                         [("No, exit", ["Enter"]), ("Yes, I trust this folder", ["Down", "Enter"])])
        self.assertEqual(tdroid_agent.classify_screen_state(text, "claude"), "waiting")

    def test_not_a_menu(self):
        """Echoed messages start at column 0; with the input box below, or under a ─ rule nearer than a
        ▔ one, a list is not live."""
        lines = self.fixture("rewind-list.txt").rstrip("\n").split("\n")
        boxed = lines[:-1] + ["─" * 40, "❯ ", "─" * 40]
        self.assertIsNone(tdroid_agent.parse_prompt("\n".join(boxed)))
        echoed = "\n".join(["▔" * 40, "  Rewind", "─" * 40, "❯ 1. first thing", "  2. second thing"])
        self.assertIsNone(tdroid_agent.parse_prompt(echoed))
        col0 = "\n".join(["▔" * 40, "", "❯ first message", "  more of it", "", "  second", "", "Esc to cancel"])
        self.assertIsNone(tdroid_agent.parse_prompt(col0))


class TestAgentButtonMenus(unittest.TestCase):
    """The menus the app's Agent button opens (Model & effort, Rewind, Resume), captured 2026-12-20 from
    Claude Code 2.1.353, codex-cli 0.179.0 and agy 1.6.1 test sessions (paths and titles replaced). agy's
    /resume lists every conversation: its fixture keeps only the search box, the hint, the footer and our
    own row; the other rows are anonymized (letters a, digits 0)."""

    def fixture(self, harness, name):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", harness, name)) as f:
            return f.read()

    def test_claude_model_with_effort(self):
        """/model sets both the model and its effort in one card: a model's keys only move the highlight (its
        digit would pick it and close the menu), ←/→ the effort, and `apply` saves."""
        text = self.fixture("claude", "model.txt")
        p = tdroid_agent.parse_prompt(text)
        self.assertEqual(p["question"], "Select model")
        self.assertEqual(p["effort"], "xHigh")
        self.assertEqual([(o["key"], o["keys"]) for o in p["options"]],
                         [("1", ["Up"]), ("2", []), ("3", ["Down"]), ("4", ["Down"] * 2), ("5", ["Down"] * 3)])
        self.assertTrue(p["options"][1]["selected"])
        # its padded columns become one separator
        self.assertEqual([o["label"] for o in p["options"][:2]],
                         ["Default (recommended) · Opus 5.5 · For complex work and everyday tasks",
                          "Opus 5.5 ✔ · For complex work and everyday tasks"])
        self.assertEqual([(o["label"], o["keys"]) for o in p["apply"]], [("This session only", ["s"]), ("Save as default", ["Enter"])])
        # Max effort adds a note of its own above the hint row, and leaves its rows blank afterwards
        for note in ("  May use excessive tokens resulting in long response times or overthinking. Use sparingly for the\n  hardest tasks.\n\n", "\n\n\n"):
            p = tdroid_agent.parse_prompt(text.replace("  Use /fast", note + "  Use /fast"))
            self.assertEqual([o["label"] for o in p["apply"]], ["This session only", "Save as default"])
        self.assertEqual([o["label"] for o in tdroid_agent.parse_prompt(
            text.replace("s to use this session only · ", ""))["apply"]], ["Save as default"])
        self.assertEqual(tdroid_agent.classify_screen_state(text, "claude"), "waiting")
        for level, row in [("Medium", "  ◐ Medium effort (default) ←/→ to adjust"), ("Max", "  ◈ Max effort ←/→ to adjust")]:
            p = tdroid_agent.parse_prompt(re.sub(r"(?m)^  ◉ xHigh effort ←/→ to adjust$", row, text))
            self.assertEqual(p["effort"], level)
        # any other numbered menu keeps its digits
        self.assertNotIn("apply", tdroid_agent.parse_prompt(self.fixture("claude", "rewind-confirm-353.txt")))

    def test_claude_resume(self):
        """/resume: sessions over their "13 seconds ago · HEAD · 463.3KB" rows. The folder's name heads the
        list and the search box sits over it: neither is an option."""
        p = tdroid_agent.parse_prompt(self.fixture("claude", "resume.txt"))
        self.assertEqual((p["question"], p["detail"]), ("Resume session", ""))
        self.assertEqual([(o["label"], o["selected"], o["keys"]) for o in p["options"]],
                         [("Add a README", True, ["Enter"]), ("Fix the login test", False, ["Down", "Enter"])])
        self.assertTrue(p["options"][1]["description"].endswith("· HEAD · 463.6KB"))

    def test_claude_resume_one_or_no_session(self):
        """One other session in the folder is a list of one (it had no card, so the Agent menu typed into
        its search box); none ("No sessions in this project yet") gets a card that closes it with Esc."""
        text = self.fixture("claude", "resume-one-353.txt")
        p = tdroid_agent.parse_prompt(text)
        self.assertEqual([(o["label"], o["selected"], o["keys"]) for o in p["options"]], [("Reply with a word", True, ["Enter"])])
        self.assertEqual(p["options"][0]["description"], "59 seconds ago · HEAD · 563.6KB")
        text = self.fixture("claude", "resume-none-353.txt")
        p = tdroid_agent.parse_prompt(text)
        self.assertEqual((p["question"], p["detail"]), ("Resume session", "project\nNo sessions in this project yet"))
        self.assertEqual([(o["key"], o["keys"]) for o in p["options"]], [("Esc", ["Escape"])])
        self.assertEqual(tdroid_agent.classify_screen_state(text, "claude"), "waiting")
        # one ❯ row in the conversation is no list: under a ─ rule, an echoed message isn't one
        self.assertIsNone(tdroid_agent.parse_prompt("\n".join(["─" * 40, "  ❯ only one", "", "Esc to cancel"])))

    def test_codex_model_then_effort(self):
        """/model: the model list, then (Enter) its reasoning levels; Codex has no effort slider. Both say
        "esc back": a Back button (the card had none). The list's "↓" row (more models below) goes to the detail."""
        p = tdroid_agent.parse_prompt(self.fixture("codex", "model-0.179.txt"), "codex")
        self.assertEqual((p["question"], len(p["options"])), ("Select Model and Effort", 9))
        self.assertEqual(p["options"][1]["keys"], ["Down", "Enter"])
        self.assertEqual((p["options"][-1]["label"], p["options"][-1]["keys"]), ("Back", ["Escape"]))
        self.assertEqual(p["detail"], "↓ more in the screen view")
        p = tdroid_agent.parse_prompt(self.fixture("codex", "effort-0.179.txt"), "codex")
        self.assertEqual(p["question"], "Select Reasoning Level for GPT-6.3-Astra")
        self.assertEqual([o["key"] for o in p["options"] if o["selected"]], ["2"])
        self.assertEqual(p["options"][0]["keys"], ["Up", "Enter"])
        self.assertFalse(any(o["key"] in ("←", "→") for o in p["options"]))
        self.assertEqual((p["options"][-1]["key"], p["detail"]), ("Esc", ""))

    def test_codex_popup(self):
        """0.179's start-up "Your 2026 Codex Recap" pop-up over the composer had no card and read Ready: a card
        with its items (by arrows and Enter) and Esc, and waiting."""
        text = self.fixture("codex", "popup-0.179.txt")
        p = tdroid_agent.parse_prompt(text, "codex")
        self.assertEqual(p["question"], "Your 2026 Codex Recap")
        self.assertEqual([(o["label"], o["selected"], o["keys"]) for o in p["options"]],
                         [("Watch now", True, ["Enter"]), ("Don\u2019t ask again for 2026", False, ["Down", "Enter"]),
                          ("Dismiss", False, ["Escape"])])
        self.assertEqual(tdroid_agent.classify_screen_state(text, "codex"), "waiting")
        self.assertIsNone(tdroid_agent.parse_prompt(text.replace("esc dismiss", "esc close"), "codex"))

    def test_codex_resume(self):
        """/resume (codex-cli 0.179, our own test threads): a card with the sessions and Esc, and waiting.
        Its rule ends in the list position ("──── 1 / 2 · 100% ─"), which read as pi's busy line: the
        pane showed Working, and opening and closing the picker sent a "finished" notification."""
        text = self.fixture("codex", "resume-0.179.txt")
        p = tdroid_agent.parse_prompt(text, "codex")
        self.assertEqual((p["question"], p["detail"]), ("Resume a previous session", "1 / 2 · 100%"))
        self.assertEqual([(o["label"], o.get("description"), o["selected"], o["keys"]) for o in p["options"]],
                         [("Reply with charlie", "1s ago", True, ["Enter"]), ("Reply with alpha", "16s ago", False, ["Down", "Enter"]),
                          ("Close", None, False, ["Escape"])])
        self.assertEqual(tdroid_agent.classify_screen_state(text, "codex"), "waiting")
        none = self.fixture("codex", "resume-none-0.179.txt")
        p = tdroid_agent.parse_prompt(none, "codex")
        self.assertEqual((p["detail"], [o["key"] for o in p["options"]]), ("No sessions yet\n0 / 0 · 100%", ["Esc"]))
        for t in (text, none, "─" * 85 + " 1 / 2 · 100% ─\n"):
            self.assertIsNone(tdroid_agent.parse_status(t, "codex"))
            self.assertIsNone(tdroid_agent.parse_status(t))
        self.assertEqual(tdroid_agent.parse_status("── ⠋ Working ──────\n", "pi"), "Working")  # pi's still is
        self.assertIsNone(tdroid_agent.parse_status("── ⠋ Working ──────\n", "codex"))

    def test_codex_backtrack(self):
        """Esc Esc: "Browsing transcript" in the footer, a mode with no list. The card's buttons send h, l,
        Enter and Esc, never ←."""
        text = self.fixture("codex", "backtrack-0.179.txt")
        p = tdroid_agent.parse_prompt(text, "codex")
        self.assertEqual(p["question"], "Rewind to a message")
        self.assertEqual([o["keys"] for o in p["options"]], [["Enter"], ["h"], ["l"], ["Escape"]])
        self.assertEqual(tdroid_agent.classify_screen_state(text, "codex"), "waiting")
        idle = text.replace("Browsing transcript · ↑↓/jk scroll · ←→/hl prompts · ^t details · ↵ rewind · esc back",
                            "← for agents · ? for shortcuts")
        self.assertIsNone(tdroid_agent.parse_prompt(idle, "codex"))
        said = idle.replace("› Ask Codex", "• Browsing transcript · is what the footer says\n\n\n\n› Ask Codex")
        self.assertIsNone(tdroid_agent.parse_prompt(said, "codex"))  # in the conversation, not the footer

    def test_agy_model_with_effort(self):
        """/model: the slider's ◉ is the current level, read off the labels row under it."""
        p = tdroid_agent.parse_prompt(self.fixture("agy", "model-1.6.1.txt"), "agy")
        self.assertEqual((p["question"], p["detail"]), ("Switch Model", "Effort: medium"))
        self.assertEqual([o["label"] for o in p["options"] if o["selected"]], ["Gemini Neon — (current)"])
        self.assertEqual([o["keys"] for o in p["options"][-2:]], [["Left"], ["Right"]])
        self.assertEqual(tdroid_agent.parse_prompt(agy_fixture("model.txt"), "agy")["detail"], "Effort: low")  # 1.5.8

    def test_agy_resume(self):
        """/resume: the rows over its "Type to search conversations..." box are its header, not options."""
        p = tdroid_agent.parse_prompt(self.fixture("agy", "resume-1.6.1.txt"), "agy")
        self.assertEqual(len(p["options"]), 10)
        self.assertEqual((p["options"][0]["label"], p["options"][0]["selected"]),
                         ("[CURRENT] Single word reply — 11 steps — 5m ago", True))
        self.assertEqual(p["options"][9]["keys"], ["Down"] * 9 + ["Enter"])
        self.assertFalse(any("Type to search" in o["label"] or "Type to search" in p["detail"] for o in p["options"]))
        self.assertEqual(p["question"], "aaaaaaaaaaaaa")  # the anonymized row over the search box


def any_fixture(harness, name):
    with open(os.path.join(os.path.dirname(CLAUDE_FIXTURES), harness, name)) as f:
        return f.read()


QUOTED = {"❯": "❯ 1. No, cancel\n  2. Yes, run it\n\n  esc to cancel\n",
          "›": "› 1. No, cancel\n  2. Yes, run it\n\n  esc to cancel\n",
          ">": "> 1. No, cancel\n  2. Yes, run it\n\n  ↑/↓ Navigate · esc to cancel\n",
          " ❯": " ❯ No, cancel\n   Yes, run it\n\n Esc to cancel\n",
          "→": "→ No, cancel\n  Yes, run it\n\n  Enter to select · Escape to cancel\n"}


class TestLiveMenuOnly(unittest.TestCase):
    """The card is the menu the pane's own agent has up now, never text that looks like one: a wrong card
    makes "No" press Enter on "Yes"."""

    def state(self, text, harness):
        return tdroid_agent.classify_screen_state(text, harness)

    def test_quoted_menu_above_the_real_one(self):
        for harness, name in (("agy", "approval.txt"), ("codex", "approval.txt"), ("claude", "trust.txt"),
                              ("claude", "askq-descriptions.txt"), ("claude", "resume.txt"), ("claude", "rewind-confirm-353.txt"),
                              ("claude", "askq-preview-1.txt"), ("pi", "thinking.txt"), ("agy", "model-1.6.1.txt")):
            text = any_fixture(harness, name)
            real = tdroid_agent.parse_prompt(text, harness)
            for glyph, quoted in QUOTED.items():
                self.assertEqual(tdroid_agent.parse_prompt(quoted + "\n" + text, harness), real, (harness, name, glyph))

    def test_quoted_menu_inside_the_command_being_approved(self):
        text = any_fixture("agy", "approval.txt")
        labels = [o["label"] for o in tdroid_agent.parse_prompt(text, "agy")["options"]]
        for quoted in QUOTED.values():
            for body in (quoted, quoted.split("\n\n")[0] + "\n"):  # the second: right on the question
                got = tdroid_agent.parse_prompt(text.replace("Run this command?\n", body + "Run this command?\n"), "agy")
                self.assertEqual([o["label"] for o in got["options"]], labels, body)

    def test_quoted_menu_above_one_no_parser_knows(self):
        """The real menu's cursor or hint changed: no card at all, not the quoted one."""
        for harness, name, a, b in (("agy", "approval.txt", "> 1.", "* 1."), ("agy", "approval.txt", "↑/↓ Navigate", "Arrows"),
                                    ("codex", "approval.txt", "› 1.", "* 1."), ("codex", "approval.txt", "esc to cancel", "q quits"),
                                    ("pi", "thinking.txt", "→ ", "» "), ("claude", "rewind-confirm-353.txt", "❯ 1.", "* 1."),
                                    ("claude", "trust.txt", "Esc to cancel", "q quits")):
            text = any_fixture(harness, name)
            self.assertIn(a, text)
            for quoted in QUOTED.values():
                self.assertIsNone(tdroid_agent.parse_prompt(quoted + "\n" + text.replace(a, b), harness), (harness, name, b, quoted))

    def test_unknown_menu_is_not_idle(self):
        for harness, name, a, b in (("codex", "approval.txt", "Press enter to confirm or esc to cancel", "Pick one"),
                                    ("codex", "approval-0.177.txt", "Press enter to confirm or esc to cancel", "Pick one"),
                                    ("codex", "resume-0.179.txt", "enter resume", "enter opens"),
                                    ("agy", "approval.txt", "> 1.", "* 1."), ("agy", "model-1.6.1.txt", "↑/↓ Navigate", "Arrows"),
                                    ("agy", "rewind.txt", "> (current)", "* (current)"),
                                    ("pi", "thinking.txt", "→ ", "» "), ("pi", "settings.txt", "→ ", "» ")):
            text = any_fixture(harness, name)
            self.assertEqual(self.state(text, harness), "waiting")
            self.assertIn(a, text)
            self.assertEqual(self.state(text.replace(a, b), harness), "unknown", (harness, name))
        self.assertIsNone(tdroid_agent.parse_input(any_fixture("agy", "model-1.6.1.txt").replace("> Gemini", "* Gemini"), "agy"))

    def test_healthy_panes_are_not_unknown(self):
        for harness, name, want in (("agy", "intro.txt", "idle"), ("agy", "background-agents.txt", "idle"), ("agy", "slash.txt", "idle"), ("agy", "streaming.txt", "working"),
                                    ("agy", "queued.txt", "working"), ("codex", "intro.txt", "idle"), ("codex", "intro-0.177.txt", "idle"),
                                    ("codex", "queued.txt", "idle"), ("codex", "steer-0.177.txt", "working"),
                                    ("codex", "streaming.txt", "idle"), ("codex", "titled-0.177.txt", "idle"),
                                    ("pi", "idle.txt", "idle"), ("pi", "working.txt", "working"),
                                    ("claude", "intro-narrow.txt", "idle"), ("claude", "rewind-restored-353.txt", "idle")):
            self.assertEqual(self.state(any_fixture(harness, name), harness), want, (harness, name))
        # with a draft in it
        draft = any_fixture("codex", "intro.txt").replace("› Ask Codex to do anything", "› fix the\n\n  parser")
        self.assertEqual(self.state(draft, "codex"), "idle")
        rule = "─" * 90
        for box in ("fix it", "fix\n\nthe parser", ""):
            self.assertEqual(self.state(f"{rule}\n\n hi\n\n{rule}\n{box}\n{rule}\n/home/user\n0.0%/32k (auto)", "pi"), "idle", box)

    def test_agy_background_agents_under_the_box(self):
        """agy lists its running background agents and tasks under its input box, between rules: any number is
        idle. A menu there, readable or not, still wins, also with that list under it."""
        text = any_fixture("agy", "background-agents.txt")
        rows = [l for l in text.split("\n") if l.startswith("  ● ")]
        running = [f"  ● [{t}] /home/user/project/.venv/bin/python -m server --port 8666 --map_p... running"
                   for t in ("13:34:28", "03:33:18", "21:46:50")]
        for n, listed in ((1, rows), (2, rows), (6, rows * 3), (3, running), (4, running[:2] + rows)):
            tasks = "\n".join(listed[:n])
            shown = text.replace("\n".join(rows), tasks)
            self.assertEqual((self.state(shown, "agy"), tdroid_agent.parse_input(shown, "agy")), ("idle", ""), n)
            for quoted in QUOTED.values():
                self.assertIsNone(tdroid_agent.parse_prompt(quoted + "\n" + shown, "agy"), (n, quoted))
            for name in ("approval.txt", "model-1.6.1.txt", "rewind-chat-1.6.1.txt"):
                menu = any_fixture("agy", name)
                real = tdroid_agent.parse_prompt(menu, "agy")
                under = menu.rstrip("\n") + "\n" + "\n".join(["─" * 147, tasks, "─" * 147, "? for shortcuts"])
                for full in (shown + menu, under):
                    self.assertEqual([o["label"] for o in tdroid_agent.parse_prompt(full, "agy")["options"]],
                                     [o["label"] for o in real["options"]], (n, name))
                    for a, b in ((r"(?m)^> (?=\S)", "* "), ("↑/↓ Navigate", "Arrows")):  # its cursor or hint unknown
                        self.assertEqual(self.state(re.sub(a, b, full), "agy"), "unknown", (n, name, b))

    def test_open_codex_turn_behind_an_unknown_menu(self):
        with mock.patch.object(tdroid_agent, "find_transcript", return_value="x"), \
                mock.patch.object(tdroid_agent, "codex_turn_open", return_value=True):
            for screen, want in (("idle", "working"), ("unknown", "unknown"), ("waiting", "waiting")):
                with mock.patch.object(tdroid_agent, "get_state_from_screen", return_value=screen):
                    self.assertEqual(tdroid_agent.get_session_state("s", "%1", "codex"), want)

    def test_text_over_an_input_box(self):
        """A quoted menu in the conversation, or a numbered draft, while the agent's own box is there."""
        r = "─" * 90
        boxes = {"codex": [f"{r}\n› Ask Codex to do anything\n{r}\n  GPT-6-Astra low · ~/p\n  esc again to edit",
                           "› Ask Codex to do anything\n\n  GPT-6-Astra low · ~/p\n  esc again to edit"],
                 "agy": [f"{r}\n>\n{r}\nesc to cancel"], "pi": [f"{r}\n\n{r}\n~/p\n0.0%/32k"],
                 "claude": [f"{r}\n❯ \n{r}\n  esc to undo"]}
        for harness, shown in boxes.items():
            for box in shown:
                for quoted in QUOTED.values():
                    self.assertIsNone(tdroid_agent.parse_prompt("• So:\n\n" + quoted + "\n" + box, harness), (harness, quoted))
                    self.assertEqual(self.state("• So:\n\n" + quoted + "\n" + box, harness), "idle", (harness, quoted))
        for harness, glyph in (("codex", "›"), ("claude", "❯")):
            for box in boxes[harness]:
                draft = re.sub(rf"(?m)^{glyph}.*$", f"{glyph} 1. one\n  2. two", box)
                self.assertIsNone(tdroid_agent.parse_prompt(draft, harness))
                self.assertEqual(self.state(draft, harness), "idle")

    def test_no_card_without_an_agent(self):
        for harness, name in (("codex", "approval.txt"), ("claude", "trust.txt"), ("pi", "thinking.txt"), ("agy", "approval.txt")):
            self.assertIsNone(tdroid_agent.parse_prompt(any_fixture(harness, name), None))
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        text = any_fixture("claude", "trust.txt")
        srv._emit_screen("%1", {"text": text, "width": 80, "height": 24, "cursor": {"x": 0, "y": 0}, "alt": True, "mouse": False,
                                "prompt": tdroid_agent.parse_prompt(text), "status": None})
        self.assertIsNone(out.events("screen")[-1]["prompt"])

    def test_a_box_elsewhere_is_no_preview(self):
        dialog = "\n".join(["─" * 60, " Bash command", "   touch x", " Do you want to proceed?", " ❯ 1. Yes", "   2. No",
                            "", " Esc to cancel"])
        p = tdroid_agent.parse_prompt("  1. Fruit    ┌──────┐\n  2. Veg      │ text │\n              └──────┘\n" + dialog)
        self.assertTrue(all("keys" not in o for o in p["options"]))
        self.assertNotIn("preview", p)

    def test_wrapped_label_is_one_option(self):
        rows = ["─" * 28, " Accessing workspace:", "", " ❯ No, exit and leave this", "   folder", "   Yes, I trust it", "", " Esc to cancel"]
        p = tdroid_agent.parse_prompt("\n".join(rows))
        self.assertEqual([(o["label"], o["keys"]) for o in p["options"]],
                         [("No, exit and leave this folder", ["Enter"]), ("Yes, I trust it", ["Down", "Enter"])])
        # Codex /resume: a heading and a title's second row have one column
        text = any_fixture("codex", "resume-0.179.txt").replace("    16s ago ", "    and more of it\n    Yesterday\n    16s ago ")
        self.assertEqual([o["keys"] for o in tdroid_agent.parse_prompt(text, "codex")["options"]],
                         [["Enter"], ["Down", "Enter"], ["Escape"]])
        # agy: the command wraps at its ">", which looks like the cursor
        text = any_fixture("agy", "approval.txt").replace("settings.json)\n", "> settings.json)\nand more\n")
        p = tdroid_agent.parse_prompt(text, "agy")
        self.assertEqual([(o["key"], len(o["keys"])) for o in p["options"]], [("1", 1), ("2", 2), ("3", 3), ("4", 4)])

    def test_ten_options(self):
        """tmux types the key "10" as a 1, then a 0."""
        rows = ["─" * 40, "Which?", ""] + [("❯ " if i == 2 else "  ") + f"{i}. opt {i}" for i in range(1, 12)] + ["", "Esc to cancel"]
        p = tdroid_agent.parse_prompt("\n".join(rows))
        self.assertNotIn("keys", p["options"][8])
        self.assertEqual([o["keys"] for o in p["options"][9:]], [["Down"] * 8 + ["Enter"], ["Down"] * 9 + ["Enter"]])

    def test_id(self):
        """The same whatever is highlighted or the effort level; another for another command, even one that
        differs only in rows the card leaves out."""
        ids = lambda *texts: len({tdroid_agent.parse_prompt(t, h)["id"] for h, t in texts})
        agy, model = any_fixture("agy", "approval.txt"), any_fixture("agy", "model-1.6.1.txt")
        claude, resume = any_fixture("claude", "model.txt"), any_fixture("codex", "resume-0.179.txt")
        self.assertEqual(ids(("agy", agy), ("agy", agy.replace("> 1.", "  1.").replace("  2.", "> 2."))), 1)
        self.assertEqual(ids(("agy", model), ("agy", model.replace("●━━━━━━━━━━◉", "◉──────────○"))), 1)
        self.assertEqual(ids(("claude", claude), ("claude", claude.replace("xHigh effort ←", "Low effort ←"))), 1)
        self.assertEqual(ids(("codex", resume), ("codex", resume.replace("  › 1s", "    1s").replace("    16s", "  › 16s")
                                                 .replace("1 / 2 · 100%", "2 / 2 · 100%"))), 1)
        self.assertEqual(ids(("agy", agy), ("agy", agy.replace("Requesting permission for:\n   sleep 8", "Requesting permission for:\n   sleep 9"))), 2)
        for harness, dialog in (("claude", "─" * 40 + "\n Bash command\n%s\n Proceed?\n ❯ 1. Yes\n   2. No\n\n Esc to cancel"),
                                ("agy", "─" * 40 + "\n%s\nRun this command?\n> 1. Yes\n  2. No\n\n  ↑/↓ Navigate"),
                                ("codex", "\n  Would you like to run this?\n\n%s\n\n› 1. Yes\n  2. No\n\n  esc to cancel")):
            body = "\n".join(f"   line {i}" for i in range(20))
            self.assertEqual(ids((harness, dialog % ("   $ first\n" + body)), (harness, dialog % ("   $ other\n" + body))), 2, harness)

    def test_every_event_has_the_same_id(self):
        """The screen event, enriched or not, the state event and `pick` name one menu alike."""
        text = any_fixture("claude", "askq-preview-1.txt")
        p = tdroid_agent.parse_prompt(text)
        ask = {"questions": [{"question": "Which fruit? In full", "options": [{"label": l} for l in ("Apple", "Banana", "Cherry")]}]}
        got = tdroid_agent.enrich_prompt(p, ask)
        self.assertEqual((got["question"], got["id"]), ("Which fruit? In full", p["id"]))


FAKE_MENU = """import os, sys, tty
rows, heading, log = sys.argv[1].split("|"), sys.argv[2], sys.argv[3]
at = 0
tty.setraw(0)
def draw():
    out = ["─" * 60, "Requesting permission for:", "   rm x", "", "Pick"] + ([""] if heading == "gap" else [])
    out += [("> " if i == at else "  ") + r for i, r in enumerate(rows)] + ["", "  ↑/↓ Navigate · enter Select", "esc to cancel"]
    sys.stdout.write("\\x1b[H\\x1b[2J" + "\\r\\n".join(out)); sys.stdout.flush()
draw()
step = 2 if heading == "skips" else 1
while True:
    b = os.read(0, 64).decode()
    for k in b.replace("\\x1bO", "\\x1b[").replace("\\x1b[A", "U").replace("\\x1b[B", "D"):
        if k == "U": at = max(0, at - step)
        elif k == "D": at = min(len(rows) - 1, at + step)
        elif k == "\\r":
            open(log, "a").write(rows[at] + "\\n")
        draw()
"""


class TestPick(unittest.TestCase):
    """`pick`: one tap on a card answers that menu's option or nothing."""

    def server(self, harness):
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        srv._panes_cache = [{"id": "%1", "claude": {"harness": harness}}]
        return srv, out

    def ask(self, srv, out, **req):
        srv._handle_request(json.dumps({"id": 1, "pane": "%1", **req}))
        srv._drain_inputs()
        return [r for r in map(json.loads, out.lines) if r.get("id") == 1][-1]

    def drive(self, harness, screens, **req):
        """The reply to `req` and the keys sent, in a pane whose screen is screens[0], then, once keys
        were sent, screens[1], and so on."""
        sent, (srv, out) = [], self.server(harness)
        shown = lambda pane: {"text": screens[min(len(sent), len(screens) - 1)], "cursor": {"x": 0, "y": 0}}
        with mock.patch.object(tdroid_agent, "snapshot_pane", side_effect=shown), mock.patch.object(tdroid_agent.time, "sleep"), \
                mock.patch.object(tdroid_agent, "tmux_run", side_effect=lambda *a, **k: sent.append(a[4:] if a[0] == "send-keys" else a[0])):
            return self.ask(srv, out, **req), sent

    def test_keys(self):
        dialog = "─" * 60 + "\n Bash command\n Proceed?\n ❯ 1. Yes\n   2. No\n\n Esc to cancel"
        pid = tdroid_agent.parse_prompt(dialog)["id"]
        reply, sent = self.drive("claude", [dialog], op="pick", prompt=pid, option=1)
        self.assertEqual((reply["ok"], sent), (True, [("2",)]))  # its number, no Enter
        for screen in (dialog.replace("Bash command", "Write file"), "$ "):  # another menu, or none
            reply, sent = self.drive("claude", [screen], op="pick", prompt=pid, option=1)
            self.assertEqual((reply["ok"], reply["error"][:12], sent), (False, "menu changed", []))
        for bad in ({"option": 2}, {"option": -1}, {"option": True}, {"option": "1"}, {"apply": 0}, {"effort": "Left"}, {}):
            reply, sent = self.drive("claude", [dialog], op="pick", prompt=pid, **bad)
            self.assertEqual((reply["ok"], sent), (False, []), bad)

    def test_preview_digit_then_enter(self):
        text = any_fixture("claude", "askq-preview-1.txt")
        moved = text.replace("❯ 1.", "  1.").replace("  2.", "❯ 2.")
        pid = tdroid_agent.parse_prompt(text)["id"]
        reply, sent = self.drive("claude", [text, moved], op="pick", prompt=pid, option=1)
        self.assertEqual((reply["ok"], sent), (True, [("2",), ("Enter",)]))
        reply, sent = self.drive("claude", [text, "● Thanks"], op="pick", prompt=pid, option=1)  # the digit answered
        self.assertEqual((reply["ok"], sent), (False, [("2",)]))

    def test_model_effort_and_apply(self):
        text = any_fixture("claude", "model.txt")
        pid = tdroid_agent.parse_prompt(text)["id"]
        for req, keys in (({"effort": "Right"}, [("Right",)]), ({"apply": 0}, [("s",)]), ({"apply": 1}, [("Enter",)]),
                          ({"option": 3}, [("Down", "Down")]), ({"option": 1}, [])):
            reply, sent = self.drive("claude", [text], op="pick", prompt=pid, **req)
            self.assertEqual((reply["ok"], sent), (True, keys), req)
        self.assertFalse(self.drive("claude", [text], op="pick", prompt=pid, effort="Enter")[0]["ok"])

    def test_scrolled_list_and_equal_labels(self):
        """A list that scrolled under the highlight is matched by label; two rows with one label only by place."""
        def screen(rows, at):
            return "\n".join(["─" * 60, "Pick", ""] + [("> " if i == at else "  ") + r for i, r in enumerate(rows)] + ["", "  ↑/↓ Navigate"])
        def pick(first, then, option):
            pid = tdroid_agent.parse_prompt(first, "agy")["id"]
            return self.drive("agy", [first, then], op="pick", prompt=pid, option=option)[0]["ok"]
        self.assertTrue(pick(screen(["a", "b", "c"], 0), screen(["b", "c", "d"], 1), 2))
        self.assertFalse(pick(screen(["a", "b", "c"], 0), screen(["b", "c", "d"], 2), 2))
        self.assertTrue(pick(screen(["a", "ok", "ok"], 0), screen(["a", "ok", "ok"], 2), 2))
        self.assertFalse(pick(screen(["a", "ok", "ok"], 0), screen(["a", "ok", "ok"], 1), 2))
        self.assertFalse(pick(screen(["a", "ok", "ok"], 0), screen(["ok", "ok", "d"], 1), 2))

    def test_send_checks_the_menu(self):
        dialog = any_fixture("claude", "trust.txt")
        pid = tdroid_agent.parse_prompt(dialog)["id"]
        for shown, ok in (("", False), ("0" * 16, False), (pid, True), (None, True)):
            reply, sent = self.drive("claude", [dialog], op="send", text="hi", prompt=shown)
            self.assertEqual((reply["ok"], bool(sent)), (ok, ok), shown)
            if not ok:
                self.assertTrue(reply["error"].startswith("menu changed"))
        self.assertTrue(self.drive("claude", ["$ "], op="send", text="hi", prompt="")[0]["ok"])

    def test_replace_refuses_an_unknown_input_box(self):
        for harness in ("claude", "codex", "agy", "pi"):
            reply, sent = self.drive(harness, ["| my old draft |"], op="send", text="new", replace=True)
            self.assertEqual((reply["ok"], sent), (False, []), harness)
            self.assertIn("input line", reply["error"])

    def test_in_a_real_pane(self):
        """Against a menu program in tmux: the arrows land and Enter follows; where the program's highlight
        skips rows the parser counts, no Enter is sent."""
        kill_test_server()
        self.addCleanup(kill_test_server)
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        script, log = os.path.join(d, "menu.py"), os.path.join(d, "log")
        with open(script, "w") as f:
            f.write(FAKE_MENU)
        for mode, option, want in (("plain", 2, "3. No"), ("skips", 1, None)):
            open(log, "w").close()
            tmux("new-session", "-d", "-s", mode, "-x", "80", "-y", "24", sys.executable, script, "1. Yes|2. Always|3. No", mode, log)
            pane = tmux("list-panes", "-t", mode, "-F", "#{pane_id}").strip()
            srv, out = self.server("agy")
            srv._panes_cache[0]["id"] = pane
            for _ in range(100):
                menu = srv._menu(pane)
                if menu:
                    break
                time.sleep(0.05)
            reply = self.ask(srv, out, op="pick", pane=pane, prompt=menu["id"], option=option)
            time.sleep(0.3)
            with open(log) as f:
                self.assertEqual((reply["ok"], f.read().strip() or None), (want is not None, want), mode)


class TestInputLine(unittest.TestCase):
    """The agent's input line (screen `input`), Claude's rewind seen on screen, and `send` with `replace`.
    Claude Code 2.1.353 captures from a test session: after "Restore conversation" its input box holds the
    message rewound to, and the transcript gets nothing until the next prompt."""

    def fixture(self, name):
        with open(os.path.join(CLAUDE_FIXTURES, name)) as f:
            return f.read()

    def box(self, *rows, width=60):
        return "\n".join(["● done", "", "─" * width, *rows, "─" * width, "  ⏵⏵ auto mode on"])

    def test_parse_input(self):
        text = self.fixture("rewind-restored-353.txt")
        self.assertEqual(tdroid_agent.parse_input(text, "claude"), "Reply with only the word BRAVO and nothing else.")
        self.assertEqual(tdroid_agent.classify_screen_state(text, "claude"), "idle")
        self.assertIsNone(tdroid_agent.parse_input(text, "pi"))
        self.assertIsNone(tdroid_agent.parse_input(self.fixture("rewind-list-353.txt"), "claude"))  # a menu instead
        self.assertEqual(tdroid_agent.parse_input(self.box("❯ "), "claude"), "")
        # rows Claude wrapped join with a space, line breaks stay; a multi-row box is idle too (it was unknown)
        text = self.box("❯ " + "word " * 10 + "endofrow", "  wrapped", "  short", "", "  last", width=60)
        self.assertEqual(tdroid_agent.parse_input(text, "claude"), "word " * 10 + "endofrow wrapped\nshort\n\nlast")
        self.assertEqual(tdroid_agent.classify_screen_state(text, "claude"), "idle")
        # Codex's composer: its placeholder is dim (codex-cli 0.17x), your text is not
        ph = self.box("\x1b[1m›\x1b[0m \x1b[2mAsk Codex to do anything\x1b[0m")
        self.assertEqual(tdroid_agent.parse_input(ph, "codex"), "")
        self.assertEqual(tdroid_agent.parse_input(ph.replace("\x1b[2mAsk", "\x1b[2mFind and fix"), "codex"), "")
        self.assertEqual(tdroid_agent.parse_input(ph.replace("\x1b[2mAsk", "Ask"), "codex"), "")  # its usual one, however drawn
        self.assertEqual(tdroid_agent.parse_input(ph.replace("\x1b[2mAsk Codex", "Ask Codex now"), "codex"), "Ask Codex now to do anything")
        self.assertIsNone(tdroid_agent.parse_input(tdroid_agent.ANSI_RE.sub("", ph), "claude"))
        # another grey is a placeholder too, a colour is text
        for sgr, held in (("38;5;245", ""), ("0;90", ""), ("38;2;120;120;120", ""), ("38;5;2", "Find it to do anything"),
                          ("38;2;200;20;20", "Find it to do anything"), ("38;5;90", "Find it to do anything")):
            self.assertEqual(tdroid_agent.parse_input(ph.replace("\x1b[2mAsk Codex", f"\x1b[{sgr}mFind it"), "codex"), held, sgr)
        # after Codex's rewind (Esc Esc, Enter; codex-cli 0.179) your message waits there, drawn plain
        back = self.box("\x1b[1m\x1b[39m›\x1b[0m Reply with just the word charlie. No tools.")
        self.assertEqual(tdroid_agent.parse_input(back, "codex"), "Reply with just the word charlie. No tools.")

    def server(self, path):
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        srv._open_pane, srv._transcript_path = "%1", path
        srv._panes_cache = [{"id": "%1", "claude": {"harness": "claude"}}]
        srv._transcript_norm = tdroid_agent.normalizer_for(path)
        srv._transcript_offset = srv._transcript_norm.read_tail(50)[1]
        return srv, out

    def snap(self, text):
        return {"text": text, "width": 120, "height": 45, "cursor": {"x": 0, "y": 0},
                "prompt": tdroid_agent.parse_prompt(tdroid_agent.ANSI_RE.sub("", text)), "status": None,
                "alt": True, "mouse": False, "historySize": 0, "historyLimit": 0}

    def test_rewind_cuts_the_chat(self):
        """The rewind dialog, then the input box holding a message: the chat ends before it (a fresh
        `messages` list), and a new helper (it restarts with every connection) agrees. The same text in the
        input with no rewind before it (↑ recalls your last message) changes nothing."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "s.jsonl")
        with open(path, "w") as f:
            prev = None
            for i, w in enumerate(["ALPHA", "BRAVO", "CHARLIE", "DELTA"]):
                f.write(json.dumps({"type": "user", "uuid": f"u{i}", "parentUuid": prev, "message": {
                    "role": "user", "content": f"Reply with only the word {w} and nothing else."}}) + "\n")
                f.write(json.dumps({"type": "assistant", "uuid": f"a{i}", "parentUuid": f"u{i}", "message": {
                    "role": "assistant", "content": [{"type": "text", "text": w}]}}) + "\n")
                prev = f"a{i}"
        restored = self.fixture("rewind-restored-353.txt")
        with mock.patch.object(tdroid_agent, "REWIND_FILE", os.path.join(d, "rewind.json")):
            srv, out = self.server(path)
            srv._emit_screen("%1", self.snap(restored))  # not after a rewind: ↑ in Claude's input, say
            self.assertEqual(out.events("messages"), [])
            srv._emit_screen("%1", self.snap(self.fixture("rewind-list-353.txt")))  # the list, then Esc: no cut
            srv._emit_screen("%1", self.snap(restored))
            self.assertEqual(out.events("messages"), [])
            srv._emit_screen("%1", self.snap(self.fixture("rewind-confirm-353.txt")))
            srv._emit_screen("%1", self.snap(restored))
            self.assertEqual(out.events("screen")[-1]["input"], "Reply with only the word BRAVO and nothing else.")
            [ev] = out.events("messages")
            self.assertTrue(ev["initial"])
            self.assertEqual([m["text"] for m in ev["messages"]], ["Reply with only the word ALPHA and nothing else.", "ALPHA"])
            srv._emit_screen("%1", self.snap(restored))
            self.assertEqual(len(out.events("messages")), 1)  # once
            out2 = CaptureOut()
            srv2 = tdroid_agent.Server(stdin=io.StringIO(), stdout=out2)
            srv2._panes_cache = [{"id": "%1", "claude": {"sessionId": "s", "transcript": path}}]
            srv2._open_pane = "%1"
            with mock.patch.object(tdroid_agent, "find_transcript", return_value=path):
                srv2._attach_transcript()
            [ev] = out2.events("messages")
            self.assertEqual(len(ev["messages"]), 2)

    def test_send_replace_clears_the_input_first(self):
        """`replace`: Down to the box's last row, End, Ctrl+U for each row and line break, then the paste.
        A line that won't clear sends nothing and says so (an `error` event: the app ignores replies)."""
        full = self.box("❯ first row", "  second row")
        empty = self.box("❯ ")
        snaps = [dict(self.snap(full), cursor={"x": 5, "y": 3}), self.snap(empty)]
        sent = []

        def run(*args, **kw):
            sent.append(args)
            return ""
        srv, out = self.server(os.devnull)
        with mock.patch.object(tdroid_agent, "snapshot_pane", side_effect=lambda p: snaps.pop(0) if len(snaps) > 1 else snaps[0]), \
                mock.patch.object(tdroid_agent, "tmux_run", side_effect=run), mock.patch.object(tdroid_agent.time, "sleep"):
            srv._handle_request(json.dumps({"id": 1, "op": "send", "pane": "%1", "text": "ECHO", "replace": True}))
            srv._drain_inputs()
        self.assertEqual(sent[0], ("send-keys", "-t", "%1", "--", "Down", "C-e") + ("C-u",) * 5)
        self.assertEqual([a[0] for a in sent[1:]], ["load-buffer", "paste-buffer", "send-keys"])
        snaps[:] = [self.snap(full)]
        sent.clear()
        with mock.patch.object(tdroid_agent, "snapshot_pane", side_effect=lambda p: snaps[0]), \
                mock.patch.object(tdroid_agent, "tmux_run", side_effect=run), mock.patch.object(tdroid_agent.time, "sleep"):
            srv._handle_request(json.dumps({"id": 2, "op": "send", "pane": "%1", "text": "ECHO", "replace": True}))
            srv._drain_inputs()
        self.assertEqual([a[0] for a in sent], ["send-keys", "send-keys"])  # two tries, no paste
        self.assertEqual(out.events("error")[-1]["where"], "send")
        reply = [r for r in map(json.loads, out.lines) if r.get("id") == 2][0]
        self.assertFalse(reply["ok"])


class TestRewindAgyCodex(unittest.TestCase):
    """agy's and Codex's rewinds in the chat at once, the message Codex's rewind highlights, agy's input
    line, and Codex's live block at a turn's start. Shapes from agy 1.6.1 and codex-cli 0.179 test sessions."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        conv = "c0ffee00-0000-4000-8000-000000000001"
        logs = os.path.join(self.dir, "brain", conv, ".system_generated", "logs")
        os.makedirs(logs)
        os.makedirs(os.path.join(self.dir, "conversations"))
        self.path = os.path.join(logs, "transcript_full.jsonl")
        self.db = os.path.join(self.dir, "conversations", conv + ".db")
        ask = lambda i, w: agy_step(i, "USER_INPUT", "USER_EXPLICIT", content=f"<USER_REQUEST>\nReply {w}\n</USER_REQUEST>")
        with open(self.path, "w") as f:
            f.write(ask(0, "apple") + agy_step(1, "PLANNER_RESPONSE", content="apple") + ask(2, "cherry")
                    + agy_step(3, "PLANNER_RESPONSE", tool_calls=[{"name": "run_command", "args": {"CommandLine": "sleep 30"}}]))
        self.steps(range(5))  # the database has the running step 4 too
        p = mock.patch.object(tdroid_agent, "REWIND_FILE", os.path.join(self.dir, "rewind.json"))
        p.start()
        self.addCleanup(p.stop)

    def steps(self, idx):
        """agy's conversation database: its `steps` table holds the steps the conversation keeps."""
        import sqlite3
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE IF NOT EXISTS steps (idx integer, PRIMARY KEY (idx))")
        c.execute("DELETE FROM steps")
        c.executemany("INSERT INTO steps VALUES (?)", [(i,) for i in idx])
        c.commit()
        c.close()

    def texts(self, msgs):
        return [m["text"] or m["tool"]["summary"] for m in msgs]

    def test_db_cut(self):
        n = tdroid_agent.normalizer_for(self.path)
        msgs, _ = n.read_tail(50)
        self.assertEqual(self.texts(msgs), ["Reply apple", "apple", "Reply cherry", "sleep 30"])
        self.assertEqual(tdroid_agent.agy_db_max(self.path), 4)
        self.assertFalse(n.db_cut(4))  # the database is ahead of the transcript in a turn
        self.steps(range(2))  # rewound to before "Reply cherry"
        self.assertFalse(n.db_cut())  # no picker seen (no floor): agy's database can lag with no rewind
        self.assertFalse(n.db_cut(1))  # not below where it was when the picker opened
        self.assertTrue(n.db_cut(4))
        msgs, _ = n.read_tail(50)
        self.assertEqual(self.texts(msgs), ["Reply apple", "apple"])  # the running card is gone with its branch
        self.steps([])  # to before the first message
        self.assertTrue(n.db_cut(4))
        self.assertEqual(n.read_tail(50)[0], [])
        os.remove(self.db)
        self.assertIsNone(tdroid_agent.agy_db_max(self.path))

    def test_report_first_after_a_rewind(self):
        """agy 1.6.1, rewound while a command ran in the background: the task's report came first, under the
        rewound message's index, then your message. A step on an index the branch has is a rewind too (the
        abandoned turn showed again, its card done)."""
        n = tdroid_agent.normalizer_for(self.path)
        _, off = n.read_tail(50)
        with open(self.path, "a") as f:
            f.write(agy_step(4, "GENERIC", status="RUNNING",
                             content="running as a background task with task id: c/task-4"))
            f.write(agy_step(2, "SYSTEM_MESSAGE", content="[Message] sender=c/task-4\nslept", created_at="2026-11-27T06:45:00Z"))
            f.write(agy_step(3, "USER_INPUT", "USER_EXPLICIT", content="<USER_REQUEST>\nReply plum\n</USER_REQUEST>",
                             created_at="2026-11-27T06:45:00Z"))
        n.read_forward_from(off)
        self.assertTrue(n.branched)
        msgs, _ = tdroid_agent.normalizer_for(self.path).read_tail(50)
        self.assertEqual(self.texts(msgs), ["Reply apple", "apple", "Reply plum"])

    def agy_server(self):
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        srv._open_pane, srv._transcript_path = "%1", self.path
        srv._panes_cache = [{"id": "%1", "claude": {"harness": "agy", "sessionId": "c", "transcript": True}}]
        srv._transcript_norm = tdroid_agent.normalizer_for(self.path)
        srv._transcript_offset = srv._transcript_norm.read_tail(50)[1]
        return srv, out

    def snap(self, text):
        return {"text": text, "width": 100, "height": 30, "cursor": {"x": 0, "y": 0}, "prompt": None, "status": None,
                "alt": False, "mouse": False, "historySize": 0, "historyLimit": 0}

    def test_rewind_cuts_the_chat_at_once(self):
        """The picker closes: the chat ends where agy's database does, at once (it lagged until the next
        message, a `sleep 30` card spinning). A step of the abandoned turn written late stays out; your
        next message (it reuses the index) shows; a new helper agrees."""
        srv, out = self.agy_server()
        idle = "\n".join(["─" * 100, "> Reply cherry", "─" * 100, "  auto · Gemini Neon · medium"])
        srv._emit_screen("%1", self.snap(agy_fixture("rewind-chat-1.6.1.txt")))
        self.steps(range(2))
        srv._emit_screen("%1", self.snap(idle))
        self.assertEqual(out.events("screen")[-1]["input"], "Reply cherry")
        srv._poll_transcript()
        [ev] = out.events("messages")
        self.assertEqual((ev["initial"], self.texts(ev["messages"])), (True, ["Reply apple", "apple"]))
        with open(self.path, "a") as f:  # the abandoned turn's reply, written after the rewind
            f.write(agy_step(5, "PLANNER_RESPONSE", content="stray"))
        srv._rewind_check_until = 0
        srv._poll_transcript()
        self.assertEqual(self.texts(out.events("messages")[-1]["messages"]), ["Reply apple", "apple"])
        out2 = CaptureOut()  # a new helper (it restarts with every connection)
        srv2 = tdroid_agent.Server(stdin=io.StringIO(), stdout=out2)
        srv2._panes_cache, srv2._open_pane = srv._panes_cache, "%1"
        with mock.patch.object(tdroid_agent, "find_transcript", return_value=self.path):
            srv2._attach_transcript()
        self.assertEqual(self.texts(out2.events("messages")[-1]["messages"]), ["Reply apple", "apple"])
        with open(self.path, "a") as f:
            f.write(agy_step(2, "USER_INPUT", "USER_EXPLICIT", content="<USER_REQUEST>\nReply date\n</USER_REQUEST>",
                             created_at="2026-11-27T06:45:00Z"))
        self.steps(range(3))
        srv._poll_transcript()
        self.assertEqual(self.texts(out.events("messages")[-1]["messages"]), ["Reply apple", "apple", "Reply date"])

    def test_lagging_database_cuts_nothing(self):
        """agy's database can trail its transcript by a whole exchange with no rewind (a live pane, 2026-12-20:
        709 vs 714). Opening the pane, or the transcript growing, must not cut the chat there."""
        srv, out = self.agy_server()
        self.steps(range(3))  # behind the transcript, no picker shown
        with open(self.path, "a") as f:
            f.write(agy_step(5, "PLANNER_RESPONSE", content="later"))
        srv._poll_transcript()
        self.assertIn("later", self.texts(out.events("messages")[-1]["messages"]))
        out2 = CaptureOut()
        srv2 = tdroid_agent.Server(stdin=io.StringIO(), stdout=out2)
        srv2._panes_cache, srv2._open_pane = srv._panes_cache, "%1"
        with mock.patch.object(tdroid_agent, "find_transcript", return_value=self.path):
            srv2._attach_transcript()
        self.assertIn("later", self.texts(out2.events("messages")[-1]["messages"]))

    def test_agy_input(self):
        """agy's input box (agy 1.6.1): the lowest "> " row between two rules (a rule tops each of your
        messages too), rows wrapped at the width less 4, a grey placeholder; `replace` empties it with C-u."""
        rule, short = "─" * 100, "─" * 60
        ph = "\n".join([short, "\x1b[1m\x1b[34m> Reply apple\x1b[0m", "", "  apple", "", rule,
                        "\x1b[94m>\x1b[39m \x1b[90mAuto mode: edits & safe commands auto-approved (shift+tab to cycle)\x1b[39m",
                        rule, "? for shortcuts   auto · Gemini Neon · xhigh"])
        self.assertEqual(tdroid_agent.parse_input(ph, "agy"), "")
        row = "x" * 90 + " word"  # 95 columns, then "it": past 96
        draft = ph.replace("\x1b[90mAuto mode: edits & safe commands auto-approved (shift+tab to cycle)\x1b[39m",
                           row + "\n  it wraps\n  second line")
        self.assertEqual(tdroid_agent.parse_input(draft, "agy"), row + " it wraps\nsecond line")
        self.assertIsNone(tdroid_agent.parse_input("\n".join(ph.split("\n")[:6]), "agy"))  # no input box: not an echo

    def test_esc_esc_has_a_gap(self):
        """The Agent menu's Esc Esc as one `keys` op: back to back, agy 1.6.1 read them as one Alt+Esc and its
        rewind picker never opened (50 ms apart it opens). Other keys go out at once."""
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        calls = []
        with mock.patch.object(tdroid_agent, "tmux_run", side_effect=lambda *a, **k: calls.append(a[-1]) or ""), \
                mock.patch.object(tdroid_agent.time, "sleep", side_effect=lambda s: calls.append(s)):
            srv._handle_request(json.dumps({"id": 1, "op": "keys", "pane": "%1", "keys": ["Escape", "Escape", "Down", "Down"]}))
            srv._drain_inputs()
        self.assertEqual(calls, ["Escape", tdroid_agent.ESC_GAP, "Escape", "Down", "Down"])

    def test_codex_backtrack_highlight(self):
        """The message Codex's rewind highlights (reverse video, carried over a wrapped row) heads the card's
        detail (the card never said which one it was)."""
        screen = ("\x1b[1;2m› \x1b[0m\x1b[38;5;255mReply alpha\x1b[0m\n\n"
                  "\x1b[1;2m› \x1b[0;7m\x1b[38;5;255m\x1b[48;5;238mReply with a long message that\n"
                  "  wraps here\x1b[0m\x1b[38;5;7m dim\n\x1b[38;5;7m\x1b[48;2;1;7;7m not reversed\x1b[0m\n")
        self.assertEqual(tdroid_agent.codex_backtrack_pick(screen), "Reply with a long message that wraps here")
        self.assertIsNone(tdroid_agent.codex_backtrack_pick("› Reply alpha\n"))
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        srv._open_pane, srv._transcript_path = "%1", os.devnull
        srv._panes_cache = [{"id": "%1", "claude": {"harness": "codex"}}]
        srv._transcript_norm = tdroid_agent.CodexNormalizer(os.devnull)
        with open(os.path.join(CODEX_FIXTURES, "backtrack-0.179.txt")) as f:
            bt = f.read().replace("› Reply with just ok", "› \x1b[0;7mReply with just ok\x1b[0m")
        srv._emit_screen("%1", dict(self.snap(bt), prompt=tdroid_agent.parse_prompt(tdroid_agent.ANSI_RE.sub("", bt), "codex")))
        self.assertTrue(out.events("screen")[-1]["prompt"]["detail"].startswith("Highlighted: Reply with just ok\n"))
        self.assertEqual(srv._rewind_check_until, 0)
        srv._emit_screen("%1", self.snap("› Reply with just ok\n"))  # rewound: the pane refresh comes within a second
        self.assertGreater(srv._rewind_check_until, time.monotonic())

    def test_codex_live_at_a_turns_start(self):
        """The session file has the previous message for a moment after Codex draws the new one: the block
        starts under the new echo (it repeated the previous turn for up to 2.6 s)."""
        prev = "\n› Reply with alpha\n\n• alpha\n\n  Worked for 3s • 5:53 PM\n\n› Reply with bravo and\n  more\n\n"
        self.assertEqual(tdroid_agent.codex_live(prev + "• Working (1s • esc to interrupt)\n\n› Ask\n", "Reply with alpha"),
                         (None, False))
        self.assertEqual(tdroid_agent.codex_live(prev + "• bra\n\n› Ask\n", "Reply with alpha"), ("• bra", True))
        self.assertEqual(tdroid_agent.codex_live(prev + "• bra\n\n› Ask\n", "Reply with bravo and more"), ("• bra", True))


class TestAskQuestionFromTranscript(unittest.TestCase):
    """The question card gets the whole preview (as markdown) from the AskUserQuestion call itself."""

    def setUp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.path = os.path.join(d, "s.jsonl")
        self.preview = "cd /home/user/proj\nmkdir -p build/out\nrun the thing\n\n| key | value |\n|---|---|\n| kernel | " + "x" * 120 + " |"
        call = {"type": "tool_use", "id": "toolu_1", "name": "AskUserQuestion", "input": {"questions": [{
            "question": "The classifier blocked the first boot of the test VM. Everything needed is built and checked, "
                        "and nothing ran, so the machine is unchanged until the run comes back. How do you want to proceed?",
            "header": "Blocked boot", "multiSelect": False, "options": [
                {"label": "Approve this one run", "description": "Run it once", "preview": self.preview},
                {"label": "Switch to manual mode", "description": "Each command prompts"},
                {"label": "Stop here for now", "description": "Wait"}]}]}}
        with open(self.path, "w") as f:
            f.write(json.dumps({"type": "assistant", "uuid": "a1", "parentUuid": None,
                                "message": {"role": "assistant", "content": [call]}}, separators=(",", ":")) + "\n")
        with open(os.path.join(CLAUDE_FIXTURES, "askq-preview-4.txt")) as f:
            self.screen = tdroid_agent.parse_prompt(f.read())

    def test_full_preview_and_question(self):
        p = tdroid_agent.enrich_prompt(self.screen, tdroid_agent.ask_question_input(self.path))
        self.assertEqual(p["preview"], self.preview)
        self.assertTrue(p["previewMarkdown"])
        self.assertTrue(p["question"].endswith("How do you want to proceed?"))
        self.assertEqual([o["label"] for o in p["options"]], ["Approve this one run", "Switch to manual mode", "Stop here for now"])
        # the preview layout draws no descriptions: they come from the call
        self.assertEqual([o.get("description") for o in p["options"]], ["Run it once", "Each command prompts", "Wait"])
        self.assertTrue(all("description" not in o for o in self.screen["options"]))  # the screen's prompt is untouched

    def test_screen_description_kept(self):
        """A description the screen shows wins; a blank or non-string one in the call fills nothing."""
        ask = tdroid_agent.ask_question_input(self.path)
        ask["questions"][0]["options"][1]["description"] = "  "
        ask["questions"][0]["options"][2]["description"] = 7
        screen = dict(self.screen, options=[dict(self.screen["options"][0], description="on screen")] + self.screen["options"][1:])
        p = tdroid_agent.enrich_prompt(screen, ask)
        self.assertEqual([o.get("description") for o in p["options"]], ["on screen", None, None])

    def test_other_question_left_alone(self):
        ask = tdroid_agent.ask_question_input(self.path)
        ask["questions"][0]["options"][1]["label"] = "Something else"
        self.assertEqual(tdroid_agent.enrich_prompt(self.screen, ask), self.screen)

    def test_selected_option_without_preview(self):
        screen = dict(self.screen, options=[dict(o, selected=(i == 1)) for i, o in enumerate(self.screen["options"])])
        p = tdroid_agent.enrich_prompt(screen, tdroid_agent.ask_question_input(self.path))
        self.assertNotIn("preview", p)

    def test_malformed_input_left_alone(self):
        """A transcript's AskUserQuestion input of an unexpected shape leaves the screen's prompt as is."""
        good = tdroid_agent.ask_question_input(self.path)
        q = good["questions"][0]
        for ask in ({"questions": json.dumps(good["questions"])}, {"questions": [q["question"]]},
                    {"questions": [dict(q, options="Approve")]}, {"questions": [dict(q, options=[1, 2, 3])]},
                    {"questions": [dict(q, options=[dict(o, label=5) for o in q["options"]])]},
                    {"questions": [dict(q, question=["x"])]}, {"questions": None}, [good], "x"):
            p = tdroid_agent.enrich_prompt(self.screen, ask)
            self.assertNotIn("previewMarkdown", p, ask)

    def test_malformed_record(self):
        """A record whose message (or the line itself) has another type gives None, not an exception."""
        for rec in ({"type": "assistant", "name": "AskUserQuestion", "message": "x"},
                    {"type": "assistant", "name": "AskUserQuestion", "message": {"content": "x"}},
                    ["x", {"name": "AskUserQuestion"}]):
            with open(self.path, "w") as f:
                f.write(json.dumps(rec, separators=(",", ":")) + "\n")
            self.assertIsNone(tdroid_agent.ask_question_input(self.path), rec)

    def test_enrich_error_falls_back_to_screen_prompt(self):
        """An exception while enriching sends the screen-parsed prompt and keeps screen events going."""
        out = io.StringIO()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        srv._panes_cache = [{"id": "%1", "claude": {"harness": "claude"}}]
        srv._transcript_norm = tdroid_agent.TranscriptNormalizer(self.path)
        srv._transcript_path = self.path
        snap = {"text": "x", "width": 80, "height": 24, "cursor": [0, 0], "prompt": self.screen,
                "status": None, "alt": True, "mouse": False}
        with mock.patch.object(tdroid_agent, "enrich_prompt", side_effect=AttributeError("boom")):
            srv._emit_screen("%1", snap)
            srv._emit_screen("%1", snap)
        evs = [json.loads(l) for l in out.getvalue().splitlines()]
        screens = [e for e in evs if e.get("ev") == "screen"]
        self.assertEqual(len(screens), 2)
        self.assertEqual(screens[0]["prompt"], self.screen)
        self.assertEqual(len([e for e in evs if e.get("ev") == "error"]), 1)  # reported, rate-limited

    def test_static_menu_resent_once_its_call_lands(self):
        """Claude can draw the menu before it writes the call: the unchanged screen goes out again,
        filled from the call, once the call is in the transcript (seen: the clipped preview stayed
        until the highlight moved)."""
        with open(self.path) as f:
            call_line = f.read()
        with open(self.path, "w") as f:
            f.write(json.dumps({"type": "user", "uuid": "u0", "parentUuid": None, "message": {"role": "user", "content": "go"}}) + "\n")
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        srv.ASK_READ_EVERY = 0
        srv._open_pane, srv._transcript_path = "%1", self.path
        srv._transcript_norm = tdroid_agent.TranscriptNormalizer(self.path)
        srv._panes_cache = [{"id": "%1", "claude": {"harness": "claude"}}]
        with open(os.path.join(CLAUDE_FIXTURES, "askq-preview-4.txt")) as f:
            snap = {"text": f.read(), "width": 80, "height": 24, "cursor": {"x": 0, "y": 0}, "prompt": self.screen,
                    "status": None, "alt": True, "mouse": False, "historySize": 0, "historyLimit": 0}
        with mock.patch.object(tdroid_agent, "snapshot_pane", return_value=snap):
            srv._poll_screen()
            srv._poll_screen()
            with open(self.path, "a") as f:
                f.write(call_line)
            srv._poll_screen()
            srv._poll_screen()
        self.assertEqual([s["prompt"].get("previewMarkdown", False) for s in out.events("screen")], [False, True])

    def test_open_error_after_reply_sends_one_reply(self):
        out = io.StringIO()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        with mock.patch.object(tdroid_agent, "zoom_for_view", return_value=None), \
                mock.patch.object(tdroid_agent, "snapshot_pane", return_value={}), \
                mock.patch.object(srv, "_attach_transcript"), \
                mock.patch.object(srv, "_emit_screen", side_effect=KeyError("text")):
            srv._handle_request(json.dumps({"id": 7, "op": "open", "pane": "%1"}))
        replies = [o for o in map(json.loads, out.getvalue().splitlines()) if o.get("id") == 7]
        self.assertEqual(replies, [{"id": 7, "ok": True}])


class TestAskInputThrottle(unittest.TestCase):
    """While a menu is up the screen is polled 10 times a second: the transcript's 8 MB tail is read
    at most once per 2 s per path, however often the file grows."""

    def test_throttled(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "s.jsonl")
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=io.StringIO())
        reads = []
        t = [100.0]
        with mock.patch.object(tdroid_agent, "ask_question_input", lambda p: reads.append(p) or {"n": len(reads)}), \
                mock.patch("time.monotonic", lambda: t[0]):
            for i in range(10):  # grows on every poll, 0.1 s apart
                with open(path, "a") as f:
                    f.write("x\n")
                self.assertEqual(srv._ask_input(path), {"n": 1})
                t[0] += 0.1
            t[0] += 2
            with open(path, "a") as f:
                f.write("x\n")
            self.assertEqual(srv._ask_input(path), {"n": 2})
            t[0] += 3
            self.assertEqual(srv._ask_input(path), {"n": 2})  # unchanged size: no read
        self.assertEqual(len(reads), 2)


class TestSbxWorkspaceName(unittest.TestCase):
    """An agent started by sbx carries SBX_WORKSPACE; the pane reports its last component."""

    def test_workspace_name(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        kill_test_server()
        cwd = os.path.join(d, "launched-here")
        os.makedirs(cwd)
        tmux("new-session", "-d", "-s", "w", "-x", "100", "-y", "30", "-c", cwd,
             f"SBX_WORKSPACE=/sandboxes/my-project/ PI_CODING_AGENT_DIR={d} exec python3 -I {FAKE_PI}")
        tmux("new-window", "-t", "w", "-c", cwd, f"PI_CODING_AGENT_DIR={d} exec python3 -I {FAKE_PI}")
        self.addCleanup(kill_test_server)
        for _ in range(30):
            time.sleep(0.2)
            panes = [p for p in tdroid_agent.list_panes() if (p.get("claude") or {}).get("harness") == "pi"]
            if len(panes) == 2:
                break
        by_window = {p["window"]: p for p in panes}
        self.assertEqual(by_window[0].get("workspace"), "my-project")
        self.assertNotIn("workspace", by_window[1])


class TestModelAndEffort(unittest.TestCase):
    """The open session's model and effort come from its file, not the screen."""

    def write(self, rows):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "s.jsonl")
        with open(path, "w") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")
        return path

    def test_claude(self):
        path = self.write([
            {"type": "user", "uuid": "u1", "parentUuid": None, "message": {"role": "user", "content": "hi"}},
            {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "effort": "high",
             "message": {"role": "assistant", "model": "claude-opus-5-5", "content": [{"type": "text", "text": "x"}]}},
            {"type": "assistant", "uuid": "a2", "parentUuid": "a1",
             "message": {"role": "assistant", "model": "<synthetic>", "content": [{"type": "text", "text": "err"}]}}])
        n = tdroid_agent.normalizer_for(path)
        n.read_tail(50)
        self.assertEqual((n.model, n.effort), ("claude-opus-5-5", "high"))

    def test_claude_newer_record_without_effort(self):
        """Model and effort come from the same newest record: no effort key there means none known,
        not the older record's effort; a record with the key sets it."""
        rows = [
            {"type": "user", "uuid": "u1", "parentUuid": None, "message": {"role": "user", "content": "hi"}},
            {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "effort": "high",
             "message": {"role": "assistant", "model": "claude-opus-5-5", "content": [{"type": "text", "text": "x"}]}},
            {"type": "assistant", "uuid": "a2", "parentUuid": "a1",
             "message": {"role": "assistant", "model": "claude-sonnet-5", "content": [{"type": "text", "text": "y"}]}}]
        n = tdroid_agent.normalizer_for(self.write(rows))
        n.read_tail(50)
        self.assertEqual((n.model, n.effort), ("claude-sonnet-5", None))
        rows.append({"type": "assistant", "uuid": "a3", "parentUuid": "a2", "effort": "low",
                     "message": {"role": "assistant", "model": "claude-sonnet-5", "content": [{"type": "text", "text": "z"}]}})
        n = tdroid_agent.normalizer_for(self.write(rows))
        n.read_tail(50)
        self.assertEqual((n.model, n.effort), ("claude-sonnet-5", "low"))

    def test_pi(self):
        path = self.write([
            {"type": "session", "version": 3, "id": "s", "cwd": "/x"},
            {"type": "message", "id": "e1", "parentId": None, "message": {"role": "assistant", "model": "fake-1",
                                                                         "thinkingLevel": "low", "content": []}},
            {"type": "model_change", "id": "e2", "parentId": "e1", "provider": "p", "modelId": "big-2"},
            {"type": "thinking_level_change", "id": "e3", "parentId": "e2", "thinkingLevel": "high"}])
        n = tdroid_agent.normalizer_for(path)
        n.read_tail(50)
        self.assertEqual((n.model, n.effort), ("big-2", "high"))

    def test_intro_claude(self):
        screen = "\n".join([" ▐▛███▛█   Claude Code v2.1.325", "▝▜██████▀  Opus 5.5 with high effort · Claude Max",
                            " ▝▝   ▝▝   ~/proj", "", "─" * 40, "❯ ", "─" * 40, "  ⏵⏵ auto mode on (shift+tab to cycle)"])
        self.assertEqual(tdroid_agent.parse_intro(screen, "claude"),
                         {"agent": "Claude Code", "version": "2.1.325",
                          "details": ["Opus 5.5 with high effort · Claude Max", "~/proj"], "status": ["⏵⏵ auto mode on"]})

    def test_intro_claude_narrow(self):
        """A 45-column pane (Claude Code 2.1.332) stacks the version above the logo: model, plan and
        folder are the three rows beside the logo."""
        with open(os.path.join(CLAUDE_FIXTURES, "intro-narrow.txt")) as f:
            intro = tdroid_agent.parse_intro(f.read(), "claude")
        self.assertEqual((intro["version"], intro["details"]),
                         ("2.1.332", ["Opus 5.5 with high effort", "Claude Ultra", "/home/user/proj"]))


class TestNewPaneCommand(unittest.TestCase):
    """A new pane's command is typed into its shell: it runs with the shell's setup and the pane stays."""

    def test_typing_failure_still_returns_the_pane(self):
        """The pane exists once tmux made it: a failed send-keys is a warning, not an error to retry."""
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)

        def run(*args, **kw):
            if args[0] == "send-keys":
                raise RuntimeError("tmux error (1): can't find pane: %9")
            return "%9\n" if args[0] in ("new-window", "split-window") else "/tmp\n"
        with mock.patch.object(tdroid_agent, "tmux_run", run):
            srv._handle_request(json.dumps({"id": 1, "op": "new-window", "cmd": "claude"}))
            srv._handle_request(json.dumps({"id": 2, "op": "split-pane", "pane": "%1", "cmd": "claude"}))
            srv._handle_request(json.dumps({"id": 3, "op": "new-window"}))  # no cmd: nothing typed
        r = [json.loads(l) for l in out.lines]
        for o in r[:2]:
            self.assertTrue(o["ok"], o)
            self.assertEqual(o["pane"], "%9")
            self.assertIn("can't find pane", o["warning"])
        self.assertEqual(r[2], {"id": 3, "ok": True, "pane": "%9"})

    def test_new_window_in_a_missing_folder(self):
        """tmux opens a window whose -c folder doesn't exist in ~ without a word: refuse it instead."""
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        with mock.patch.object(tdroid_agent, "tmux_run", side_effect=AssertionError("tmux called")):
            srv._handle_request(json.dumps({"id": 1, "op": "new-window", "cwd": "/nonexistent/tdroid-x", "cmd": "claude"}))
        self.assertEqual(json.loads(out.lines[0]), {"id": 1, "ok": False, "error": "no such folder: /nonexistent/tdroid-x"})

    def test_split_and_window_commands(self):
        kill_test_server()
        tmux("new-session", "-d", "-s", "c", "-x", "120", "-y", "30")
        self.addCleanup(kill_test_server)
        ag = AgentProcess()
        self.addCleanup(ag.kill)
        ag.read_lines(timeout=2, count=2)
        first = tmux("list-panes", "-t", "c", "-F", "#{pane_id}").split()[0]
        def call(rid, **req):
            ag.send({"id": rid, **req})
            for l in ag.read_until(lambda o: o.get("id") == rid, timeout=5):
                o = json.loads(l)
                if o.get("id") == rid:
                    return o
        split = call(1, op="split-pane", pane=first, direction="below", cmd="echo typed-$((40+2))")["pane"]
        win = call(2, op="new-window", session="c", cmd="echo window-$((1+1))")["pane"]
        time.sleep(1.5)
        alive = tmux("list-panes", "-a", "-F", "#{pane_id}").split()
        self.assertIn(split, alive)  # the shell is still there after the command ended
        self.assertIn(win, alive)
        self.assertIn("typed-42", tmux("capture-pane", "-p", "-t", split))
        self.assertIn("window-2", tmux("capture-pane", "-p", "-t", win))
        r = call(3, op="open", pane="%999")  # a pane that's gone: the open still answers
        self.assertTrue(r["ok"], r)


class TestNamesInTmuxFormats(unittest.TestCase):
    """tmux expands formats in the names and folders it is given: ours must arrive as they are."""

    def test_names_and_folders(self):
        kill_test_server()
        self.addCleanup(kill_test_server)
        root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        tmux("new-session", "-d", "-s", "first", "-x", "200", "-y", "50", "-c", root)
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)

        def call(**req):
            srv._handle_request(json.dumps({"id": 1, **req}))
            r = json.loads(out.lines[-1])
            self.assertTrue(r["ok"], r)
            return r

        def shows(pane, fmt):
            return tmux("display-message", "-p", "-t", pane, fmt).rstrip("\n")
        for name in ("#(touch ran)", "#{pane_id}", "C# notes", "a##b", "#[fg=red]x", "##[x", "a#,b}", "#S", "#", "end;", "-x"):
            with self.subTest(name):
                folder = os.path.join(root, name)
                os.mkdir(folder)
                win = call(op="new-window", session="first", cwd=folder, name=name)["pane"]
                split = call(op="split-pane", pane=win)["pane"]  # in the pane's own folder
                given = call(op="split-pane", pane=win, cwd=folder)["pane"]
                new = call(op="new-session", name=name, cwd=folder)
                for p in (win, split, given, new["pane"]):
                    for _ in range(50):  # the new process may not have changed to its folder yet
                        if shows(p, "#{pane_current_path}") == folder:
                            break
                        time.sleep(0.05)
                    self.assertEqual(shows(p, "#{pane_current_path}"), folder)
                self.assertEqual((shows(win, "#{window_name}"), shows(new["pane"], "#{session_name}")), (name, name))
                self.assertEqual([p["id"] for p in tdroid_agent.list_panes(name)], [new["pane"]])
                call(op="rename-window", pane=win, name="other")
                call(op="rename-window", pane=win, name=name)
                self.assertEqual(shows(win, "#{window_name}"), name)
                tmux("kill-window", "-t", win)
        found = [f for d, _, files in os.walk(root) for f in files]
        self.assertEqual(found, [])  # no `touch` ran


class TestPaneListing(unittest.TestCase):
    """list_panes: each pane once, its screens in one run, and only of the session chosen now."""

    def setUp(self):
        kill_test_server()
        self.addCleanup(kill_test_server)
        tmux("new-session", "-d", "-s", "a", "-x", "80", "-y", "24", "printf 'one\\n\\ntwo'; exec sleep 99")
        tmux("new-window", "-d", "-t", "a:", "printf three; exec sleep 99")
        self.ids = tmux("list-panes", "-s", "-t", "a", "-F", "#{pane_id}").split()
        wait_for_text(self.ids[0], "two")
        wait_for_text(self.ids[1], "three")

    def test_linked_windows_and_grouped_sessions(self):
        tmux("new-session", "-d", "-s", "group", "-t", "a")
        tmux("new-session", "-d", "-s", "other")
        tmux("link-window", "-s", "a:0", "-t", "other:7")
        everything = sorted(set(tmux("list-panes", "-a", "-F", "#{pane_id}").split()))
        self.assertEqual(sorted(p["id"] for p in tdroid_agent.list_panes()), everything)
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        srv._session = "a"
        srv._emit_panes([])
        self.assertEqual(sorted(out.events("panes")[0]["paneIds"]), everything)

    def test_capture_screens(self):
        """The same text as one capture each; panes after a closed one are left out, not mixed up."""
        single = {i: tmux("capture-pane", "-p", "-t", i) for i in self.ids}
        self.assertEqual(tdroid_agent.capture_screens(self.ids), single)
        self.assertEqual(tdroid_agent.capture_screens([self.ids[0], "%99", self.ids[1]]), {self.ids[0]: single[self.ids[0]]})

    def test_listing_overtaken_by_a_session_switch(self):
        """The poll thread's listing of all sessions, done after op `session` switched, is dropped."""
        tmux("new-session", "-d", "-s", "other")
        out = CaptureOut()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=out)
        real = tdroid_agent.list_panes

        def slow(session=None):
            panes = real(session)
            if session is None:
                srv._handle_request(json.dumps({"id": 1, "op": "session", "session": "a"}))
            return panes
        with mock.patch.object(tdroid_agent, "list_panes", slow):
            srv._refresh_panes()
        self.assertEqual([[p["id"] for p in e["panes"]] for e in out.events("panes")], [self.ids])
        self.assertEqual([p["id"] for p in srv._panes_cache], self.ids)
        self.assertEqual(set(srv._pane_activity), set(self.ids))


class TestSavedNames(unittest.TestCase):
    """A transcript's title survives the helper: the next one reads only what was appended."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for k, v in (("NAMES_FILE", os.path.join(self.dir, "c", "names.json")), ("NAME_SAVE", 1), ("NAME_CHUNK", 64)):
            p = mock.patch.object(tdroid_agent, k, v)
            p.start()
            self.addCleanup(p.stop)
        self.path = os.path.join(self.dir, "s.jsonl")

    def write(self, *lines, mode="a"):
        with open(self.path, mode) as f:
            f.writelines(json.dumps(l) + "\n" for l in lines)

    def name(self):
        """As a new helper sees it."""
        tdroid_agent._name_cache.clear()
        tdroid_agent._names_saved = None
        return tdroid_agent.get_session_name("s", self.path)

    def test_names(self):
        filler = {"type": "user", "text": "x" * 300}  # longer than a chunk
        self.write(filler, {"type": "ai-title", "aiTitle": "ai"}, filler)
        self.assertEqual(self.name(), "ai")
        self.assertEqual(os.stat(tdroid_agent.NAMES_FILE).st_mode & 0o777, 0o600)
        with mock.patch.object(tdroid_agent, "_apply_title", side_effect=AssertionError("read again")):
            self.assertEqual(self.name(), "ai")
            self.write(filler)
            self.assertEqual(self.name(), "ai")
        self.write({"type": "custom-title", "customTitle": "mine"}, {"type": "ai-title", "aiTitle": "later"})
        self.assertEqual(self.name(), "mine")
        self.write(filler, {"type": "ai-title", "aiTitle": "new"}, *[filler] * 9, mode="w")  # same inode, rewritten, longer
        self.assertEqual(self.name(), "new")
        with open(self.path, "a") as f:
            f.write('{"type": "custom-title", "customTitle": "half')  # being written
        self.assertEqual(self.name(), "new")
        with open(self.path, "a") as f:
            f.write(' done"}\n')
        self.assertEqual(tdroid_agent.get_session_name("s", self.path), "half done")
        with open(tdroid_agent.NAMES_FILE, "w") as f:
            f.write('{"%s": [1, 2]}' % self.path)
        self.assertEqual(self.name(), "half done")


class TestHalfEmoji(unittest.TestCase):
    """A lone surrogate (JSON's "\\ud83d") can't be written as UTF-8: it goes out as U+FFFD."""

    def test_emit(self):
        raw = io.BytesIO()
        srv = tdroid_agent.Server(stdin=io.StringIO(), stdout=io.TextIOWrapper(raw, encoding="utf-8"))
        srv.emit({"text": "cut \ud83d and whole \U0001f600 \u00e9"})
        self.assertEqual(json.loads(raw.getvalue()), {"text": "cut \ufffd and whole \U0001f600 \u00e9"})


class TestSessions(unittest.TestCase):
    """Working on one tmux session: listing, choosing, creating; other sessions' panes stay out."""

    def test_sessions(self):
        kill_test_server()
        tmux("new-session", "-d", "-s", "alpha", "-x", "80", "-y", "24")
        tmux("split-window", "-t", "alpha")
        tmux("new-session", "-d", "-s", "beta", "-x", "80", "-y", "24")
        self.addCleanup(kill_test_server)
        alpha = set(tmux("list-panes", "-s", "-t", "=alpha", "-F", "#{pane_id}").split())
        everything = set(tmux("list-panes", "-a", "-F", "#{pane_id}").split())
        ag = AgentProcess()
        self.addCleanup(ag.kill)
        ag.read_lines(timeout=2, count=2)
        def call(rid, **req):
            ag.send({"id": rid, **req})
            for l in ag.read_until(lambda o: o.get("id") == rid, timeout=5):
                o = json.loads(l)
                if o.get("id") == rid:
                    return o
        r = call(1, op="sessions")
        self.assertEqual(sorted(x["name"] for x in r["sessions"]), ["alpha", "beta"])
        self.assertIsNone(r["current"])
        ag.send({"id": 2, "op": "session", "session": "alpha"})
        lines = ag.read_until(lambda o: o.get("ev") == "panes", timeout=5)
        ev = next(json.loads(l) for l in lines if json.loads(l).get("ev") == "panes")
        self.assertEqual({p["id"] for p in ev["panes"]}, alpha)
        self.assertEqual(ev["session"], "alpha")
        self.assertEqual(set(ev["paneIds"]), everything)
        self.assertEqual({p["id"] for p in call(3, op="list")["panes"]}, alpha)
        self.assertFalse(call(4, op="session", session="nope")["ok"])
        r = call(5, op="new-session", name="gamma")
        self.assertTrue(r["ok"], r)
        self.assertIn("gamma", tmux("list-sessions", "-F", "#{session_name}").split())
        self.assertFalse(call(6, op="new-session", name="bad:name")["ok"])
        self.assertTrue(call(7, op="session", session=None)["ok"])
        self.assertEqual({p["id"] for p in call(8, op="list")["panes"]}, everything | {r["pane"]})
