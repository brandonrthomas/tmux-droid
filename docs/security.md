# Security model

## What the phone can do

- The phone logs in with an ordinary SSH key. There is no forced command, so the key can do anything the server user can.
- Every tmux pane of that user is listed and fully interactive. Nothing is filtered or hidden.
- Anyone who can use the unlocked phone and open the app can read and type into those panes, unless the app lock is on (see below).
- Pane output can't open arbitrary things on the phone: only `http(s)` links are tappable (terminal hyperlinks to `file:`, `intent:` or other schemes show as plain text), and a link that fails to open is reported, never fatal.
- Uploads are bounded on the phone: files up to 20 MB, images up to 60 MB (re-encoded), checked before reading, one at a time per server, sent in 512 KiB parts.

## App lock

- **Require unlock** (Servers screen, on by default) asks for a strong biometric (fingerprint, face) or the phone's PIN, pattern or password, through Android's `BiometricPrompt`.
- When: on every cold start, and when the app comes back after more than 5 minutes away. The 5 minutes count from leaving the app while it was unlocked. The time is kept in memory only, so a new process always asks.
- Until you unlock, the app shows only a locked screen with an **Unlock** button. On a cold start no screen is built before the unlock. After that, the screens stay in memory behind the lock (hidden, not drawn, cut off from touch, Back and accessibility), so drafts and the open thread survive. Dialogs and menus open in windows of their own, which that hiding can't reach, so they are left out entirely while locked and come back after the unlock.
- The lock is UI only. The background connection and notifications carry on while locked; tapping a notification goes through the unlock, then opens the thread.
- It doesn't encrypt anything: the SSH key's Keystore key needs no authentication, so the background connection works while the phone is locked.
- With no screen lock set on the phone there's nothing to check against: the app doesn't lock, and the Servers screen says so.
- While the lock is on, the recent-apps thumbnail is blanked (Android 13+). Limits: Turning the switch off doesn't ask for the unlock (it can only be reached unlocked).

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

- Trust on first use. The first host key seen for a `host:port` is accepted and pinned. Its SHA-256 fingerprint is shown in that server's card, in the same format as `ssh-keygen -lf`.
- **Check the fingerprint after the first connection**, for example by comparing it with `ssh-keygen -lf` on the server's host key files in `/etc/ssh/`.
- A different key later is refused. The connection fails with "Host key for host:port changed: pinned …, got …" and stops retrying.
- **Forget host key** removes the pin and reconnects, and that connection pins whatever key it sees.
- If `hostkeys.enc` can't be decrypted, the app starts with no pins (the file is kept as `hostkeys.enc.bad`) and says so on the Servers screen. Every server is then pinned again on first use, so check the fingerprints.
- Pins are keyed by the host as typed. The same server under another name or address is pinned separately.

## Transport

- Plain SSH (sshj). The app connects to the host and port you configure; route it over a VPN such as Tailscale if the server isn't on the public internet.
- The helper opens no port and runs only inside the SSH session, as the SSH user.

## What the helper does to tmux

- It never attaches a tmux client and never runs `resize-*`. The only layout change is a `split-pane` you asked for, which divides that pane.
- It types into a pane only when the app sends `send` or `keys`.
- It creates, renames or kills windows and panes only when the app asks.
- The only file it writes is `~/.cache/tdroid/activity.json` (pane activity times). See [helper.md → What it touches](helper.md#what-it-touches).

## Data on the phone

| data | where | encrypted |
|---|---|---|
| Private key | app files, `id_ed25519.enc` | yes (Keystore AES key) |
| Public key | app files, `id_ed25519.pub` | no |
| Server list (name, host, port, user, on/off) | app files, `servers.enc` | yes (Keystore AES key) |
| Pinned host-key fingerprints | app files, `hostkeys.enc` | yes (Keystore AES key) |
| Snippets | app preferences | no |
| Background notifications and Require unlock switches | app preferences | no |
| Pane lists, screens, messages | memory only | not stored |
| Text sent while disconnected | memory only, until the next connection (sent only if under a minute old) | not stored |

## Notifications

- "Needs you" notifications can include the menu's question and the last detail line, which is often the command Claude wants to run.
- Whether they show on the lock screen follows Android's notification settings.

## Starting at boot

- With background notifications on, `BootReceiver` starts the background connection after a reboot, once the phone is first unlocked.
- The receiver has to be exported for the system to deliver `BOOT_COMPLETED`. Other apps can't send that broadcast, and all it does is read the on/off preference and start the service.
