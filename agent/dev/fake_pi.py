#!/usr/bin/env python3
"""A stand-in for the pi coding agent, for testing tmux-droid without real sessions.

It names its process "pi", runs on the alternate screen like pi's default fullscreen mode, and
writes a session file in pi's format (see pi's docs/session-format.md) where pi would:
$PI_CODING_AGENT_DIR/sessions/--<cwd with / as ->--/<time>_<id>.jsonl.

Behaviour:
- At start the session gets a seeded exchange: a user question, thinking, a bash tool call with
  its result, and a markdown reply.
- A submitted message is appended as a user message; ~2 s later (12 s if it contains "slow") the
  reply is a markdown sample. A message containing "run " also gets a bash tool call and its result.
  While it works, the rule above the editor shows pi's busy line "── ⠋ Working ──".
- "/thinking" opens a selector laid out like pi's (→ cursor, ✓ current value, key-hint footer);
  Up/Down move, Enter picks, Esc closes.

With FAKE_PI_LAZY=1 nothing is written until the first message, like a freshly started real pi.

Usage: PI_CODING_AGENT_DIR=<dir> fake_pi.py
"""

import ctypes
import datetime
import json
import os
import re
import select
import shutil
import sys
import termios
import time
import tty
import uuid as uuidlib


def set_proc_name(name):
    try:
        ctypes.CDLL(None).prctl(15, name.encode(), 0, 0, 0)  # PR_SET_NAME
    except Exception:
        pass


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class FakePi:
    def __init__(self):
        agent_dir = os.path.expanduser(os.environ.get("PI_CODING_AGENT_DIR", "~/.pi/agent"))
        enc = "--" + re.sub(r"[/\\:]", "-", os.getcwd().lstrip("/\\")) + "--"
        d = os.path.join(agent_dir, "sessions", enc)
        os.makedirs(d, exist_ok=True)
        self.sid = str(uuidlib.uuid4())
        self.path = os.path.join(d, time.strftime("%Y-%m-%dT%H-%M-%S-000Z_", time.gmtime()) + self.sid + ".jsonl")
        self.parent = None
        self.lines = []      # what the fake TUI shows
        self.buf = ""
        self.pending = None  # (reply_at, text)
        self.levels = ["off", "low", "medium", "high"]
        self.level = 2
        self.menu = None     # cursor index while the /thinking selector is open
        self.started = False
        if not os.environ.get("FAKE_PI_LAZY"):
            self.start_session(seed=True)

    def start_session(self, seed):
        self.started = True
        self.write({"type": "session", "version": 3, "id": self.sid, "timestamp": now_iso(), "cwd": os.getcwd()})
        self.entry({"type": "message", "message": {"role": "system", "content": "", "sections": {"preamble": "fake"}}})
        self.entry({"type": "session_info", "name": "e2e pi"})
        if not seed:
            return
        self.user("What's in the agent directory?")
        tid = "call_" + uuidlib.uuid4().hex[:8]
        self.assistant([{"type": "thinking", "thinking": "The user wants a listing. I'll run ls."},
                        {"type": "toolCall", "id": tid, "name": "bash", "arguments": {"command": "ls agent/"}}])
        self.tool_result(tid, "bash", "tdroid_agent.py\ntests")
        self.assistant([{"type": "text", "text": "The **agent** directory has:\n\n- `tdroid_agent.py`\n- `tests/`"}])

    # --- session file ---
    def write(self, obj):
        with open(self.path, "a") as f:
            f.write(json.dumps(obj) + "\n")

    def entry(self, obj):
        eid = uuidlib.uuid4().hex[:8]
        obj = {**obj, "id": eid, "parentId": self.parent, "timestamp": now_iso()}
        if "message" in obj:
            obj["message"].setdefault("timestamp", int(time.time() * 1000))
        self.write(obj)
        self.parent = eid

    def user(self, text):
        self.entry({"type": "message", "message": {"role": "user", "content": text}})
        self.lines.append("> " + text.splitlines()[0])

    def assistant(self, blocks):
        self.entry({"type": "message", "message": {"role": "assistant", "content": blocks, "api": "fake",
                                                   "provider": "fake", "model": "fake-1", "stopReason": "stop"}})
        for b in blocks:
            if b["type"] == "text":
                self.lines.append(b["text"].splitlines()[0])
            elif b["type"] == "toolCall":
                self.lines.append(f"$ {b['arguments'].get('command', '')}")

    def tool_result(self, tid, name, text):
        self.entry({"type": "message", "message": {"role": "toolResult", "toolCallId": tid, "toolName": name,
                                                   "content": [{"type": "text", "text": text}], "isError": False}})

    # --- behaviour ---
    def submit(self, text):
        if text.strip() == "/thinking":
            self.menu = self.level
            return
        if not self.started:
            self.start_session(seed=False)
        self.user(text)
        self.pending = (time.time() + (12 if "slow" in text else 2), text)

    def finish(self):
        _, text = self.pending
        self.pending = None
        if "run " in text:
            cmd = text.split("run ", 1)[1].strip() or "true"
            tid = "call_" + uuidlib.uuid4().hex[:8]
            self.assistant([{"type": "toolCall", "id": tid, "name": "bash", "arguments": {"command": cmd}}])
            self.tool_result(tid, "bash", f"(ran {cmd})")
        self.assistant([{"type": "text", "text": f"You said: *{text.splitlines()[0]}*\n\nSome **markdown**:\n\n- a bullet with `code`"}])

    # --- drawing (alternate screen, like pi's fullscreen mode) ---
    def draw(self):
        w, h = shutil.get_terminal_size((100, 30))
        top_rule = "─" * w
        if self.pending:
            spin = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[int(time.time() * 4) % 10]
            top_rule = ("── " + spin + " Working " + "─" * w)[:w]
        if self.menu is not None:
            items = [("→ " if i == self.menu else "  ") + ("✓ " if i == self.level else "  ") + name
                     for i, name in enumerate(self.levels)]
            bottom = ["─" * w, "Thinking Level", "", "Shift+Tab cycles thinking levels in-session", "", ">", ""] + items + [
                "", "  Enter to select · Ctrl+S to set as default · Escape/Ctrl+C to cancel", "─" * w,
                "fake-pi · " + self.levels[self.level]]
        else:
            bottom = [top_rule, "> " + self.buf, "─" * w, "fake-pi · " + self.levels[self.level]]
        top = self.lines[-max(0, h - len(bottom)):]
        rows = top + [""] * max(0, h - len(top) - len(bottom)) + bottom
        sys.stdout.write("\x1b[H\x1b[2J" + "\r\n".join(r[:w] for r in rows[-h:]))
        sys.stdout.flush()

    def feed(self, data):
        i = 0
        while i < len(data):
            if data.startswith("\x1b[200~", i):
                end = data.find("\x1b[201~", i)
                end = len(data) if end < 0 else end
                self.buf += data[i + 6:end].replace("\r", "\n")
                i = end + 6
                continue
            if self.menu is not None:
                if data.startswith("\x1b[A", i) or data.startswith("\x1b[B", i):
                    self.menu = max(0, min(len(self.levels) - 1, self.menu + (-1 if data[i + 2] == "A" else 1)))
                    i += 3
                    continue
                c = data[i]
                i += 1
                if c in "\r\n":
                    self.level, self.menu = self.menu, None
                elif c in "\x1b\x03":
                    self.menu = None
                continue
            c = data[i]
            i += 1
            if c in "\r\n":
                if self.buf.strip():
                    self.submit(self.buf)
                self.buf = ""
            elif c in "\x7f\x08":
                self.buf = self.buf[:-1]
            elif c == "\x03":
                self.buf = ""
            elif c.isprintable():
                self.buf += c


def main():
    set_proc_name("pi")
    fake = FakePi()
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    tty.setraw(fd)
    sys.stdout.write("\x1b[?1049h\x1b[?2004h")  # alternate screen + bracketed paste
    try:
        while True:
            if fake.pending and time.time() >= fake.pending[0]:
                fake.finish()
            fake.draw()
            r, _, _ = select.select([fd], [], [], 0.5)
            if r:
                data = os.read(fd, 65536).decode(errors="replace")
                if not data:
                    break
                fake.feed(data)
    finally:
        sys.stdout.write("\x1b[?1049l")
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


if __name__ == "__main__":
    main()
