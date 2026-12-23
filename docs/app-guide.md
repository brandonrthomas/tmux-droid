# App guide

What each screen does. The app has three screens: the inbox, a thread, and Servers.

## Inbox

Every pane on every connected server, newest activity first. Pinned panes come first, in the order you pinned them.

### Header

- **tmux sessions:** the first time a server connects, the app asks which tmux session its inbox should show (or creates a new one); the choice is kept. The question waits until the inbox is on screen, so a back swipe from a thread isn't interrupted. Tap a connected server's pill → **Switch tmux session** to change it, or **Reconnect**. The pill reads `server · session`. Panes of the other sessions aren't followed until you switch to them; their pins and unread marks are kept. **Don't ask again** shows every session of that server and stops the question there (**Switch tmux session** still works, and choosing one there turns the question back on for when that session is gone). A tap outside the dialog closes it until the next connection.

- **+**: create a tmux window (see [New window](#new-window)).
- **⚙**: the Servers screen.
- A pill per enabled server with a coloured dot: green connected, blue connecting, red failed or retrying, grey off.
  Amber with `name  helper 0.1.0` means connected, but the server's helper is older than the app expects (0.4.0). Everything still works that the old helper supports; update it (see [Outdated helper](#outdated-helper)).
  Tap a pill to reconnect that server.

### Pane rows

- An agent in an sbx sandbox shows `sbx: <workspace>` (its sandbox workspace's name) where other rows show their folder; the inbox filter matches it too.

- **Long-press** a row to pin it to the top (📌 by its time); long-press again to unpin. Pinning scrolls the inbox up to show the row. Pins are kept across restarts. A pinned pane that closes loses its pin (also after a tmux server restart, once the app sees that server's new pane list). An empty pane list (what a helper sends when listing fails) changes no pins or unread marks. Deleting a server drops its pins; renaming it keeps them.
- While the inbox is scrolled to the top, it stays there when a row moves to the top (a pin, new activity), so that row is visible.

- A coloured rail on the left edge shows the state of agent panes: amber **Needs you** (a menu is waiting), blue **Working**, green **Ready** (idle, your turn). Lilac marks a **Live** pane. No rail: unknown, or a plain shell.
- Title: `✦` (Claude), `π` (pi), `◆` (Codex) or `▲` (agy, the Antigravity CLI) in the state colour, then the name: the first non-blank of the session name, the tmux window name, the command. Time since last activity on the right (`now`, `5m`, `2h`, `3d`).
- Second line: the state word, **Live** for a pane that changes constantly (a log, a ticker; it stays where it is instead of jumping to the top), the server (when more than one is enabled), then `session:window.pane` and the directory in monospace (home shortened to `~`; a long one is cut from the start, so the folder's name shows).
- What counts as activity: a new message in an agent pane's conversation; new output in a shell; starting or quitting a full-screen program like htop (its redraws don't count).
- Tap a row to open its thread.

### Filters

Tabs under the search box, each with its count. The selected one is underlined.

| tab | shows |
|---|---|
| All | every pane |
| Your turn | agent panes that need you or are ready |
| Agents | Claude, pi, Codex and agy panes |
| Shells | everything else |

### Search

- The search box filters the list as you type. It matches the name, directory, command, window name, tmux session name, server name and pane title, case-insensitive.
- With 2 or more characters typed, a **Search conversations for "…"** button appears.
  - It runs `search` on every connected server and shows hits above the panes: the pane name, the match count, and the latest matching snippet (`You: …`, or the agent's name: `Claude: …`, `pi: …`, `Codex: …`, `Antigravity: …`). Snippets are plain text: markdown marks and link targets are dropped, and a table row reads as its cells joined by ` · `.
  - A message matches when it contains every word you typed. Only your messages and the agent's reply text are searched, in live agent panes (Claude, pi, Codex, agy). Only the current branch counts, as in the chat: messages a rewind left behind (Claude, pi's `/tree`, agy's `/rewind`) don't match. A Codex search also covers the conversation before a rewind or fork. Notices ("Interrupted", "Conversation compacted") never match.
  - Tap a hit to open that thread.
  - Changing the query clears the results. Per-server errors show in red.

## Thread

One pane. The top bar shows the name and, under it, the state word, the agent's model (agent panes), the server and the directory, on one line: the state and the server always show in full, while the model and the directory are cut short with `…` when space runs out (the directory from its start, so the folder's name shows). A line under the top bar carries the state colour.
Back (the top bar's arrow) leaves only the screen it was tapped on: a quick double tap lands on the inbox, never past it.
The state reads **Needs you** as soon as a menu is on screen, even before the next state poll.

### Chat view and screen view

- A Claude (`✦`), pi (`π`), Codex (`◆`) or Antigravity CLI (`▲`, agy) pane opens in the **chat view**, including agents in sbx sandboxes. A freshly started agent (and Codex or agy after `/clear`) has no session file until its first message; Claude after `/clear` has a new file with no messages in it yet. Either way the chat view says "No messages yet" with the intro card (below), and the conversation appears within about 5 seconds of the first message being written. A new session in the same pane (`/new`, `/clear`) is picked up the same way: the old messages go at once, and the chat shows the fresh session (its intro card, or its first messages). Every other pane shows the **screen view**.
- A chat with no messages yet (a fresh agent, or right after `/clear`) shows a card read from the agent's screen: name and version, model, folder, and its status lines. It appears within one pane refresh (about 5 s) of the agent starting.
- In chat view the header shows the agent's model and effort (e.g. `Opus 5.5 · high`, pi's model and thinking level), read from its session file; Claude's `/model` and `/effort` count at once, and a model whose effort isn't known yet shows without one (not in the screen view, where the agent's own footer shows them). For agy, its screen footer (`mode · model · effort`) wins once seen, also before agy has a session file (a fresh agy, or after `/clear`), since agy's file records a change only with the next message.
- An orange **guess** in the header means the helper couldn't match the pane to its session exactly and picked by a fallback (the newest session in the folder, start times): the chat may be another conversation there. Use the screen view to check.
- Links: bare `http(s)://` URLs in the screen view, the live bubble and your own messages are tappable, and so are terminal hyperlinks (OSC 8) on the screen and markdown links in replies. `http(s)` links open in the browser; links to other schemes (`mailto:`, `intent:`) show as plain text.
- **File links** open the file from the server (helper `file`, read-only): markdown links in replies, terminal hyperlinks on the screen, and on an agent pane's screen an underlined label of one of its replies' links or an underlined path (Codex draws its links that way, with no target). A link may be relative (to the agent's folder, its process's working directory; a plain pane's current folder), absolute, `~/…`, `file://…` (agy) or an editor's `vscode://file/…`, with an optional line (`#L12`, `:12`). Codex's older `【F:path†L12-L20】` citations become such links.
  - Markdown (`.md`) opens rendered (math too); its own links open relative to its folder.
  - Text and code (any file that reads as UTF-8 text) opens in a monospace viewer, scrolled to the linked line and highlighted; select text, or **Copy** for all of it.
  - Images open full screen, as pasted images do.
  - Tapping a file link first shows its full path and size (a link's label doesn't show where it points). A file the viewer can show (markdown, text, web pages, images, up to 2 MB) offers **View** or **Download**; anything else (`.zip`, `.pdf`, …, up to 50 MB) offers **Download** or **Download & open**, which hands it to an app that opens its type. The viewer has **Copy** (text) and **Download** buttons.
  - Link forms: relative or absolute paths, `~`, `file://`, editor URIs (`vscode://file/…`), and `sandbox:/…` (ChatGPT's download links, which Codex writes).
  - The viewer opens over the thread: **Back** returns to it as it was. Long-press the path at the top to copy it. Markdown, text and images view up to 2 MB.
  - Errors show as a toast: not found, a folder, too big, can't read. A helper older than this feature says to update it.
- States: **Working** while it works; **Needs you** only while a question or permission menu is on screen; otherwise **Ready**. A dot by a row's time (any pane) means it changed since you last looked at it (opening the pane, or having it open, marks it seen).
- In those panes, the **Screen** / **Chat** button switches between the two. The thread reopens in the view you left it in (kept while the app runs).
- pi runs full-screen, so its screen view is only the visible part; PgUp/PgDn scroll pi's own history.
- While the agent is busy, a row with a small spinner above the composer shows its status line: Claude's spinner text (`Pondering… (12s · …)`), pi's `Working`, `Compacting context...`, `Retrying …`, Codex's `Working (3s • esc to interrupt)`, or agy's `Generating...`, `Running command...` or thought summary. Hints such as Claude's footer or agy's tips don't show there. Chat view only (the screen view shows it anyway).
- **Pinch** with two fingers to size the text: chat and screen views each keep their own size, remembered across restarts.
- **Drag to rearrange**: hold a key-row button for a moment, then slide it left or right; it drops where you let go, and the row scrolls to keep it in view (a quick swipe still scrolls the row).
- **The key row is yours to arrange**: ⋮ → **Edit key row** lists the shown buttons in order (↑ ↓ to move, ✕ to hide) and the hidden ones (tap to add; more keys like ← → ^D ^Z ^L ^R are there). **Shift** latches like Ctrl and Alt: the next key goes as Shift+key (Shift+Tab is sent as `BTab`), an empty Send sends a new line, and Send with text pastes it and then a new line, not a submit. The new line goes as Ctrl+J (a line feed), since tmux 3.4 can't send Shift+Enter; Claude, Codex and agy all take it as a new line, while a shell runs the line. It's added after Alt in an existing row once. **Your own button** can be **Send now** or **Toggle**: a toggle stays on until the next key; `C-`, `M-`, `S-` toggles combine with that key, any other keys (a tmux prefix like `C-b`) go just before it. It takes a label and either tmux key names (`C-a d`, `Escape :w Enter`) or text to type into the pane (no Enter). **Reset** restores the default row. Kept on the phone across restarts.
- **Insert** (key row) puts the message box's text into the pane without pressing Enter (a bracketed paste, as Send does), so you can finish or edit the line there. An empty box does nothing, and so does live mode (the box is hidden there). After a rewind it replaces the old message in the agent's input line, as Send does.
- The **paperclip** (key row) picks files of any type, several at once (Photos is one of the picker's sources), and copies each to the server (`~/.cache/tdroid/uploads`; files over a week old are deleted at the next upload). In a Claude, Codex or agy pane it waits in a tray above the message box (uploaded at once; ✕ removes it) and goes with your next Send: each path is pasted on its own (an image's becomes `[Image #N]` in Claude and Codex and an attachment in agy; any other file's stays as its path, which the agent can read), then your text. Files other than images go as they are, up to 20 MB; non-images show their name in the tray. Images up to 3.5 MB in PNG, JPEG, WebP or GIF go as they are (an image with no EXIF orientation, such as a PNG, counts as upright); larger ones (up to 60 MB), HEIC and photos turned by their EXIF orientation are re-encoded as upright JPEGs, at most 2048 px on the long side. Files to one server upload one at a time, in 512 KiB parts (helper 0.3.0 or later; an older helper takes files up to 4 MB in one piece), so typing keeps going meanwhile. Send waits while an upload is running, and sends nothing (the tray and your text stay, with a note) while an attachment has failed (tap it to retry, or ✕ to remove it), when the pane no longer runs Claude, Codex or agy, or while the server is offline. In an agy pane files need a message: agy ignores Enter with only files, so Send with an empty box keeps the tray and says so. A file's name shows under the tray's ✕, broken after `.`, `_` or `-`. Elsewhere the path is added to the message box as text; that upload carries on if you rotate the phone or leave the thread, and the path is in the box when you come back. Not for agents in sbx sandboxes yet: the file lands on the host, outside the sandbox.
- Images pasted with a message show as thumbnails in its bubble (Claude's `[Image #N]` placeholders are dropped). Tap one for full screen; pinch to zoom there, tap to close. One that didn't load says **tap to retry**.
- Queued messages (typed while the agent works; pi's, Codex's and agy's read off their screens, one line each) show at the bottom of the chat, dimmed, marked **Queued**, until the agent takes them in. For Codex, messages sent with Enter while it works (it delivers them after its next tool call) come first, then those queued with Tab.
- **Wrap** / **No wrap** (screen view only) toggles line wrapping. Without wrap, the screen scrolls sideways. With wrap, a line that starts indented keeps its indent on the wrapped rows (a hanging indent equal to its leading whitespace, at most half the view's width, so a deeply indented row still has room), and no blank rows are added.

Chat view:
- Your messages are bubbles on the right. The agent's replies are markdown bubbles on the left; a single line break in a reply stays a line break, as in the agent's own screen. A table in a reply sizes each column to its longest cell (about 3 to 36 characters; a longer cell wraps, none is cut) and scrolls sideways when it is wider than the chat; one with more than 100 columns shows as its markdown source. A very long reply (over 20,000 characters) says "Formatting a long text…" for a moment first.
- Math in a reply (`$…$`, `\(…\)`, and `$$…$$` or `\[…\]` on a line of its own) shows as Unicode text, as agy's screen shows it: `$\operatorname{tow}_0(x) \le \varepsilon$` reads `tow₀(x) ≤ ε`, `\frac{n+1}{2}` reads `(n+1)/2`. Limits: a power or index with a character that has no Unicode superscript or subscript reads `^(…)` or `_(…)`, so nested powers read `2^(2^(2ˣ))`; matrices and other environments lose their layout (`&` is a space, `\\` a line break); an unknown command shows its name. A price (`$5 and $10`), `\$`, and code are left as written.
- Notices show as a dim centred line, not a bubble: **Conversation compacted** (Claude's or Codex's `/compact`) and **Interrupted** (you stopped Claude or Codex mid-turn).
- Only the current branch of the conversation is shown. After a rewind, the abandoned messages leave the chat: at once for Claude's "Restore conversation" and agy's rewind (Esc Esc or `/rewind`; also one done while the app wasn't looking, when you open the pane), within a second or two for Codex's (Esc Esc; a fork shows the conversation up to that point at once), and as soon as the next message is written for an edited Claude message and pi's `/tree`.
- Thinking shows as a collapsed `▸ Thinking` line. Tap to expand.
- pi, Codex and agy write a message to their session file only when the message is finished. While one works, the bottom of its chat shows a live bubble labelled with the agent's name (**Live from pi's screen**, **Live from Codex's screen**, **Live from Antigravity's screen**): the reasoning and reply it is streaming, copied from its screen with the agent's own colours (pi's reasoning is dim italic). It's replaced by the real messages when the agent finishes them. It holds the whole turn since you opened the pane (rows that scroll off the agent's screen stay), with the agent's line wrapping undone so sentences wrap at the phone's width (a row that starts a list item stays its own line); an indented line keeps its indent (at most half the bubble's width), with no blank rows added. Past about 40% of the screen it keeps its height and scrolls inside: drag in it to read back (the text you're reading stays put as more arrives), and it follows the stream again once you're back at its bottom. Tap the bubble to hide it for the rest of the turn; tap the status row ("show live") to bring it back.
- Tool calls are cards: `✓` done, `✗` error, a small spinner while still running, then the tool name and a one-line summary. A summary that is a file path is cut from the start, so the file name shows. Tap a card to show the full input and output. Cut-off output ends with `…` and a `(truncated)` line.
  - Codex: a command shows as a running Bash card as soon as Codex starts it, and gets its output when it completes. It stays running when Codex moves on before it ends (a steer, a long command), until it completes.
  - agy: `run_command` is a Bash card (`✗` when the command exits non-zero), `read_file`, `write_file` and `edit_file` are Read, Write and Edit cards with the file's path as the summary. A command agy moves to the background stays running until its task reports, and then shows that report. A call you closed with Esc at its approval turns `✗` "Cancelled" when your next message arrives (agy writes no result for it).
- Subagent (sidechain) messages are dimmed.
- A command typed as `! cmd` in Claude shows as you typed it, with what it printed in an **Output** card under it (tap to open).
- **^C** once only readies an agent's exit, for under a second. When the agent's screen says so, a banner (**^C again exits Claude**) shows for 4 s more, and ^C during that time exits. The view then changes to the shell's screen within about a second of the agent being gone.
- The view follows new messages (and the live bubble) only while your last scroll ended at the very bottom. Scroll up and it stays put; **↓** in the lower right corner goes back to the newest message and follows again.
- **Load older** at the top fetches 50 more messages. It shows only when there are older messages (helpers before 0.2.0 can't tell, so it always shows at first).
- Text in bubbles, cards and the screen is selectable.
- Code blocks in replies, and a tool card's input and output, have a copy button at the top right (in a code block, above the first line, so it covers no code). It copies the code without the fence lines (and without the `(truncated)` line), and shows **Copied** for a moment.
- Files named in plain text are links too: a path in a code span (`` `docs/notes.md` ``, `` `src/a.py:12` ``: rooted, or with a known file extension), which is how Claude usually refers to files, and a bare `file://` URI, as agy writes them. Fenced code is left alone.
- If a message you send isn't followed by any screen or chat update within 4 s, the app reloads the view (as leaving and reopening the thread does) and says so in a banner, with the link's state and how long ago the server last sent anything.
- Codex's inline directives (private-use characters around `cite`, `genui`, `visualize`): a `visualize` becomes a **Visualization** link to its HTML file, which opens rendered in the viewer (scripts on, no access to the phone's files; files it loads by relative path don't load; a web link you tap opens in the browser; a page that crashes says so and can still be downloaded); the others, references to its web results, are left out.
- Every reply has a copy button under it at the left: it copies the whole reply as markdown, as the agent wrote it (math as LaTeX, not the Unicode shown).

Screen view:
- The pane's screen in monospace, with its colours, and the pane's tmux scrollback above it: up to 500 lines on open, then every line that scrolls off, up to 2,000 kept. Full-screen programs (Claude, htop, vim, pi in fullscreen mode) have no scrollback here; a finger drag scrolls their own history instead. If the program has mouse reporting on (Claude, full-screen pi), the drag goes out as mouse-wheel notches, one per 1.5 text lines dragged; otherwise as PgUp/PgDn, one per 40% of the view's height.
- Blank rows at the bottom are dropped. In a full-screen program, runs of blank rows inside the screen (pi leaves a band between its conversation and its footer) are collapsed to one. The screen is anchored to the bottom of the view, so a short screen sits just above the composer.
- The view stays at the bottom while you're there: on new output, and when Wrap or a pinch changes the text's height. Scroll up and it stays put; the **↓** button jumps back to the bottom (on an idle pane too) and follows again. A full-screen program scrolls inside itself: for Claude, ↓ shows while Claude says it is scrolled up and sends Ctrl+End; for others it shows after you drag up and scrolls the program back down (scrolling with the PgUp key isn't counted). With No wrap it also shows while the view is scrolled sideways, and brings it back to the start of the lines.

### Composer

- Type and press the round send button. The text is pasted into the pane as one paste, then Enter is pressed. Because it's an ordinary text field, the keyboard's swipe typing, autocorrect and voice input work.
- **Send with an empty box sends a bare Enter.** Useful after **↑** recalls a shell history line. The button's description (for TalkBack) is "Send Enter" then, and "Send" once there is text or a file in the tray.
- While a numbered menu is on screen, Send is disabled with an empty box, because Enter would pick the highlighted option. Use the menu buttons, or the **⏎** chip if you mean it. The same goes for a menu or dialog the app has no card for, while the header says Needs you.
- **Screen layout not recognised: check Screen before sending** shows when the helper finds no menu, busy line or input box it knows on an agent's screen for about 3 s (8 s for an agent that just started). A bare Enter and the Agent menu are off then; a message still goes.
- **A message that wasn't delivered comes back** to the message box, with the reason in the status strip (for example a menu that came up before it arrived: nothing is typed into that menu). If you had already typed something else, your draft stays and a line offers the returned text: tap it to put it before the draft.
- **Text waiting in the agent's input line** (Claude, Codex, agy) that isn't in the message box: the chat view says so above the key chips (`In Claude's input line, not sent: “…”`). Tap that line to edit the text here; Send then replaces it. **Esc right after sending** makes Claude withdraw the message and put its text back there: an empty message box takes it at once. A long message, which Claude shows there only in part or as `[Pasted text #1 +120 lines]`, comes back whole when it is in the chat; otherwise, or with an image in it, the line says so and the text is edited in the screen view. The withdrawn message stays in the chat until you send the next one.
- **After a rewind** (Claude's "Restore conversation", Codex's Esc Esc, agy's Esc Esc or `/rewind`), the agent puts your old message back in its input line. An empty message box takes it, to edit: Send then empties the agent's input line first and sends your version, instead of adding it after the old text; if the line won't empty, nothing is sent and the status strip says so. With a draft already in the box, the box keeps your draft, and an amber line says what the agent's input line holds and that Send adds to it.
- The placeholder says "Message Claude", "Message pi", "Message Codex" or "Message Antigravity" in an agent pane (chat and screen view alike) and "Command" in any other pane. With Ctrl or Alt latched it names them (see below); with Shift latched it says "Send adds a new line".
- An unsent draft stays in its pane's box while the app runs: leaving the thread or opening another pane keeps it. A force-stop (or Android ending the app) loses it.

### Live mode

The **⌨** button left of the composer switches live mode on and off.
- On: every key you type goes straight to the pane as you press it, like a terminal, each exactly once, however fast you type. Backspace sends a backspace; the keyboard's Enter key and the send button send Enter. A "Live: every key goes straight to the pane" line and a lilac border show that it's on.
- The keyboard is put in password mode so it commits each key at once. That means no swipe typing, suggestions or autocorrect while live mode is on; switch it off to write prose.
- An unsent draft waits behind it: Enter and Send don't touch it, and it is there when you switch live mode off.
- Turning it on in an agent pane (Claude, pi, Codex, agy) switches to the screen view, where the typing echoes.
- Ctrl and Alt work as usual: latch one, and the next key you type goes out modified.
- Each key is a round trip to the server, so expect a little lag on a slow connection.

### Key chips

The row above the composer. Each key chip sends one key to the pane immediately. The default row, most used first:

| chip | key |
|---|---|
| Esc | Escape |
| ⇧Tab | Shift-Tab |
| ↑ ↓ | Up, Down |
| ^C | Ctrl-C |
| Tab | Tab |
| 📎 | attach files (the paperclip, see above) |
| ★ | snippets (see below) |
| Ctrl | sticky modifier (see below) |
| ⏎ | Enter |
| ⌫ | Backspace |
| PgUp PgDn | Page Up, Page Down: scroll full-screen programs (pi, less, vim), which keep their own history; tmux has none for them |
| Insert | the message box's text without Enter (see above) |
| Alt, Shift | sticky modifiers (see below and above) |
| Fn | a menu of F1–F12; tap one to send it |
| Del | Delete |
| Home End | Home, End (start and end of the line in a shell) |
| 1 2 3 | the digits |
| y n | the letters |

A saved row whose built-in buttons are still the old default, in order (★, 📎, Insert, Ctrl, Alt, Shift, Fn, Esc, ^C, …), moves to this order at the next start, with your own buttons kept after it; a row you arranged is kept as it is.

**Ctrl and Alt** are sticky: a tap latches one (it lights up), a second tap releases it. While latched:
- the next key chip goes out modified, at once: Alt + ↑ sends `M-Up`, Ctrl + Fn → F5 sends `C-F5`, Alt + ^C sends `C-M-c`;
- or Send turns each character in the box into a modified key, with no Enter after: Ctrl + `r` sends `C-r`, Ctrl + `ab` sends `C-a C-b`. With an empty box, Send sends the modified Enter (Alt+Enter is a newline in Claude Code);
- the box's placeholder says which modifiers are latched. Either way, they release after use.

### Menu card

When the pane shows a menu, a card appears above the key chips. Menus: Claude's numbered ones (permission prompt, AskUserQuestion, `/model`) and its unnumbered lists (the folder-trust prompt, `/rewind`'s list of your messages, `/resume`), Codex's approvals, `/model` steps, rewind (Esc Esc), `/resume` and pop-ups (the start-up "Codex Recap": its items and **Esc · Dismiss**), pi selectors (`/model`, `/thinking`, `/settings`, …), and agy's menus (approvals, the trust prompt, `/model`, `/rewind`, `/resume`).
- The question, its detail (for example the command; for Claude's `/rewind` confirmation, whether the code will be restored and its `⚠` warning), and one button per option. An option's description, when it has one (AskUserQuestion; `/rewind`: Claude's "No code changes", agy's age such as `(5m ago)`), shows under its label.
- AskUserQuestion with previews also shows the highlighted option's preview. Once the question's call is in Claude's transcript (within about 2 s), that is the call's whole preview, as markdown; until then it is what the screen shows, where a cut box ends with `✂ N lines hidden`.
- In a numbered Claude menu a button sends that option's digit, and Claude Code answers on the digit alone. The exception is AskUserQuestion with previews, where a digit only moves the highlight: its buttons send the digit, then Enter.
- Everywhere else (items with no numbers, Codex and agy menus) a button sends the arrow presses to reach that item from the highlighted one, then Enter. pi marks the highlighted item `→`; a long pi list shows only its visible page, and PgUp/PgDn or ↑/↓ move it. A long agy list also shows its visible page, with its position (`[8-12 of 12 items]`) in the detail, and so does a long Claude `/rewind` list, with its `↑ N more` / `↓ N more` rows in the detail.
- AskUserQuestion with several questions ends on a **Review your answers** card: your answers as its detail, then its Submit and Cancel buttons.
- Claude's `/resume` with no other session in the folder ("No sessions in this project yet") gets a card with one button, **Esc · Close**.
- Codex's `/model` steps add **Esc · Back** (its own "esc back"), and when the list goes on below the screen, `↓ more in the screen view` in the detail. Its rewind card names the message it highlights (`Highlighted: …`) first in the detail.
- One tap answers one menu: after a tap the card ignores others until the menu on screen changes (3 s at most, or until an error), and for 0.4 s in any case, so a double tap can't answer the next menu. If another menu has come up on the server meanwhile, nothing is sent and the status strip says so. The effort buttons, and Codex's Earlier / Later message, take repeated taps.
- While the keyboard is up, the card shrinks to one row: the question and a button per option with its key, or its place in the list.
- The card is capped at a third of the screen and scrolls inside. A new menu starts scrolled to its top (the question); moving the highlight in the same menu keeps your place.

### Snippets

Saved texts, stored on the phone. Open them with the **★** chip.
- Tap a snippet to put it in the composer, followed by a space, with the cursor after it. It is not sent. If the composer already has text, the snippet is appended after a space.
- **Save draft as snippet** (shown when the composer isn't empty) adds the current draft at the top.
- Long-press a snippet to delete it.
- A fresh install starts with a few examples: `continue`, `yes, go ahead`, `run the tests`, `/compact`, `/clear`.

### Status strip

Above the menu card and chips:
- When the server isn't connected: its status, and how many messages are queued (`· 2 queued`). Only text you send or paste is queued, and it goes out only if the server reconnects within a minute. Text queued for a minute is dropped then, even while still offline, and the strip says how many. Keys, live typing and scroll gestures are never queued: while disconnected they aren't sent, and the strip says so.
- When the open pane no longer exists (closed or killed): "This pane is gone". The thread keeps its last title and view (the chat for an agent pane); Send and Insert are off, and your draft stays in the box.
- When the server's helper is outdated: an amber `helper 0.1.0 is out of date; update it to 0.4.0 (see docs)`.
- Errors (for example a failed `open` or "Load older"). Tap an error to dismiss it.

### Agent button

The agent's glyph in a Claude (`✦`), Codex (`◆`) or agy (`▲`) pane's top bar opens one menu for every harness: **Model & effort**, **Rewind** and **Resume**. Each sends that harness's own command, so the harness opens its own menu and its [menu card](#menu-card) appears, in chat and screen view alike; your draft in the message box stays.
- Claude: `/model`, `/rewind`, `/resume`. agy: `/model`, Esc Esc for Rewind (agy's chat-only picker: "Workspace and artifact files are left untouched"; greyed out while agy works, since its first Esc would stop the turn), `/resume`. agy's own `/rewind`, which you can still type, rewinds the chat **and puts the workspace files back** as they were at that message, without asking. Codex: `/model` (the model, then its reasoning level), Esc Esc for Rewind (a card picks an earlier or later message with h / l, then Enter puts it back in Codex's composer, which shows in the screen view the button switches to, and in an empty message box; greyed out while Codex works, since its first Esc would stop the turn), and `/resume` (a card with this folder's sessions and **Esc · Close**).
- **Claude's model card** sets the model and its effort in one visit: tap a model to highlight it (✔ marks the one in use), **−** / **+** for the effort, then **This session only** or **Save as default** (for new sessions too, as on the computer). **Esc** leaves it as it was. Claude's own "More models" row isn't on the card: use the screen view.
- agy's model card adds **← Less effort** and **→ More effort**, with the current level (`Effort: medium`) first in the detail; they move the level without closing the menu. Picking a model there, or with Enter in Codex, saves it as that harness's default, as on the computer.
- Off while a menu is already on screen (a command typed there would land in that menu; also one the app has no card for, while the header says Needs you, or a screen the helper doesn't recognise), while the server is offline, and for a gone pane. The command is typed into the agent's input line: while that holds text the message box didn't take from it, the items are off too ("Empty Claude's input line first"); text it did take (after a rewind) is emptied first.
- Rewind while Claude works: Claude queues `/rewind` and shows its list when the turn ends, and a toast says so. Not for pi yet.

### ⋮ menu

- **Rename window**: renames the tmux window holding this pane. The dialog opens with the old name selected, so typing replaces it.
- **Split pane**: splits this pane, then opens the new pane's thread. Back returns here.
  - **Right** (side by side, the default) or **Below**.
  - **Directory**: starts as this pane's directory; the folder icon opens the [folder picker](#folder-picker).
  - **Command** (optional): for example `claude`. Empty runs the default shell.
  - Errors show in the dialog. A helper older than the app has no `split-pane` and answers with an error.
- **Kill pane**: asks for confirmation, naming the pane by its place (`Kill pane work:4.1?`, since split panes often share the window's name), then kills the pane and whatever runs in it, and returns to the inbox.

## New window

From **New** in the inbox.

- **Server**: one chip per connected server.
- **Directory**: defaults to `~`. The helper expands `~` to the SSH user's home. Type a path, or tap the folder icon for the [folder picker](#folder-picker).
- **Command** (optional): for example `claude`. Empty runs the default shell.
- **Window name** (optional).
- **Create** makes the window in a session tmux picks, then opens its thread. Errors show in the dialog, under Directory, and go once you edit a field; a directory that doesn't exist is one (`no such folder: <path>`), rather than a window opened in `~`.
- With the keyboard up, the dialog fits above it and scrolls. The same holds for Split pane and Edit key row.
- The keyboard's Next (or Tab) moves from Directory to the next field, past the folder icon (in Split pane too).

### Folder picker

Browses folders on the selected server (the pane's server, for Split pane).
- Starts at what the Directory field holds, or `~` if it's empty. The path is shown at the top on one line, cut from the start (`…/src/app`) so the current folder's name shows.
- Tap a folder to open it; **↑ Up** goes to the parent (not shown at `/`).
- **Hidden folders** also lists folders whose names start with a dot.
- **+ New folder** (under Up) opens a name field, focused with the keyboard up: **Create** makes that folder inside the current one on the server and opens it. One name, no `/`.
- **Choose this folder** puts the current path into the Directory field. You can still edit it by hand.
- A folder that can't be read shows the error in red and keeps the previous list. If the starting path fails, a **~ (home)** row lets you start from home.
- More than 500 folders: only the first 500 are listed, with a note saying so.
- Needs a helper with `list-dirs`; an older one answers with an error.

## Servers screen

### This phone's public key

- The phone's SSH public key in OpenSSH format, with a **Copy** button.
- Add it to `~/.ssh/authorized_keys` on each server.
- The key is generated on first use and stays the same until the app's data is cleared. See [security.md](security.md).

### Background notifications

- A switch. Turning it on asks for the notification permission (Android 13+) and starts a foreground service, which shows a low-priority "Watching tmux panes" notification while it runs.
- While it's on, the service also starts after a reboot (once the phone is first unlocked) and after an app update, without opening the app.
- A battery line shows whether the app is exempt from battery optimization. **Allow unrestricted battery** opens Android's prompt. Without the exemption, Android may cut the connection while the phone sleeps.

### App lock

- **Require unlock**, on by default. The app asks for your fingerprint, face or screen lock when it starts, and when you come back after more than 5 minutes away.
- The prompt opens by itself. If you cancel it, the app stays on a locked screen; tap **Unlock** to try again. Back from the locked screen closes the app.
- Notifications keep arriving while it's locked. Tapping one asks for the unlock first, then opens the thread.
- A dialog or menu that was open (kill, rename, split, a full-screen image, the ⋮ menu) is hidden while locked and comes back after the unlock.
- With no screen lock set on the phone, the app can't lock, and this section says so in amber.
- More: [security.md → App lock](security.md#app-lock).

### Server cards

One card per server (see [Configuring servers](#configuring-servers)). Each card has:
- the name and an on/off switch;
- the connection status (`tmux 3.4` when connected; in amber, the outdated-helper warning instead);
- **Name**, **Host or IP**, **User**, **Port** fields and **Save** (enabled once something changed and the form is valid);
- the pinned host-key fingerprint (`SHA256:…`), or "not pinned yet";
- **Forget host key**, shown once a key is pinned. It also reconnects the server, which pins the key it sees then. Shown too when the saved pins couldn't be read;
- **Delete**, with a confirm step. The app forgets the server; nothing on the server changes.

Saving or toggling a server drops its connection, then reconnects with the new settings if the server is on.

If the saved server list or host-key pins can't be decrypted (a damaged file, or the phone's Keystore key is gone), the app starts without them and says so in red at the top of this screen. The unreadable file is kept as `servers.enc.bad` or `hostkeys.enc.bad` in the app's files. Without its pins, a server is refused until you tap **Forget host key** on its card.

### Configuring servers

- No servers are built in. With none configured, the inbox shows **Add a server**, and the Servers screen opens with the add form.
- **+ Add server** at the bottom of the Servers screen: **Name** (unique, no `/` or `|`), **Host or IP**, **User**, **Port** (1–65535, default 22). **Add** saves and connects.
- The server needs tmux, python3 and the helper at `~/.local/bin/tdroid-agent` ([helper.md](helper.md)), and this phone's public key in `~/.ssh/authorized_keys`.
- The list and the host-key pins are stored in the app's private files, encrypted with a key in the Android Keystore ([security.md](security.md#data-on-the-phone)). Versions before 0.2 kept them in plain preferences; the first start of 0.2 moves them over and deletes the old copies.

### Outdated helper

- The helper reports its version when it connects. If it's older than 0.4.0, the app warns: an amber pill in the inbox, the warning on the server's card, and a banner in that server's threads.
- Nothing is blocked. An old helper answers ops it doesn't know with an error, and the app drops those replies for typed input. For example, a helper from before live mode has no `type` op, so live-mode typing does nothing.
- Fix: install the current `agent/tdroid_agent.py` on that server ([helper.md → Install](helper.md#install)), then tap the server's pill to reconnect.

## Notifications

With background notifications on and the app not on screen:

| when | notification |
|---|---|
| An agent pane (Claude, pi, Codex, agy) becomes waiting | **"<name> needs you"**, with the menu's question and the last detail line (for example the command). "Waiting for input" if there is no menu. |
| An agent pane goes from working or waiting to idle | **"<name> finished"**, with server · directory. |

- One notification per pane. A newer one replaces it.
- A pane's notification is removed when it starts working again, when it leaves waiting, or when you open its thread.
- Opening the app removes all pane notifications.
- Tapping a notification opens that pane's thread.
- Nothing is posted while the app is on screen.
- Channels: "Pane alerts" (high importance) and "Background connection" (minimum importance, for the service notification). Both can be tuned in Android's notification settings.

## Connections in the background

| app state | connections |
|---|---|
| On screen | All enabled servers connected; the open thread streams live. |
| Off screen, notifications off | Helpers switch to background mode at once; connections close after 60 s. |
| Off screen, notifications on | Connections stay up in background mode; only pane-list and state changes flow. |

- On screen, the app sends an SSH keepalive every 15 s and pings the helper every 30 s. Off screen it slows to 60 s and 90 s, to wake the radio less. The switch takes effect at the next tick, without reconnecting.
- A dead link is noticed when a ping goes unanswered for 10 s, so off screen that can take up to about 100 s.
