#!/usr/bin/env python3
"""A stand-in for Claude Code, for testing tmux-droid without real sessions.

It names its process "claude", draws the bottom of a Claude Code 2.1 screen (spinner line,
input box between rules, permission dialog), and writes a transcript in Claude's JSONL format,
so the agent treats it like a real session. The screen formats are copied from real
Claude Code 2.1.314 screens captured 2026-10-30.

Behaviour:
- A submitted message is echoed into the transcript; after ~2 s of "working" (12 s if it
  contains "slow") the reply is a markdown sample.
- A message containing "run " gets a Bash tool call and a permission dialog. Keys 1-3 approve,
  4 or Esc declines.

Usage: fake_claude.py <transcript.jsonl>
"""

import ctypes
import json
import os
import select
import shutil
import sys
import termios
import time
import tty
import uuid as uuidlib

NB = " "


def set_proc_name(name):
    try:
        ctypes.CDLL(None).prctl(15, name.encode(), 0, 0, 0)  # PR_SET_NAME
    except Exception:
        pass


class Fake:
    def __init__(self, path):
        self.path = path
        self.history = []       # lines shown above the input box
        self.buf = ""           # input box contents
        self.work_until = 0     # while time < this, show the spinner
        self.work_start = 0
        self.pending = None     # ("reply", text) or ("dialog", tool_id, command)
        self.dialog = None      # (tool_id, command) while the permission menu is up
        self.title("e2e chat")

    # --- transcript ---
    def write(self, obj):
        obj.setdefault("timestamp", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        with open(self.path, "a") as f:
            f.write(json.dumps(obj) + "\n")

    def title(self, t):
        self.write({"type": "custom-title", "customTitle": t})

    def user(self, text):
        self.write({"type": "user", "uuid": str(uuidlib.uuid4()), "message": {"role": "user", "content": text}})

    def assistant(self, blocks):
        self.write({"type": "assistant", "uuid": str(uuidlib.uuid4()), "message": {"role": "assistant", "content": blocks}})

    def tool_result(self, tool_id, text):
        self.write({"type": "user", "uuid": str(uuidlib.uuid4()),
                    "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": text}]}})

    # --- behaviour ---
    def submit(self, text):
        self.history += ["❯ " + text.splitlines()[0]] + ["  " + l for l in text.splitlines()[1:]]
        self.user(text)
        self.work_start = time.time()
        # "slow" in the message: work long enough for the agent's 5 s state poll to see it
        self.work_until = self.work_start + (12 if "slow" in text else 2)
        if "run " in text:
            cmd = text.split("run ", 1)[1].strip() or "true"
            tool_id = "toolu_" + uuidlib.uuid4().hex[:12]
            self.pending = ("dialog", tool_id, cmd)
        else:
            self.pending = ("reply", text)

    def finish_work(self):
        kind = self.pending[0]
        if kind == "reply":
            reply = (f"You said: *{self.pending[1].splitlines()[0]}*\n\n"
                     "Here is some **markdown**:\n\n- a bullet with `inline code`\n- another bullet\n\n"
                     "```\ncode block line 1\ncode block line 2\n```")
            self.assistant([{"type": "text", "text": reply}])
            self.history += ["● " + reply.splitlines()[0], "✻ Brewed for 2s · done " + time.strftime("%-I:%M %p")]
        else:
            _, tool_id, cmd = self.pending
            self.assistant([{"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": cmd}}])
            self.history.append(f"● Bash({cmd})")
            self.dialog = (tool_id, cmd)
        self.pending = None

    def answer(self, key):
        tool_id, cmd = self.dialog
        self.dialog = None
        if key in "123":
            self.tool_result(tool_id, f"(ran {cmd})")
            self.assistant([{"type": "text", "text": f"Ran `{cmd}`."}])
            self.history += ["  ⎿  Done", "✻ Brewed for 1s · done " + time.strftime("%-I:%M %p")]
        else:
            self.tool_result(tool_id, "The user doesn't want to proceed with this tool use.")
            self.assistant([{"type": "text", "text": "Okay, I won't run it."}])
            self.history += ["  ⎿  Interrupted · What should Claude do instead?"]

    # --- drawing ---
    def draw(self):
        w, h = shutil.get_terminal_size((100, 30))
        rule = "─" * w
        if self.dialog:
            _, cmd = self.dialog
            bottom = [rule, " Bash command", " Run a test command", "╌" * w, f" {cmd}", "╌" * w,
                      " Do you want to proceed?", " ❯ 1. Yes",
                      "   2. Yes, and always allow access to this directory from this project",
                      "   3. Yes, and switch to auto mode · auto mode handles these prompts for you",
                      "   4. No", " Esc to cancel · Tab to amend"]
        else:
            bottom = []
            if time.time() < self.work_until:
                bottom.append(f"✻ Pondering… ({int(time.time() - self.work_start)}s · thinking with high effort)")
            bottom += [rule, f"❯{NB}{self.buf}", rule, "  e2e@fake", "  ⏸ manual mode on"]
        top = self.history[-max(0, h - len(bottom) - 1):]
        lines = top + [""] * max(0, h - len(top) - len(bottom)) + bottom
        sys.stdout.write("\x1b[H\x1b[2J" + "\r\n".join(l[:w] for l in lines[-h:]))
        sys.stdout.flush()

    def feed(self, data):
        """Handle raw input bytes: bracketed paste, Enter, Backspace, digits/Esc in the dialog."""
        i = 0
        while i < len(data):
            if data.startswith("\x1b[200~", i):
                end = data.find("\x1b[201~", i)
                end = len(data) if end < 0 else end
                self.buf += data[i + 6:end].replace("\r", "\n")
                i = end + 6
                continue
            c = data[i]
            i += 1
            if self.dialog:
                if c in "1234":
                    self.answer(c)
                elif c == "\x1b":
                    self.answer("4")
                continue
            if c in "\r\n":
                if self.buf.strip():
                    self.submit(self.buf)
                self.buf = ""
            elif c in "\x7f\x08":
                self.buf = self.buf[:-1]
            elif c == "\x03":
                self.buf = ""
            elif c == "\x1b":
                pass
            elif c.isprintable():
                self.buf += c


def main():
    set_proc_name("claude")
    fake = Fake(sys.argv[1])
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    tty.setraw(fd)
    sys.stdout.write("\x1b[?2004h")  # ask the terminal for bracketed paste, like Claude Code
    try:
        while True:
            if fake.pending and time.time() >= fake.work_until:
                fake.finish_work()
            fake.draw()
            r, _, _ = select.select([fd], [], [], 0.5)
            if r:
                data = os.read(fd, 65536).decode(errors="replace")
                if not data:
                    break
                fake.feed(data)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


if __name__ == "__main__":
    main()
