# Security model

## What the phone can do

- The phone logs in with an ordinary SSH key. There is no forced command, so the key can do anything the server user can.
- Every tmux pane of that user is listed and fully interactive. Nothing is filtered or hidden.
- Anyone who can use the unlocked phone and open the app can read and type into those panes, unless the app lock is on (see below).
- Pane output can't open arbitrary things on the phone. A link that fails to open is reported, never fatal. Two kinds of link are tappable; `intent:` and other schemes show as plain text:
  - `http(s)` links go to the browser.
  - File links (`file:`, `sandbox:`, an editor's `vscode://file/…`, or a plain path) name a file on the **server**. A tap has the helper read it as the SSH user (regular files up to 50 MB), then you choose View or Download.
- A viewed web page (`.html`) runs its scripts and can load things from the internet. It can't read the phone's files.
- Uploads are bounded on the phone: files up to 256 MB, images up to 60 MB (large ones are re-encoded), one at a time per server, sent in 512 KiB parts. The size is checked before reading when Android knows it, else while reading.

## App lock

- **Require unlock** (Servers screen, on by default) asks for a strong biometric (fingerprint, face) or the phone's PIN, pattern or password, through Android's `BiometricPrompt`.
- When: on every cold start, and when the app comes back after more than 5 minutes away. The 5 minutes count from leaving the app while it was unlocked. The time is kept in memory only, so a new process always asks.
- Until you unlock, the app shows only a locked screen with an **Unlock** button. On a cold start no screen is built before the unlock (except when Android restores the app after ending its process in the background: then the screens are built behind the lock). After that, the screens stay in memory behind the lock (hidden, not drawn, cut off from touch, Back and accessibility), so drafts and the open thread survive. Dialogs and menus open in windows of their own, which that hiding can't reach, so they are left out entirely while locked and come back after the unlock.
- The lock is UI only. The background connection and notifications carry on while locked; tapping a notification goes through the unlock, then opens the thread.
- It doesn't encrypt anything: the SSH key's Keystore key needs no authentication, so the background connection works while the phone is locked.
- With no screen lock set on the phone there's nothing to check against: the app doesn't lock, and the Servers screen says so.
- While the lock is on, the recent-apps thumbnail is blanked (Android 13+; Android 12 shows it).
- Limits: screenshots of the unlocked app aren't blocked, and turning the switch off doesn't ask for the unlock (it can only be reached unlocked).

## The phone's SSH key

- One ed25519 key pair, generated on the phone the first time it is needed, with BouncyCastle.
- The private key is stored in the app's private files as OpenSSH key text, encrypted with AES-256-GCM.
  The same Keystore key encrypts the server list and host-key pins (see [Data on the phone](#data-on-the-phone)). Nothing about your servers is built into the app; you enter them on the Servers screen.
  - The AES key lives in the Android Keystore (alias `tdroid-key-wrap`) and never leaves it.
  - The AES key doesn't require user authentication (no fingerprint or PIN prompt) to use.
- The public key is shown on the Servers screen for copying into `~/.ssh/authorized_keys`.
- Clearing the app's data or uninstalling deletes the key. The next start makes a new one.
- Android backup and device-to-device transfer are off (`allowBackup="false"` plus data-extraction rules that exclude everything). The Keystore key can't leave the device anyway, so a copied key file would be useless; a new phone starts fresh with a new key.

## Host keys

- Trust on first use. The first host key seen for a `host:port` is accepted and pinned. Its SHA-256 fingerprint is shown under **Edit** on that server's card, in the same format as `ssh-keygen -lf`.
- **Check the fingerprint after the first connection**, for example by comparing it with `ssh-keygen -lf` on the server's host key files in `/etc/ssh/`.
- A different key later is refused. The connection fails with "Host key for host:port changed: pinned …, got …" and stops retrying. Opening the app again tries once more, and is refused the same way.
- **Forget host key** removes the pin and reconnects, and that connection pins whatever key it sees.
- If `hostkeys.enc` can't be decrypted, the app starts with no pins (the file is kept as `hostkeys.enc.bad`) and says so on the Servers screen. Every server is then pinned again on first use, so check the fingerprints.
- Pins are keyed by the host as typed. The same server under another name or address is pinned separately.
- Deleting a server keeps its pin: added again under the same host and port, it must show the same key. **Forget host key** first if you want the pin gone.

## Transport

- Plain SSH (sshj). The app connects to the host and port you configure; route it over a VPN such as Tailscale if the server isn't on the public internet.
- The helper opens no port and runs only inside the SSH session, as the SSH user.

## What the helper does to tmux

- It never attaches a tmux client and never resizes a window. It changes the layout in two ways:
  - **Zoom while viewed.** Opening a pane that shares its window zooms it to fill the window (`resize-pane -Z`), which anyone attached to that window sees. The helper puts the window back when you leave the pane or the app, or the connection ends. If the helper was killed, the next one to start does it.
  - **Split**, when you ask for one, which divides that pane.
- It types into a pane only when the app asks: `send`, `pick`, `keys`, `type`, `wheel`, and the command given for a new window or split.
- It creates tmux sessions, windows and panes, renames windows and kills panes only when the app asks.

## What the helper writes on the server

All of it in `~/.cache/tdroid` (next to `TDROID_STATE_DIR`), except folders you create:

- `uploads/`: the files you attach, readable only by the user. Each upload first deletes the ones older than a week, so **the last ones stay until you upload again**; delete them yourself if they are sensitive.
- `activity.json`: each pane's last activity time and a hash of its screen, no text.
- `names.json` (mode 600): the names of Claude sessions, which can say what a session is about, by transcript path.
- `rewind.json`: for the last 50 sessions rewound, the session file's path and message ids, no text.
- A new, empty folder where you ask for one in the app's folder picker.

It deletes only its own old uploads and temporary files. The full list, with everything it reads, is in [helper.md → What it touches](helper.md#what-it-touches).

## Data on the phone

| data | where | encrypted |
|---|---|---|
| Private key | app files, `id_ed25519.enc` | yes (Keystore AES key) |
| Public key | app files, `id_ed25519.pub` | no |
| Server list (name, host, port, user, on/off) | app files, `servers.enc` | yes (Keystore AES key) |
| Pinned host-key fingerprints | app files, `hostkeys.enc` | yes (Keystore AES key) |
| Snippets, your own key buttons (with their text) and the key row | app preferences | no |
| Pinned panes, when you last saw each pane, the tmux session chosen per server: these hold server names, pane ids and session names | app preferences | no |
| Background notifications and Require unlock switches, text zoom | app preferences | no |
| Server files you download | the phone's shared **Downloads** folder; they stay there when the app is uninstalled | no |
| Cookies and cache of web pages you viewed | app files (Android WebView) | no |
| Pane lists, screens, messages, viewed files | memory only | not stored |
| Unsent drafts | memory; Android also holds the open thread's while the app is in the background | not stored |
| Text sent while disconnected | memory only, until the next connection (sent only if under a minute old) | not stored |

## Notifications

- Both kinds name the pane (its session or window name). "Needs you" can include the menu's question and the last detail line, which is often the command the agent wants to run. "Finished" has the server's name and the pane's folder.
- Whether they show on the lock screen follows Android's notification settings.

## Starting at boot

- With background notifications on, `BootReceiver` starts the background connection after a reboot, once the phone is first unlocked, and after an app update.
- The receiver has to be exported for the system to deliver `BOOT_COMPLETED`. Other apps can't send that broadcast (or the app-update one), and all it does is read the on/off preference and start the service.
