# Troubleshooting

The server's status shows in the inbox header (`○ name (status)`), on its card in Servers, and in a thread's status strip.
`retrying: …` means the app keeps reconnecting (1 s backoff, doubling to 30 s). A status without `retrying` means it gave up.

## Connection

**`retrying: … not found` (or another shell error)**
- The helper isn't at `~/.local/bin/tdroid-agent`, or isn't executable. The app shows the last line the server printed to stderr.
- Install it: [helper.md → Install](helper.md#install). The name must be exactly `tdroid-agent`, without `.py`.

**`retrying: agent exited`**
- The helper started and stopped without an error message.
- Run it by hand on the server, the way the app does, and read stderr:

  ```sh
  echo | TDROID_IDLE_TIMEOUT=5 "$HOME/.local/bin/tdroid-agent" serve | head -1
  ```

  The first line should be the `hello` event. Note that `serve` exits when stdin closes.

**Authentication fails**
- The phone's key isn't in that user's `~/.ssh/authorized_keys`. Copy it from Servers → "This phone's public key".
- Check the **User** field, and that the server allows public-key login.

**Timeouts or `retrying: …` with a network error**
- Check **Host** and **Port**. An invalid port is saved as 22.
- The phone must reach the host: same network, or a VPN such as Tailscale that is up on both ends.

**`Host key for host:port changed: pinned …, got …`**
- The server's host key differs from the one pinned at first connect. The app has stopped retrying.
- If the change is expected (reinstalled server, new address for the same name), check the new fingerprint on the server, then tap **Forget host key** (on the server's card, under **Edit**). That reconnects and pins the new key.
- If it isn't expected, don't connect.

**Amber pill `name  helper 0.1.0`, or "helper … is out of date"**
- The server runs a helper older than this app expects. It still connects, but newer features (for example live-mode typing) may silently do nothing.
- Install the current helper on that server ([helper.md → Install](helper.md#install)) and tap the pill to reconnect. A running helper keeps its old code until the app reconnects.

**The server shows `off`**
- Its switch on the Servers screen is off.

## Inbox

**Connected, but no panes**
- No tmux server is running for that SSH user.
- Or `TDROID_TMUX_SOCKET` is set in the helper's environment and points at another tmux server. The e2e setup does this on purpose: run `agent/dev/e2e.sh status` and `down`.

## Claude panes

**A Claude pane opens in the screen view, not the chat view**
- The helper found no transcript for it.
- Without the Clatter registry, it falls back to the newest transcript whose starting directory equals the pane's directory. A session that changed directory, or one started from a different directory, isn't found.
- A session that just started may not be matched until the next pane-list refresh (every 5 s). Go back and reopen the thread.

**The wrong conversation shows in a pane**
- Two Claude sessions in the same directory without the Clatter registry: the fallback picks the newest transcript for both.

**State stays `unknown`**
- The screen didn't match any known layout. Detection was built against Claude Code 2.1 screens. See [architecture.md → State detection](architecture.md#state-detection).

**State lags a few seconds behind**
- State is checked every 5 s. The thread's subtitle switches to `waiting` as soon as a menu appears on screen.

## Thread

**Send is greyed out**
- The box is empty and a numbered menu is on screen. Enter would pick the highlighted option.
- Tap a menu button, or the **⏎** chip if you really want Enter.

**Text arrives but isn't submitted, or the Enter lands inside the text**
- The helper waits 150 ms between the paste and the Enter. A slow program may need longer. Tap **⏎** to submit.

**Send does nothing and a note says why (a tray of attachments above the box)**
- `An attachment failed`: tap the failed one to upload it again, or ✕ to remove it.
- `This pane isn't running Claude now`: Claude exited, and the paths would land in the shell. Remove the attachments with ✕.
- `Not connected to …`: files aren't queued for a reconnect. Send again once the server is back.

**`the helper on … takes files up to 4 MB`**
- That server's helper is older than 0.3.0 and takes an upload in one piece. Update the helper ([helper.md](helper.md)); 0.3.0 takes larger files in parts.

**`file too large (over 256 MB)` / `image too large (over 60 MB)`**
- The limits for an attachment. Copy larger files to the server another way.

**The thread stops updating**
- Go back and reopen it, or tap the server's status in the inbox to reconnect.

**`· N queued` in the status strip**
- The server is disconnected. Text you sent or pasted is held and goes out, in order, if it reconnects within a minute.

**`N queued inputs dropped: too old`**
- The server came back more than a minute after you sent that text, so the app didn't send it: the pane may show something else by now. Send it again if it still applies.

**`N key inputs not sent: not connected`**
- Keys (chips, Enter, menu buttons), live typing and scroll gestures go only to a connected server; they are never queued. Wait for the server to reconnect and press them again.

**`name sent a "…" event the app can't read`**
- The helper sent something this app version doesn't understand (usually a helper much newer or older than the app). That event is skipped; the rest keep working. Update the helper or the app so they match.

**"Load older" shows even for a short conversation**
- The helper is older than 0.2.0. Newer helpers say whether older messages exist; an old one doesn't, so the first page always offers it. The next tap fetches what exists and the button disappears when there's nothing older. Update the helper ([helper.md → Install](helper.md#install)).

**Conversation search is slow or reports an error**
- Each server reads every live Claude transcript. The app waits 60 s per server.

## App lock

**The app asks to unlock every time**
- It asks on a cold start (Android may have closed the app in the background) and after more than 5 minutes away. Turn it off with Servers → **Require unlock**.

**A red note on the Servers screen: the saved server list or host-key pins couldn't be decrypted**
- The app's encrypted file was damaged, or the Keystore key that encrypts it is gone. The app started without it instead of crashing, and kept the file as `<name>.enc.bad`.
- Add the servers again. If it was the host-key pins, every server is pinned again at its next connection: check each fingerprint against `ssh-keygen -lf` on the server.

**The app never asks to unlock**
- The phone has no screen lock (PIN, pattern or password), so there's nothing to check against. The Servers screen says so under **Require unlock**.

**The prompt was cancelled and the screen stays locked**
- Tap **Unlock**. After repeated failures Android may lock biometrics for a while; the locked screen shows its message, and the screen lock still works.

## Notifications

**No notifications arrive**
- Servers → **Background notifications** must be on, and the notification permission granted.
- The "Watching tmux panes" notification should be visible while it runs. If it isn't, open the app once: the service is started from the app's screen, and after a reboot (once the phone has been unlocked).
- After installing an update, the service only comes back when the app is opened.
- Allow unrestricted battery use (the button on the Servers screen). Otherwise Android may drop the connection while the phone sleeps.
- Notifications only post while the app is off screen.
- Deep Doze hasn't been tested.

**A notification disappeared**
- It is removed when the pane starts working again, when its menu is answered, when you open the thread, or when you open the app.

## Building

**"does not provide JAVA_COMPILER"**
- Gradle found a JRE, not a full JDK 21. Install a JDK 21 (with `javac`); `app/gradle/gradle-daemon-jvm.properties` (`toolchainVersion=21`) makes Gradle pick it.

**Gradle can't find a JDK 21 for the daemon**
- Install one, or point `org.gradle.java.home` at it in your user-level `~/.gradle/gradle.properties` (not the project's).

**"SDK location not found"**
- Create `app/local.properties` with `sdk.dir=/path/to/Android/Sdk`, or set `ANDROID_HOME`.

**Missing platform 37**
- Install the `android-37` platform. compileSdk is 37. See [building.md](building.md).

## On a new phone

- Backups and device transfer are off for this app, so a new phone starts with no servers and a new key. Add the servers again and authorize the new key on each.
