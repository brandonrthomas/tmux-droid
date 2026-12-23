package dev.tmuxdroid

import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.ParagraphStyle
import androidx.compose.ui.text.style.TextIndent
import androidx.compose.ui.unit.em
import kotlinx.serialization.KSerializer
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement

// Pure helpers with no Android or Compose dependencies, kept here so the JVM unit tests can reach them.

// ---- scrollback (Hub) ----

internal const val SCROLLBACK_MAX = 2000
/** Scrollback is laid out in chunks of this many lines (ScreenView); trimming drops whole chunks. */
internal const val SCROLLBACK_CHUNK = 200

internal fun lines(text: String?): List<String> = text?.removeSuffix("\n")?.split("\n")?.takeIf { text.isNotEmpty() } ?: emptyList()

/**
 * The open pane's scrollback. [start] is the absolute index of `lines[0]` since the last reset, so
 * chunk k always covers lines k*CHUNK until (k+1)*CHUNK: trimming the front only ever removes whole
 * chunks, and an append only changes the last one. [epoch] changes on every reset and pane switch,
 * so a cached chunk is never reused for different text.
 */
internal data class Scrollback(val epoch: Int = 0, val start: Long = 0, val lines: List<String> = emptyList()) {
    /** Lines seen since the reset, trimmed ones included: grows with every append. */
    val end: Long get() = start + lines.size
}

/** A `screen` event with `historyReset`: its `history` replaces the scrollback. */
internal fun scrollbackReset(history: String?, epoch: Int): Scrollback =
    Scrollback(epoch, 0, lines(history).takeLast(SCROLLBACK_MAX))

/**
 * A `screen` event with `historyAppend`: those lines go after the current scrollback. Past
 * SCROLLBACK_MAX the oldest lines go, up to the next chunk boundary, so between
 * SCROLLBACK_MAX - SCROLLBACK_CHUNK and SCROLLBACK_MAX lines remain.
 */
internal fun scrollbackAppend(cur: Scrollback, append: String?): Scrollback {
    val add = lines(append)
    if (add.isEmpty()) return cur
    val all = cur.lines + add
    val over = all.size - SCROLLBACK_MAX
    if (over <= 0) return cur.copy(lines = all)
    val newStart = (cur.start + over + SCROLLBACK_CHUNK - 1) / SCROLLBACK_CHUNK * SCROLLBACK_CHUNK
    val drop = (newStart - cur.start).coerceAtMost(all.size.toLong()).toInt()
    return Scrollback(cur.epoch, cur.start + drop, all.subList(drop, all.size).toList())
}

/** The scrollback's chunks as (absolute chunk index, its lines); only the first and last can be partial. */
internal fun scrollbackChunks(sb: Scrollback): List<Pair<Long, List<String>>> {
    val out = ArrayList<Pair<Long, List<String>>>()
    var i = 0
    while (i < sb.lines.size) {
        val abs = sb.start + i
        val k = abs / SCROLLBACK_CHUNK
        val n = minOf(((k + 1) * SCROLLBACK_CHUNK - abs).toInt(), sb.lines.size - i)
        out.add(k to sb.lines.subList(i, i + n))
        i += n
    }
    return out
}

// ---- messages (Hub) ----

/**
 * Adds incoming messages: one with a known `uuid` replaces it in place, a new one goes at the end.
 * A blank uuid never matches: each such message is kept on its own.
 */
internal fun upsert(cur: List<Msg>, incoming: List<Msg>): List<Msg> {
    val out = cur.toMutableList()
    val index = HashMap<String, Int>()
    out.forEachIndexed { i, m -> if (m.uuid.isNotEmpty()) index[m.uuid] = i }
    for (m in incoming) {
        val i = if (m.uuid.isEmpty()) null else index[m.uuid]
        if (i != null) out[i] = m else {
            if (m.uuid.isNotEmpty()) index[m.uuid] = out.size
            out.add(m)
        }
    }
    return out
}

/** A `history` reply: older messages go in front, minus any already shown or repeated in the batch. */
internal fun prependOlder(cur: List<Msg>, older: List<Msg>): List<Msg> {
    val seen = cur.mapNotNullTo(HashSet()) { it.uuid.ifEmpty { null } }
    return older.filter { it.uuid.isEmpty() || seen.add(it.uuid) } + cur
}

/**
 * LazyColumn keys for the chat, one per message (oldest first), always unique: the uuid, or the
 * message's position for a blank or repeated uuid.
 */
internal fun msgKeys(msgs: List<Msg>): List<String> {
    val seen = HashSet<String>()
    return msgs.mapIndexed { i, m -> if (m.uuid.isNotEmpty() && seen.add(m.uuid)) "m:${m.uuid}" else "i:$i" }
}

// ---- search (Hub) ----

/** Adds one server's search hits: best first, one hit per pane (the higher count wins). */
internal fun mergeHits(cur: List<SearchHit>, new: List<SearchHit>): List<SearchHit> =
    (cur + new).sortedByDescending { it.result.count }.distinctBy { it.server to it.result.pane }

// ---- decoding (Hub) ----

/** Decodes the array elements that fit [ser], skipping malformed ones; null or a non-array gives an empty list. */
internal fun <T> decodeList(ser: KSerializer<T>, el: JsonElement?): List<T> {
    val arr = el as? JsonArray ?: return emptyList()
    return arr.mapNotNull { runCatching { json.decodeFromJsonElement(ser, it) }.getOrNull() }
}

// ---- offline input (AgentConnection) ----

/** Queued input older than this is dropped instead of sent at the next hello. */
internal const val OFFLINE_MAX_AGE_MS = 60_000L
/** At most this many queued inputs; past that the oldest are dropped. */
internal const val OFFLINE_MAX = 100

/** An input given while offline: [line] is its JSON request, [at] its elapsedRealtime. */
internal data class QueuedInput(val op: String, val at: Long, val line: String)

/**
 * Only pasted text (`send`) may wait for a reconnect. Keys, live typing and wheel notches only make
 * sense on the screen the user was looking at, so they are never replayed.
 */
internal fun queueable(op: String): Boolean = op == "send"

/** At the next hello: what still goes out (in order), and how many were dropped. */
internal fun replayable(items: List<QueuedInput>, now: Long, maxAgeMs: Long = OFFLINE_MAX_AGE_MS): Pair<List<QueuedInput>, Int> {
    val keep = items.filter { queueable(it.op) && now - it.at in 0..maxAgeMs }
    return keep to (items.size - keep.size)
}

/** The banner for inputs that never went out, or null when there were none. */
internal fun droppedNote(tooOld: Int, notQueued: Int): String? {
    val parts = listOfNotNull(
        tooOld.takeIf { it > 0 }?.let { "$it queued input${if (it == 1) "" else "s"} dropped: too old" },
        notQueued.takeIf { it > 0 }?.let { "$it key input${if (it == 1) "" else "s"} not sent: not connected" },
    )
    return parts.joinToString("; ").ifEmpty { null }
}

// ---- images (Hub) ----

/** BitmapFactory's inSampleSize for a [w]×[h] image: the largest power of 2 that keeps the long side ≥ [limit]. */
internal fun sampleSize(w: Int, h: Int, limit: Int): Int {
    val long = maxOf(w, h)
    var s = 1
    while (long / (s * 2) >= limit) s *= 2
    return s
}

/** [w]×[h] scaled down so its long side is at most [limit]; unchanged when it already fits. */
internal fun fitWithin(w: Int, h: Int, limit: Int): Pair<Int, Int> {
    val long = maxOf(w, h)
    if (long <= limit) return w to h
    return maxOf(1, (w.toLong() * limit / long).toInt()) to maxOf(1, (h.toLong() * limit / long).toInt())
}

/**
 * What an image's EXIF orientation (1–8) asks for to stand upright: a clockwise rotation in degrees,
 * then a horizontal mirror. Unknown values count as upright.
 */
internal fun exifTransform(orientation: Int): Pair<Int, Boolean> = when (orientation) {
    2 -> 0 to true     // FLIP_HORIZONTAL
    3 -> 180 to false  // ROTATE_180
    4 -> 180 to true   // FLIP_VERTICAL
    5 -> 90 to true    // TRANSPOSE
    6 -> 90 to false   // ROTATE_90
    7 -> 270 to true   // TRANSVERSE
    8 -> 270 to false  // ROTATE_270
    else -> 0 to false
}

// ---- uploads (Hub) ----

/** Other files: at most this much. */
internal const val UPLOAD_FILE_MAX = 256L * 1024 * 1024
/** Images: a source over this is refused (smaller ones are re-encoded when they don't go as they are). */
internal const val UPLOAD_IMAGE_MAX = 60L * 1024 * 1024
/** An image up to this, in [AS_IS_TYPES] and upright, goes as it is. */
internal const val UPLOAD_AS_IS_MAX = 3_500_000L
internal val AS_IS_TYPES = setOf("image/png", "image/jpeg", "image/webp", "image/gif")
/** Raw bytes per `upload` request to a helper that takes chunks. */
internal const val UPLOAD_CHUNK = 512 * 1024
/** A helper without chunked uploads gets the whole file in one line: at most this much. */
internal const val UPLOAD_SINGLE_MAX = 4L * 1024 * 1024
/** The first helper version whose `upload` takes `token` and `part`. */
internal const val CHUNKED_UPLOAD_VERSION = "0.3.0"

internal fun chunkedUploads(helperVersion: String): Boolean = compareVersions(helperVersion, CHUNKED_UPLOAD_VERSION) >= 0

/** Why a picked file of [size] bytes (null: the provider doesn't say) is refused before reading it, or null. */
internal fun uploadRefusal(image: Boolean, size: Long?): String? = when {
    size == null -> null
    image && size > UPLOAD_IMAGE_MAX -> "image too large (over 60 MB)"
    !image && size > UPLOAD_FILE_MAX -> "file too large (over 256 MB)"
    else -> null
}

/** A random token for one chunked upload: 16 of [A-Za-z0-9] (the helper takes 8–32). */
internal fun uploadToken(rnd: java.util.Random = java.security.SecureRandom()): String {
    val abc = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    return String(CharArray(16) { abc[rnd.nextInt(abc.length)] })
}

/**
 * A stream that fails (IOException with [message]) once more than [cap] bytes have been read from it,
 * for providers that don't report a size or report a wrong one. [exceeded] tells afterwards, for a
 * reader (BitmapFactory) that swallows the exception.
 */
internal class CappedInputStream(inner: java.io.InputStream, private val cap: Long, private val message: String) :
    java.io.FilterInputStream(inner) {
    var count = 0L
        private set
    var exceeded = false
        private set

    private fun took(n: Long) {
        count += n
        if (count > cap) { exceeded = true; throw java.io.IOException(message) }
    }

    override fun read(): Int = super.read().also { if (it >= 0) took(1) }
    override fun read(b: ByteArray, off: Int, len: Int): Int = super.read(b, off, len).also { if (it > 0) took(it.toLong()) }
    override fun skip(n: Long): Long = super.skip(n).also { if (it > 0) took(it) }
    override fun markSupported() = false
}

/** Up to [max] bytes from [input]; fewer only at its end. */
internal fun readUpTo(input: java.io.InputStream, max: Int): ByteArray {
    val buf = ByteArray(max)
    var n = 0
    while (n < max) {
        val r = input.read(buf, n, max - n)
        if (r < 0) break
        n += r
    }
    return if (n == max) buf else buf.copyOf(n)
}

/**
 * Hands [input] to [send] in pieces of [chunk] bytes, each with its `part`: "first", "middle"…, "last".
 * Something that fits in one piece (an empty file too) goes once with part null, as a single-shot
 * upload. Reads one piece ahead (to know which is last), so at most two are in memory.
 */
internal inline fun uploadChunks(input: java.io.InputStream, chunk: Int, send: (ByteArray, String?) -> Unit) {
    require(chunk > 0)
    var cur = readUpTo(input, chunk)
    var next = if (cur.size == chunk) readUpTo(input, chunk) else ByteArray(0)
    if (next.isEmpty()) { send(cur, null); return }
    send(cur, "first")
    while (true) {
        cur = next
        next = if (cur.size == chunk) readUpTo(input, chunk) else ByteArray(0)
        if (next.isEmpty()) { send(cur, "last"); return }
        send(cur, "middle")
    }
}

// ---- thread screen keys (Screens) ----

/** Applies the sticky Ctrl/Alt modifiers to a tmux key name. The ^C chip is already `C-c`. */
internal fun modifiedKey(key: String, ctrl: Boolean, alt: Boolean, shift: Boolean = false): String {
    val hadCtrl = key.startsWith("C-")
    var base = key.removePrefix("C-")
    // tmux 3.4 can't send shifted ASCII keys ("S-Tab", "S-Enter" go in as text): Shift+Tab is BTab,
    // and Shift+Enter is C-j, a line feed, which Claude, Codex and agy all take as a newline.
    if (shift && !ctrl && !alt && !hadCtrl && base == "Enter") return "C-j"
    val shiftPrefix = if (shift && base == "Tab") { base = "BTab"; "" } else if (shift && base != "BTab") "S-" else ""
    return (if (ctrl || hadCtrl) "C-" else "") + (if (alt) "M-" else "") + shiftPrefix + base
}

/**
 * One live-mode edit of the field: [old] is its text before, [new] after. Returns how many characters
 * were deleted (sent as Backspace) and the text typed in their place. The common start and end are
 * left out, so an edit away from the end (the cursor moved) is still one key.
 */
internal fun liveEdit(old: String, new: String): Pair<Int, String> {
    val pre = old.commonPrefixWith(new).length
    var suf = 0
    while (suf < old.length - pre && suf < new.length - pre && old[old.length - 1 - suf] == new[new.length - 1 - suf]) suf++
    return (old.length - pre - suf) to new.substring(pre, new.length - suf)
}

/** A typed character as a tmux key name (a space has to be `Space`). */
internal fun charKey(ch: Char): String = if (ch == ' ') "Space" else ch.toString()

private val EXIT_HINT_RE = Regex("""(?i)(?:ctrl ?[+-] ?c|\^c) again to (?:exit|quit)""")
// Claude's own marker while its full-screen view is scrolled up: "Jump to bottom (ctrl+end) ↓", "1 new message (ctrl+end) ↓"
private val SCROLLED_UP_RE = Regex("""\(ctrl\+end\) ↓""")

/** Whether an agent's [screen] says one more ^C exits it, in its bottom rows (Claude: "ctrl+c again to exit"). */
internal fun exitHint(screen: String): Boolean =
    screen.lines().map(Ansi::strip).filter { it.isNotBlank() }.takeLast(5).any { EXIT_HINT_RE.containsMatchIn(it) }

/** Whether Claude's [screen] is scrolled up from its bottom (Ctrl+End goes back). */
internal fun claudeScrolledUp(screen: String): Boolean = SCROLLED_UP_RE.containsMatchIn(Ansi.strip(screen))

/** What Send sends with Ctrl/Alt latched: each character as a modified key, or a modified Enter for an empty box. */
internal fun modifiedSendKeys(draft: String, ctrl: Boolean, alt: Boolean, shift: Boolean = false): List<String> =
    if (draft.isEmpty()) listOf(modifiedKey("Enter", ctrl, alt, shift))
    else draft.map { ch -> modifiedKey(charKey(ch), ctrl, alt) }

/** The keys that pick a menu option: its `keys` (pi, Codex, agy), else its digit. */
internal fun promptKeys(o: PromptOption): List<String> = o.keys.ifEmpty { listOf(o.key) }

/** An option's name on the one-row card: its key; without one its place in the list, or, among numbered options, where
 *  its place would read as another one's number, the start of its label. */
internal fun shortLabel(options: List<PromptOption>, i: Int): String = options[i].key.ifEmpty {
    if (options.any { o -> o.key.toIntOrNull() != null }) options[i].label.take(8).trim() else "${i + 1}"
}

/** Options that move something in a menu and answer nothing (agy's effort, the highlight in Codex's rewind): taps may repeat. */
internal fun isStep(o: PromptOption): Boolean = o.keys.singleOrNull() in setOf("Left", "Right", "h", "l")

/** Same menu, whatever is highlighted in it, except in a picker, whose taps are there to move the highlight. */
private fun sameMenu(a: Prompt, b: Prompt): Boolean = if (a.apply.isNotEmpty()) a == b
    else a.id == b.id && a.question == b.question && a.detail == b.detail && a.options.map { it.label } == b.options.map { it.label }

/**
 * Whether a tap on the card of [shown] counts, [since] ms after the last one that did, on [picked] (null: that one
 * failed, or its menu closed). Not while the answered menu still shows (3 s at most, so the card never stays dead),
 * nor within 0.4 s at all: a double tap's second one would answer the next menu before it was read.
 */
internal fun tapCounts(picked: Prompt?, shown: Prompt, since: Long): Boolean =
    since >= 3000 || since >= 400 && (picked == null || !sameMenu(picked, shown))

/** `send`'s `prompt`: the id of the menu shown, "" for none, null (left out) for a menu an older helper gave no id. */
internal fun shownPromptId(prompt: Prompt?): String? = if (prompt == null) "" else prompt.id.ifEmpty { null }

/** What the composer's Send button does. */
internal sealed interface SendAction {
    /** tmux key names, sent as they are. */
    data class Keys(val keys: List<String>) : SendAction
    /** The text pasted, then Enter. */
    data class Text(val text: String) : SendAction
    /** The text pasted with no Enter, then [keys] (Shift + Send: Shift+Enter, a new line in Claude). */
    data class PasteThen(val text: String, val keys: List<String>) : SendAction
    /** The queued images pasted, then the text, or a bare Enter for an empty box (Hub.sendWithImages). */
    data class WithImages(val text: String) : SendAction
}

/**
 * The Send decision. Live mode: Enter, with the latched modifiers. Ctrl/Alt latched: each character
 * as a modified key with no Enter after (an empty box: the modified Enter). Images queued: they go
 * with the text. An empty box: a bare Enter (e.g. after ↑ recalled a shell history line). Else the text.
 */
internal fun sendAction(draft: String, live: Boolean, ctrl: Boolean, alt: Boolean, hasAttachments: Boolean,
                        shift: Boolean = false): SendAction = when {
    live -> SendAction.Keys(listOf(modifiedKey("Enter", ctrl, alt, shift)))
    ctrl || alt -> SendAction.Keys(modifiedSendKeys(draft, ctrl, alt, shift))
    shift && draft.isEmpty() -> SendAction.Keys(listOf(modifiedKey("Enter", false, false, shift = true)))
    shift -> SendAction.PasteThen(draft, listOf(modifiedKey("Enter", false, false, shift = true)))
    hasAttachments -> SendAction.WithImages(draft)
    draft.isEmpty() -> SendAction.Keys(listOf("Enter"))
    else -> SendAction.Text(draft)
}

/** Send is off only for an empty, unmodified box while a menu is up: Enter there would pick the highlighted option. */
internal fun sendEnabled(draft: String, live: Boolean, ctrl: Boolean, alt: Boolean, promptShown: Boolean,
                         shift: Boolean = false): Boolean =
    live || draft.isNotEmpty() || !promptShown || ctrl || alt || shift

// ---- the agent's input line (screen `input`) ----

/** Whether a menu holds the agent (Send-Enter and the Agent menu off): a card, or "waiting" with no input line
 *  visible. A visible input line means no menu: an idle Claude can read "waiting" from its idle hook. */
internal fun menuUp(promptShown: Boolean, state: String?, input: String?): Boolean =
    promptShown || (state == "waiting" && input == null)

/** What to show above the composer when the helper recognises nothing on an agent's screen. */
internal const val LAYOUT_NOTE = "Screen layout not recognised: check Screen before sending"

/** How long state `unknown` lasts before the app says so. The state is polled every 5 s: an agent just started ([known]
 *  false: no other state seen yet) gets a second poll first. */
internal fun unknownDelay(known: Boolean): Long = if (known) 3_000 else 8_000

/**
 * Whether the composer may take the agent's input line: a menu was up (or the thread just opened) since the
 * input line last showed. Claude's and Codex's rewind close their menu on your old message in the input line.
 */
internal fun inputArmed(armed: Boolean, promptUp: Boolean, input: String?): Boolean = promptUp || (armed && input == null)

/** The input line's text for an empty composer to take (to edit, then Send replaces it), else null. */
internal fun inputToAdopt(draft: String, live: Boolean, input: String?, armed: Boolean): String? =
    input?.takeIf { armed && it.isNotEmpty() && draft.isEmpty() && !live }

/**
 * Said over the composer when the agent's input line holds text the composer didn't take from it: with a
 * draft, that Send pastes after it; without one, that it is there at all ([hidden]: the chat view, where
 * the agent's own input line isn't on screen).
 */
internal fun inputNote(agent: String, input: String?, adopted: String?, draft: String, hidden: Boolean, whole: Boolean = true): String? {
    if (input.isNullOrEmpty() || adopted != null || (draft.isEmpty() && !hidden)) return null
    val held = "“${input.lineSequence().first().take(60)}”"
    return if (draft.isEmpty()) "In $agent's input line, not sent: $held (${if (whole) "tap to edit it here" else "too long to edit here: see Screen"})"
    else "$agent's input line already holds $held: Send adds to it"
}

// ---- the Agent button (thread header) ----

/**
 * An item of the thread header's Agent menu. [send] is a [SendAction.Text] (typed into the agent's input
 * line, then Enter) or [SendAction.Keys]. [screen]: show the screen view, where the agent's own UI is (no
 * card for it). [idleOnly]: off while the agent works (its first key would stop the turn). [busyNote]: a
 * toast when picked while the agent works (it queues the command).
 */
internal data class AgentAction(val label: String, val send: SendAction, val screen: Boolean = false, val idleOnly: Boolean = false,
                                val busyNote: String? = null)

/**
 * The Agent menu for a harness: its own command or keys for each item, so it opens its own menu, which
 * the helper turns into a card (checked 2026-12-20 on Claude Code 2.1.353, codex-cli 0.179, agy 1.6.1).
 * Codex has no /rewind: Esc Esc on an empty composer starts it, and it ends with the message back in
 * Codex's composer, on screen (an empty message box takes it too). agy's /rewind also puts the workspace
 * files back as they were (agy 1.6.1, with no confirmation): Esc Esc opens its chat-only picker instead.
 * Both are off while the agent works (its first Esc would stop the turn). pi isn't covered: none.
 */
internal fun agentActions(harness: String): List<AgentAction> = when (harness) {
    "claude" -> listOf(
        AgentAction("Model & effort", SendAction.Text("/model")),
        AgentAction("Rewind", SendAction.Text("/rewind"), busyNote = "Claude will show the rewind list when this turn ends"),
        AgentAction("Resume", SendAction.Text("/resume")),
    )
    "agy" -> listOf(
        AgentAction("Model & effort", SendAction.Text("/model")),
        AgentAction("Rewind", SendAction.Keys(listOf("Escape", "Escape")), idleOnly = true),
        AgentAction("Resume", SendAction.Text("/resume")),
    )
    "codex" -> listOf(
        AgentAction("Model & effort", SendAction.Text("/model")),
        AgentAction("Rewind", SendAction.Keys(listOf("Escape", "Escape")), screen = true, idleOnly = true),
        AgentAction("Resume", SendAction.Text("/resume")),
    )
    else -> emptyList()
}

// ---- server form (Screens) ----

/** Checks the server form; returns an error message, or null when it is fine. */
internal fun serverFormError(name: String, host: String, user: String, port: String, taken: Set<String>): String? = when {
    name.isBlank() -> "Name is required"
    name.trim() in taken -> "A server named \"${name.trim()}\" exists"
    "/" in name -> "Name can't contain /"
    "|" in name -> "Name can't contain |"  // pins and seen-times are stored as "server|pane" (pinKey)
    host.isBlank() -> "Host is required"
    host.trim().any { it.isWhitespace() } -> "Host can't contain spaces"
    user.isBlank() -> "User is required"
    port.toIntOrNull()?.let { it in 1..65535 } != true -> "Port must be 1–65535"
    else -> null
}

// ---- copy buttons (Screens) ----

/** What a code block's copy button puts on the clipboard: the text without trailing newlines. */
internal fun copyText(code: String): String = code.trimEnd('\n', '\r')

// ---- tool cards (Screens) ----

private val PATH_TOOLS = setOf("Read", "Write", "Edit", "MultiEdit", "NotebookEdit")

/**
 * A tool card's summary is a file path (Read/Write/Edit, which Codex's and agy's file tools map to, or
 * a bare absolute path): cut from the start, so the file name stays.
 */
internal fun isPathSummary(tool: String, summary: String?): Boolean =
    tool in PATH_TOOLS || summary != null && (summary.startsWith("/") || summary.startsWith("~/")) && summary.none { it.isWhitespace() }

// ---- split pane / folder picker (Screens) ----

/** A subdirectory of an absolute path from `list-dirs`. */
internal fun childPath(parent: String, name: String): String =
    if (parent.endsWith("/")) parent + name else "$parent/$name"

/** Why a new folder name can't be used (one path component, as the helper's make-dir requires), or null. */
internal fun folderNameError(name: String): String? = when {
    name.isBlank() -> "Type a name"
    name == "." || name == ".." -> "Not a usable name"
    '/' in name -> "No / in a folder name"
    else -> null
}

/** Where the folder picker starts: the field's value, or `~` when it is empty. */
internal fun pickerStart(field: String): String = field.trim().ifEmpty { "~" }

/** Width of one monospace character as a fraction of the font size (IBM Plex Mono advance ≈ 0.6 em). */
internal const val MONO_EM_PER_CHAR = 0.6f

/**
 * Finger drags on a full-screen program's screen (Claude, pi, less…) become scroll steps sent to the
 * program (wheel notches or page keys): such a program keeps its own scrollback, and the phone has
 * nothing to scroll locally. [pending] is the drag distance not yet turned into a step, [delta] the
 * new part (positive = finger moving down, i.e. toward older output), [step] the distance per step.
 * Returns the steps (positive = toward older) and the new pending distance. A change of direction
 * drops what was pending.
 */
internal fun dragSteps(pending: Float, delta: Float, step: Float): Pair<Int, Float> {
    // A zero, negative or NaN step (a view not measured yet) has no steps to give: a loop
    // subtracting it would never end.
    if (!(step > 0f)) return 0 to 0f
    val p = if (pending != 0f && delta != 0f && (pending > 0) != (delta > 0)) delta else pending + delta
    if (!p.isFinite()) return 0 to 0f
    val n = (p / step).toInt()  // toward zero, like taking whole steps off either side
    return n to (p - n * step)
}

/**
 * Hanging indents for wrapped terminal text: [text] split into runs of consecutive lines with the same
 * leading whitespace (tabs count as 8; blank lines join the run they are in), each run one paragraph
 * whose wrapped rows are indented that much (Android indents every line of a paragraph alike), so an
 * indented line that wraps stays indented. The '\n' between two runs is left out: draw each run as a
 * Text of its own (copying a selection across them puts the newline back). Paragraph styles inside one
 * text can't do this: a '\n' at a paragraph's edge drew an empty row after every indented line.
 * The hanging indent is at most [maxIndent] columns ([hangingCap]): one as wide as the view left the
 * wrapped rows no room, and their text vanished (Claude's right-aligned "77526 tokens" row).
 */
internal fun indentRuns(text: AnnotatedString, maxIndent: Int = Int.MAX_VALUE, emPerChar: Float = MONO_EM_PER_CHAR): List<AnnotatedString> {
    val s = text.text
    val runs = ArrayList<AnnotatedString>()
    var runStart = 0
    var runCols = -1  // the run's indent; -1 while it has only blank lines
    fun close(end: Int) {
        val part = text.subSequence(runStart, end)
        val hang = minOf(runCols, maxIndent)
        runs.add(if (hang <= 0) part else AnnotatedString.Builder(part).apply {
            addStyle(ParagraphStyle(textIndent = TextIndent(restLine = (hang * emPerChar).em)), 0, part.length)
        }.toAnnotatedString())
    }
    var start = 0
    while (true) {
        val nl = s.indexOf('\n', start)
        val end = if (nl < 0) s.length else nl
        var cols = 0
        var i = start
        while (i < end) {
            when (s[i]) { ' ' -> cols++; '\t' -> cols += 8 - cols % 8; else -> break }
            i++
        }
        if (i < end) {  // not blank
            if (runCols < 0) runCols = cols
            else if (cols != runCols) { close(start - 1); runStart = start; runCols = cols }
        }
        if (nl < 0) break
        start = nl + 1
    }
    close(s.length)
    return runs
}

/**
 * [indentRuns]' deepest hanging indent for a view [viewWidth] wide showing monospace characters
 * [charWidth] wide (same unit): half the view's columns, down to a multiple of 8 when that is at least
 * 8, so a pinch zoom re-styles the text only a few times.
 */
internal fun hangingCap(viewWidth: Float, charWidth: Float): Int {
    if (!(charWidth > 0f) || !(viewWidth > 0f)) return 0
    val half = (viewWidth / charWidth / 2).toInt()
    return if (half >= 8) half / 8 * 8 else half
}

/**
 * A markdown table's column widths: each column's widest cell, kept between [min] and [max] (a wider
 * cell wraps). [rows] holds each row's cell widths (pixels); a row may have fewer cells.
 */
internal fun tableColumnWidths(rows: List<List<Int>>, min: Int, max: Int): List<Int> {
    val n = rows.maxOfOrNull { it.size } ?: 0
    return List(n) { c -> rows.maxOf { it.getOrElse(c) { 0 } }.coerceIn(min, max) }
}

/** A table with more columns shows as its markdown source: about 2,300 are wider than Compose can lay out, a crash. */
internal const val TABLE_COLUMNS_MAX = 100

/** Text from this length on is converted and parsed off the main thread; shorter before the first draw (else a reply is blank at first). */
internal const val MARKDOWN_ASYNC = 20_000

// ---- inbox pins ----

/** A pinned pane, as stored: server name and tmux pane id. */
internal fun pinKey(server: String, pane: String) = "$server|$pane"

/** Inbox order: pinned panes first, in the order they were pinned; then the rest, newest activity first. */
internal fun <T> inboxOrder(rows: List<T>, key: (T) -> String, activity: (T) -> Long, pins: List<String>): List<T> {
    val at = pins.withIndex().associate { it.value to it.index }
    val (pinned, rest) = rows.partition { key(it) in at }
    return pinned.sortedBy { at[key(it)] } + rest.sortedByDescending(activity)
}

/**
 * Pins left once [server] has reported its full pane list: a pinned pane that is gone (closed, or its
 * tmux server restarted) loses its pin, so the id can't pin some later pane by accident. An empty list
 * prunes nothing: it is what a helper that failed to list its panes sends, and dropping every pin of the
 * server on such a hiccup can't be undone.
 */
internal fun prunePins(pins: List<String>, server: String, paneIds: Set<String>): List<String> {
    if (paneIds.isEmpty()) return pins
    return pins.filter { !it.startsWith("$server|") || it.removePrefix("$server|") in paneIds }
}

/**
 * A stored pinKey after server [old] is renamed to [new] (moved), or deleted ([new] null: dropped,
 * returns null). Keys of other servers are kept as they are.
 */
internal fun rekeyServer(key: String, old: String, new: String?): String? {
    if (!key.startsWith("$old|")) return key
    return new?.let { pinKey(it, key.removePrefix("$old|")) }
}

// ---- unread ----

/** The pane's activity moved past what the user last saw. A pane never recorded counts as read. */
internal fun isUnread(activity: Long, seen: Long?): Boolean = seen != null && activity > seen

/**
 * The seen-times once [server] has reported its panes ([activity] by pane id): a pane the app sees for
 * the first time starts as read (its current activity), and panes that are gone are dropped. An empty
 * report changes nothing.
 */
internal fun reconcileSeen(seen: Map<String, Long>, server: String, activity: Map<String, Long>,
                           alive: Set<String> = activity.keys): Map<String, Long> {
    if (activity.isEmpty() && alive.isEmpty()) return seen  // a failed listing, not "every pane is gone" (see prunePins)
    // [alive]: every pane id on the server, when the list shows one tmux session (the others' keep theirs).
    val kept = seen.filterKeys { !it.startsWith("$server|") || it.removePrefix("$server|") in alive }
    return kept + activity.filterKeys { pinKey(server, it) !in kept }.mapKeys { pinKey(server, it.key) }
}

// ---- model label ----

/** A short model name for the header: "claude-opus-5-5" → "Opus 5.5"; other ids are kept as they are. */
internal fun modelLabel(id: String): String {
    val m = Regex("^claude-([a-z]+)-(\\d+)(?:-(\\d{1,2}))?(?:-\\d{8})?$").find(id) ?: return id
    val (family, major, minor) = m.destructured
    return family.replaceFirstChar { it.uppercase() } + " " + major + (if (minor.isNotEmpty()) ".$minor" else "")
}

/** "Opus 5.5 · high" from the session event, or null when neither is known. */
internal fun modelLine(model: String?, effort: String?): String? =
    listOfNotNull(model?.let(::modelLabel), effort).joinToString(" · ").ifEmpty { null }

// ---- links ----

private val URL_RE = Regex("""https?://[^\s<>"'`]+""")

/** Ranges of bare http(s) URLs in [text], without trailing punctuation or an unmatched closing bracket. */
internal fun urlRanges(text: String): List<IntRange> = URL_RE.findAll(text).map { m ->
    var end = m.range.last
    var round = m.value.count { it == ')' } - m.value.count { it == '(' }  // closing ones too many
    var square = m.value.count { it == ']' } - m.value.count { it == '[' }
    while (end > m.range.first) {
        val c = text[end]
        if (c == ')' && round > 0) round-- else if (c == ']' && square > 0) square-- else if (c !in ".,;:!?'\"") break
        end--
    }
    m.range.first..end
}.toList()

/** [a] with every bare URL made a tappable link (opened in the browser), except where a link already is. */
internal fun linkify(a: AnnotatedString): AnnotatedString {
    val ranges = urlRanges(a.text).filter { r -> a.getLinkAnnotations(r.first, r.last + 1).isEmpty() }
    if (ranges.isEmpty()) return a
    val b = AnnotatedString.Builder(a)
    for (r in ranges) b.addLink(linkTo(a.text.substring(r.first, r.last + 1)), r.first, r.last + 1)
    return b.toAnnotatedString()
}

/**
 * Only http(s) URLs go to the browser (bare URLs and OSC 8 hyperlinks alike). Anything else (file:,
 * intent:, a custom scheme) could open something unexpected on the phone, or crash the app (a file: URI
 * throws FileUriExposedException). File links ([isFileLink]) are opened by the app itself instead.
 */
internal fun isWebUrl(url: String): Boolean = WEB_URL_RE.matches(url)

/** The helper's `file` replies carry this much; a file is viewed only when one reply holds all of it. */
internal const val FILE_VIEW_MAX = 2L * 1024 * 1024
/** Bigger markdown files open in the text viewer: rendering one is done whole, on the main thread. */
internal const val MARKDOWN_VIEW_MAX = 300_000

/** A file size for people: 980 bytes, 14 KB, 2.1 MB. */
internal fun sizeText(bytes: Long): String = when {
    bytes < 1024 -> "$bytes bytes"
    bytes < 1024 * 1024 -> "${(bytes + 512) / 1024} KB"
    else -> String.format(java.util.Locale.ROOT, "%.1f MB", bytes / 1048576.0)
}

private val SCHEME_RE = Regex("""^[A-Za-z][A-Za-z0-9+.-]*:""")
private val LINE_SUFFIX_RE = Regex("""^[^:]+:\d+(:\d+)?(#.*)?$""")
// An editor's open-file URI (Codex's file_opener setting): vscode://file/<abs path>[:line[:col]]
private val EDITOR_LINK_RE = Regex("""(?i)^(vscode|vscode-insiders|cursor|windsurf)://file/""")

/**
 * A link target naming a file on the server, which the app opens (Hub.openFileLink): a `file:` URI, an
 * editor's `vscode://file/…`, or a path (absolute, `~` or relative; also with `#L12` or a `:12` line).
 * Not web links, other schemes (mailto:, intent:) or a bare `#anchor`.
 */
internal fun isFileLink(target: String): Boolean {
    val t = target.trim().removeSurrounding("<", ">")
    if (t.isEmpty() || t.startsWith("#") || isWebUrl(t)) return false
    if (t.startsWith("file:", ignoreCase = true) || t.startsWith("sandbox:", ignoreCase = true) ||
        EDITOR_LINK_RE.containsMatchIn(t)) return true  // sandbox:/abs/path: ChatGPT's download links, which Codex writes
    return !SCHEME_RE.containsMatchIn(t) || LINE_SUFFIX_RE.matches(t)  // "notes.md:12" looks like a scheme
}

/** A link's target or a path longer than this isn't one. The bound also keeps the regexes below from reading a long
 *  line to its end from each unclosed bracket in it (100,000 of them took a minute). */
private const val REF_MAX = 1000

private val CITATION_RE = Regex("""【F:([^†】\n<>]{1,$REF_MAX})(?:†L(\d+)(?:-L\d+)?)?】""")

/** Codex's file citations (`【F:src/a.py†L12-L20】`, older replies) as markdown links to the file and line. */
internal fun codexCitations(md: String): String = CITATION_RE.replace(md) { m ->
    val (path, line) = m.destructured
    if (line.isEmpty()) "[$path](<$path>)" else "[$path:$line](<$path#L$line>)"
}

// Codex's inline directives: U+E200 name U+E202 args U+E201 (cite, genui, visualize, …).
private val DIRECTIVE_RE = Regex("\uE200(\\w+)\uE202([^\uE200\uE201]*)\uE201")
private val JSON_PATH_RE = Regex(""""path"\s*:\s*"([^"\\]*+(?:\\.[^"\\]*+)*+)"""")

/**
 * Codex's inline directives in [md], which its own screen draws as "Visualization unavailable on this
 * device" or not at all: `visualize` ({"path": an HTML file}) becomes a link to that file on a line
 * of its own; the rest (`cite`, `genui`: references to its web results) go.
 */
internal fun codexDirectives(md: String): String = if ('\uE200' !in md) md else DIRECTIVE_RE.replace(md) { m ->
    val path = if (m.groupValues[1] == "visualize") JSON_PATH_RE.find(m.groupValues[2])?.groupValues?.get(1)
        ?.replace("\\/", "/")?.replace("\\\\", "\\") else null
    if (path.isNullOrBlank()) "" else "\n\n[Visualization: ${path.substringAfterLast('/')}](<$path>)\n\n"
}

/** Whether a viewed file is a web page (Codex's visualizations): the viewer renders it. */
internal fun isHtmlPath(path: String) = path.substringAfterLast('.', "").lowercase() in setOf("html", "htm")

private val MD_LINK_RE = Regex("""\[([^\[\]\n]+)]\(\s*(<[^>\n]{1,$REF_MAX}>|[^)\s]+)""")

/** File links' labels in markdown [texts] → their targets; a later label wins. For [linkUnderlined]. */
internal fun fileLinkLabels(texts: List<String>): Map<String, String> =
    texts.flatMap { t -> MD_LINK_RE.findAll(t).map { it.groupValues[1].trim() to it.groupValues[2] }.toList() }
        .filter { isFileLink(it.second) }.toMap()

// No spaces, and a folder or a file extension (with an optional :line): audits/report.md, code.py:4
private val PATH_LIKE_RE = Regex("""^\S*(/\S*|\.[A-Za-z0-9]{1,8}(:\d+(:\d+)?)?)$""")

/**
 * [a] with each underlined run that is a file link's label ([labels]) or reads as a path
 * (`audits/report.md`, `code.py:4`) made a link to that file, unless it is a link already: Codex draws
 * a reply's links on its screen as underlined labels, with no target (no OSC 8).
 */
internal fun linkUnderlined(a: AnnotatedString, labels: Map<String, String>): AnnotatedString {
    val runs = mutableListOf<IntRange>()
    for (s in a.spanStyles.filter { it.item.textDecoration?.contains(androidx.compose.ui.text.style.TextDecoration.Underline) == true }
        .sortedBy { it.start }) {
        val last = runs.lastOrNull()
        if (last != null && s.start <= last.last + 1) runs[runs.lastIndex] = last.first..maxOf(last.last, s.end - 1)
        else runs += s.start until s.end
    }
    val links = runs.mapNotNull { r ->
        val raw = a.text.substring(r.first, r.last + 1)
        val text = raw.trim()
        val start = r.first + raw.indexOf(text)
        val target = labels[text] ?: text.takeIf { PATH_LIKE_RE.matches(it) && isFileLink(it) }
        if (text.isEmpty() || target == null || a.getLinkAnnotations(start, start + text.length).isNotEmpty()) null
        else Triple(target, start, start + text.length)
    }
    if (links.isEmpty()) return a
    val b = AnnotatedString.Builder(a)
    for ((target, s, e) in links) b.addLink(linkTo(target), s, e)
    return b.toAnnotatedString()
}

/**
 * Markdown as one line of plain text (a search snippet, whose line breaks the helper already turned
 * into spaces): heading marks, emphasis and code marks, and link targets dropped ([text](url) keeps
 * the text); table rows become their cells joined by " · ", without the |---| row; whitespace runs
 * become one space. Single `*`/`_` and "- " stay: they are as often literal.
 */
internal fun plainMarkdown(s: String): String = s
    // Outside `code` only: a shell pipeline keeps its pipes. Joining the parts drops the backticks.
    .split('`').mapIndexed { i, part ->
        if (i % 2 == 1) part
        else part.replace(TABLE_SEPARATOR_RE, "|")
            .replace(TABLE_ROWS_RE) { m -> m.value.split('|').map { it.trim() }.filter { it.isNotEmpty() }.joinToString(" · ") }
    }.joinToString("")
    .replace(Regex("""(^|\s)#{1,6}\s+"""), "$1")
    .replace(Regex("""!?\[([^\]\n]*)]\([^)\s…]*\)?"""), "$1")  // the snippet's cut can leave no ")"
    .replace(Regex("""\*\*|__|~~"""), "")
    .replace(Regex("""\s+"""), " ").trim()

private val TABLE_SEPARATOR_RE = Regex("""\|(?:\s*:?-{3,}:?\s*\|)+""")
// Three or more pipes, each run starting and ending at a space, the snippet's edge or its "…" cut.
private val TABLE_ROWS_RE = Regex("""(?<![^\s…])\|(?:[^|]*\|){2,}(?![^\s…])""")

private val WEB_URL_RE = Regex("""(?i)https?://[^\s]+""")

internal fun linkTo(url: String) = androidx.compose.ui.text.LinkAnnotation.Url(
    url, androidx.compose.ui.text.TextLinkStyles(androidx.compose.ui.text.SpanStyle(
        textDecoration = androidx.compose.ui.text.style.TextDecoration.Underline)))

// ---- key row ----

/**
 * A button in the thread's key row. Ids: `s:…` buttons with behaviour of their own (snippets, attach,
 * insert, Ctrl, Alt, Fn), `k:<tmux key>` built-in keys, `c:…` the user's own. A key button sends
 * [keys] (tmux key names, in order); a custom one may instead type [text] into the pane (no Enter).
 */
@kotlinx.serialization.Serializable
data class KeyButton(
    val id: String, val label: String, val keys: List<String> = emptyList(), val text: String? = null,
    /** Toggle instead of sending at once: armed until the next key (see [armedKeys]). */
    val latch: Boolean = false,
)

internal val SPECIAL_BUTTONS = listOf(
    KeyButton("s:snippets", "★ Snippets"), KeyButton("s:attach", "📎 Attach"), KeyButton("s:insert", "Insert"),
    KeyButton("s:ctrl", "Ctrl"), KeyButton("s:alt", "Alt"), KeyButton("s:shift", "Shift"), KeyButton("s:fn", "Fn"),
)

internal val BUILTIN_KEYS = listOf(
    "Esc" to "Escape", "^C" to "C-c", "↑" to "Up", "↓" to "Down", "⏎" to "Enter",
    "⌫" to "BSpace", "Del" to "DC", "Home" to "Home", "End" to "End",
    // Full-screen programs (pi, less, vim) keep their own history; tmux has no scrollback for them.
    "PgUp" to "PPage", "PgDn" to "NPage",
    "Tab" to "Tab", "⇧Tab" to "BTab", "1" to "1", "2" to "2", "3" to "3", "y" to "y", "n" to "n",
    // Not shown by default: available from the editor.
    "←" to "Left", "→" to "Right", "^D" to "C-d", "^Z" to "C-z", "^L" to "C-l", "^R" to "C-r", "4" to "4", "5" to "5",
).map { (label, key) -> KeyButton("k:$key", label, listOf(key)) }

/** The default row before 2026-11-30: the special buttons, then the keys up to "n". */
internal val KEY_ROW_V1: List<String> =
    SPECIAL_BUTTONS.map { it.id } + BUILTIN_KEYS.takeWhile { it.id != "k:Left" }.map { it.id }

/**
 * The default row, most used first (about seven fit before the edge): the agents' keys (Esc interrupts
 * and closes menus, Esc Esc rewinds; ⇧Tab cycles modes; ↑ ↓ history and menus), then the shell's
 * (^C, Tab, which also queues in Codex), attach and snippets, the Ctrl latch, then the rest. The digits
 * and y/n go last: the menu card has buttons for those.
 */
internal val DEFAULT_KEY_ROW: List<String> = listOf(
    "k:Escape", "k:BTab", "k:Up", "k:Down", "k:C-c", "k:Tab", "s:attach", "s:snippets", "s:ctrl", "k:Enter",
    "k:BSpace", "k:PPage", "k:NPage", "s:insert", "s:alt", "s:shift", "s:fn", "k:DC", "k:Home", "k:End",
    "k:1", "k:2", "k:3", "k:y", "k:n",
)

/**
 * A stored row whose built-in buttons are still the old default, in order, was never arranged by the user:
 * it becomes the new one. The user's own buttons ("c:…", added at the end) stay, after it.
 */
internal fun migrateKeyRow(row: List<String>): List<String> {
    val (own, builtin) = row.partition { it.startsWith("c:") }
    return if (builtin == KEY_ROW_V1) DEFAULT_KEY_ROW + own else row
}

/** Every button by id: special, built-in and the user's own. */
internal fun keyCatalog(custom: List<KeyButton>): Map<String, KeyButton> =
    (SPECIAL_BUTTONS + BUILTIN_KEYS + custom).associateBy { it.id }

/** A stored row made usable: ids no longer known dropped, repeats removed. */
internal fun cleanKeyRow(row: List<String>, known: Set<String>): List<String> = row.filter { it in known }.distinct()

/** [list] with the item at [index] moved [delta] places (clamped). */
internal fun <T> moveItem(list: List<T>, index: Int, delta: Int): List<T> {
    if (index !in list.indices) return list
    val to = (index + delta).coerceIn(0, list.lastIndex)
    return list.toMutableList().apply { add(to, removeAt(index)) }
}

/** A modifier spec rather than a key: "C-", "M-", "S-", or several ("C-M-"). */
internal fun isModifierSpec(keys: List<String>): Boolean =
    keys.isNotEmpty() && keys.all { it.matches(Regex("(?:[CMS]-)+")) }

/**
 * What a key press sends with the user's toggle buttons armed: armed modifier specs ("C-", "S-") are
 * put in front of [key]; any other armed button's keys (a tmux prefix like C-b) are sent before it.
 */
internal fun armedKeys(key: String, armed: List<KeyButton>): List<String> {
    val (mods, before) = armed.partition { isModifierSpec(it.keys) }
    val prefix = mods.joinToString("") { it.keys.joinToString("") }
    return before.flatMap { it.keys } + (prefix + key)
}

/** tmux key names typed for a custom button: "C-a d" → [C-a, d]. */
internal fun parseKeyNames(s: String): List<String> = s.trim().split(Regex("\\s+")).filter { it.isNotEmpty() }

/**
 * One step of dragging [id] along the key row: once the drag [dx] (px, + = right) passes half of the
 * neighbour's width ([width] includes the gap), the button swaps with it and the neighbour's width is
 * taken off the drag. Returns the new order and the drag left over.
 */
internal fun dragReorder(order: List<String>, id: String, dx: Float, width: (String) -> Int): Pair<List<String>, Float> {
    var list = order
    var rest = dx
    while (true) {
        val i = list.indexOf(id)
        if (i < 0) return list to rest
        val next = if (rest > 0) list.getOrNull(i + 1) else list.getOrNull(i - 1)
        val w = next?.let(width)?.toFloat() ?: return list to rest
        if (kotlin.math.abs(rest) <= w / 2) return list to rest
        list = moveItem(list, i, if (rest > 0) 1 else -1)
        rest += if (rest > 0) -w else w
    }
}


/** The composer's text after picking snippet [s]: appended after a space if there is text, then a space to type on. */
internal fun withSnippet(draft: String, s: String): String = (if (draft.isBlank()) s else "$draft $s").trimEnd() + " "

// ---- math in replies (Screens) ----

/**
 * Markdown with its LaTeX math as Unicode text, the way agy's own screen shows it (`tow₀(x) = x`):
 * `$…$` and `\(…\)` inline, `$$…$$` and `\[…\]` on a line of their own. An inline `$` pair follows
 * pandoc: the opening `$` is followed by a non-space, the closing one follows a non-space and isn't
 * followed by a digit, with no blank line between, so "costs $5 and $10" and "$HOME" stay. An escaped
 * `\$`, fenced code and code spans are never math. Everything else stays byte for byte.
 */
internal fun mathToUnicode(md: String): String =
    if ('$' !in md && "\\(" !in md && "\\[" !in md) md else mapProse(md, ::mathInProse)

/** [md] with [f] applied to each run of text outside fenced code blocks; the fences stay as they are. */
private fun mapProse(md: String, f: (String) -> String): String {
    val out = StringBuilder()
    val prose = StringBuilder()
    var fence: String? = null  // the open code fence's marker
    var start = 0
    while (start < md.length) {
        val nl = md.indexOf('\n', start)
        val end = if (nl < 0) md.length else nl + 1
        val line = md.substring(start, end)
        val m = FENCE_RE.matchEntire(line.trimEnd('\n', '\r'))
        if (fence == null) {
            if (m != null && !(m.groupValues[1][0] == '`' && '`' in m.groupValues[2])) {
                out.append(f(prose.toString())); prose.clear()
                fence = m.groupValues[1]
                out.append(line)
            } else prose.append(line)
        } else {
            out.append(line)
            if (m != null && m.groupValues[2].isBlank() && m.groupValues[1][0] == fence[0] && m.groupValues[1].length >= fence.length) fence = null
        }
        start = end
    }
    return out.append(f(prose.toString())).toString()
}

// A link (kept), a code span, or a bare file: URI, in that order of precedence.
private val REF_RE = Regex("""(!?\[[^\[\]\n]*]\([^)\n]{0,$REF_MAX}\))|`([^`\n]+)`|(file://[^\s)>\]"'`]+)""")
private val FILE_EXTS = setOf("md", "markdown", "txt", "py", "lean", "json", "jsonl", "sh", "log", "out", "pdf", "html", "htm",
    "tex", "csv", "tsv", "yaml", "yml", "toml", "kt", "kts", "java", "js", "mjs", "ts", "rs", "go", "c", "h", "cpp", "diff",
    "patch", "png", "jpg", "jpeg", "gif", "webp", "svg", "zip", "gz", "ipynb", "xml", "ini", "cfg", "conf", "sql")
// File names that link without a folder: documents and data an agent hands over, not source files
private val DOC_EXTS = setOf("md", "markdown", "txt", "pdf", "html", "htm", "log", "out", "csv", "tsv", "json", "jsonl",
    "zip", "gz", "png", "jpg", "jpeg", "gif", "webp", "svg", "tex", "diff", "patch", "ipynb")
// A path in a code span: rooted (/, ~/, ./, ../) or with a known file extension, no spaces, an optional :line[:col].
private val CODE_PATH_RE = Regex("""(?:~?/|\.\.?/)?[\w.@+-]+(?:/[\w.@+-]+)*/?(?::\d+(?::\d+)?)?""")

/** Whether code span text [s] names a file or folder (see [linkFileRefs]). */
internal fun isCodePath(s: String): Boolean {
    if (s.length > REF_MAX || !CODE_PATH_RE.matches(s)) return false
    val path = s.replace(Regex(""":\d+(:\d+)?$"""), "")
    if (path.startsWith("/") || path.startsWith("~/") || path.startsWith("./") || path.startsWith("../")) return path.length > 1
    val name = path.substringAfterLast('/')
    val ext = name.substringAfterLast('.', "").lowercase()
    val stem = name.substringBeforeLast('.')
    // `a.b.c` is a dotted name, not C source: a one-letter extension only after a dotless stem
    if ('/' !in path && ext !in DOC_EXTS) return false  // `tdroid_agent.py` alone is usually a mention, not a path here
    return ext in FILE_EXTS && stem.isNotEmpty() && (ext.length > 1 || '.' !in stem || '/' in path)
}

/**
 * File references that agents write as plain text made into file links ([isFileLink]): a path in a
 * code span (`` `docs/notes.md` ``, `` `src/a.py:12` ``, how Claude refers to files) stays code inside
 * the link; a bare `file://` URI (agy) gets its file name as the label. Links and fenced code stay.
 */
internal fun linkFileRefs(md: String): String =
    if ('`' !in md && "file://" !in md) md else mapProse(md) { p ->
        REF_RE.replace(p) { m ->
            val (link, code, uri) = m.destructured
            when {
                link.isNotEmpty() -> m.value
                code.isNotEmpty() -> if (isCodePath(code.trim())) "[`$code`](<${code.trim()}>)" else m.value
                else -> {
                    val u = uri.trimEnd('.', ',', ';', ':', '!', '?')
                    val raw = u.substringAfterLast('/').substringBefore('#')
                    // decode throws on a stray `%` (100%.md, file://%s)
                    val name = runCatching { java.net.URLDecoder.decode(raw.replace("+", "%2B"), "UTF-8") }.getOrDefault(raw).ifEmpty { u }
                    // no <…> around it: the parser drops an angle-bracketed file: destination (seen on the emulator)
                    "[${name.replace("[", "\\[").replace("]", "\\]")}]($u)" + uri.substring(u.length)
                }
            }
        }
    }

private val FENCE_RE = Regex("""[ \t]*(`{3,}|~{3,})(.*)""")

/** [mathToUnicode] for text outside fenced code. */
private fun mathInProse(p: String): String {
    val b = StringBuilder()
    // Per closer, how far a failed search for it got: none before that, so "\(" 100,000 times is read once.
    val none = HashMap<String, Int>()
    fun endOf(from: Int, close: String): Int {
        if (from < (none[close] ?: 0)) return -1
        return mathEnd(p, from, close).also { if (it < 0) none[close] = it.inv() }
    }
    var i = 0
    while (i < p.length) {
        val c = p[i]
        when {
            c == '`' -> {  // a code span, kept as it is; an unmatched run of backticks is literal
                val n = runLength(p, i, '`')
                val close = closingTicks(p, i + n, n)
                val to = if (close < 0) i + n else close + n
                b.append(p, i, to); i = to
            }
            c == '\\' && i + 1 < p.length && (p[i + 1] == '(' || p[i + 1] == '[') -> {
                val display = p[i + 1] == '['
                val end = endOf(i + 2, if (display) "\\]" else "\\)")
                if (end < 0) { b.append(p, i, i + 2); i += 2 }
                else i = putMath(b, p, p.substring(i + 2, end), display, end + 2)
            }
            c == '\\' -> { b.append(p, i, minOf(i + 2, p.length)); i += 2 }  // an escape (`\$`) is never a delimiter
            p.startsWith("$$", i) -> {
                val end = endOf(i + 2, "$$")
                if (end <= i + 2) { b.append("$$"); i += 2 }
                else i = putMath(b, p, p.substring(i + 2, end), true, end + 2)
            }
            c == '$' -> {
                val end = dollarEnd(p, i)
                if (end < 0) { b.append(c); i++ }
                else i = putMath(b, p, p.substring(i + 1, end), false, end + 1)
            }
            else -> { b.append(c); i++ }
        }
    }
    return b.toString()
}

private fun runLength(p: String, i: Int, c: Char): Int { var j = i; while (j < p.length && p[j] == c) j++; return j - i }

/** True when the newline at [j] starts a blank line: math and code spans don't cross paragraphs. */
private fun blankAfter(p: String, j: Int): Boolean {
    var k = j + 1
    while (k < p.length && (p[k] == ' ' || p[k] == '\t')) k++
    return k >= p.length || p[k] == '\n'
}

/** Where the run of exactly [n] backticks closing a code span starts, or -1. */
private fun closingTicks(p: String, from: Int, n: Int): Int {
    var j = from
    while (j < p.length) {
        if (p[j] == '`') { val m = runLength(p, j, '`'); if (m == n) return j; j += m }
        else if (p[j] == '\n' && blankAfter(p, j)) return -1
        else j++
    }
    return -1
}

/**
 * Where [close] ends the math starting at [from], skipping escapes (`\$`), or the complement (negative) of where
 * the search gave up. Math never holds a
 * backtick: a code span outranks it, so "$10 and `$x$`" is a price and code, not math up to the code's `$`.
 */
private fun mathEnd(p: String, from: Int, close: String): Int {
    var j = from
    while (j < p.length) {
        if (p.startsWith(close, j)) return j
        if (p[j] == '\\') j += 2
        else if (p[j] == '`' || p[j] == '\n' && blankAfter(p, j)) return j.inv()
        else j++
    }
    return j.inv()
}

/** Where the `$` closing inline math opened at [i] is, by pandoc's rules, or -1. */
private fun dollarEnd(p: String, i: Int): Int {
    if (i + 1 >= p.length || p[i + 1].isWhitespace()) return -1
    var j = i + 1
    while (j < p.length) {
        when (p[j]) {
            '\\' -> j += 2
            '$' -> return if (p[j - 1].isWhitespace() || p.getOrNull(j + 1)?.isDigit() == true) -1 else j
            '`' -> return -1  // as in mathEnd
            '\n' -> if (blankAfter(p, j)) return -1 else j++
            else -> j++
        }
    }
    return -1
}

/** Appends [tex] as Unicode (display math on a line of its own); returns where the text goes on in [p]. */
private fun putMath(b: StringBuilder, p: String, tex: String, display: Boolean, after: Int): Int {
    val text = texToUnicode(tex)
    val tail = b.substring(maxOf(0, b.length - 200))  // markers never fill 200 characters; a long line isn't read again for each formula
    val lineStart = (tail.length == b.length || '\n' in tail) && BLOCK_START_RE.matches(tail.substringAfterLast('\n'))
    if (!display) { b.append(mdEscape(text, lineStart)); return after }
    if (!lineStart) { while (b.endsWith(' ') || b.endsWith('\t')) b.setLength(b.length - 1); b.append('\n') }
    b.append(mdEscape(text, true))
    val eol = p.indexOf('\n', after).let { if (it < 0) p.length else it }
    if (p.substring(after, eol).none { it.isLetterOrDigit() }) return after  // "$$…$$." keeps its period
    b.append('\n')
    var k = after
    while (k < eol && (p[k] == ' ' || p[k] == '\t')) k++
    return k
}

/** A line so far holding no text, only indent and list or quote markers ("- ", "> ", "2. "). */
private val BLOCK_START_RE = Regex("""[ \t]*((>|[*+-][ \t]|\d{1,9}[.)][ \t])[ \t]*)*""")

/** Backslash-escapes what markdown would read as markup, so the converted math shows literally. */
private fun mdEscape(s: String, lineStart: Boolean): String = buildString {
    var start = lineStart
    for (c in s) {
        if (c in "\\`*_[]<|~" || (start && c in ">#-+=")) append('\\')
        append(c)
        start = c == '\n'
    }
}

/**
 * LaTeX math as Unicode text: Greek letters and symbols, `x^2` → `x²` and `x_1` → `x₁` where every
 * character has a Unicode form (else `x^(…)`, innermost first: `2^{2^{2^x}}` → `2^(2^(2ˣ))`), `\frac{a}{b}`
 * → `a/b` (a part of more than one token in parentheses), `\sqrt` → `√`, fonts and `\operatorname` as
 * their text. An unknown command loses its backslash; stray braces go.
 */
internal fun texToUnicode(tex: String): String = runCatching { Tex(tex).seq(script = false, top = true).trim() }.getOrDefault(tex)

private class Tex(val s: String) {
    var i = 0

    /** Up to the end of the current `{group}` (its `}` consumed) or of the text; at [top] a stray `}` is dropped. */
    fun seq(script: Boolean, top: Boolean = false): String {
        val b = StringBuilder()
        while (i < s.length) {
            val c = s[i++]
            when {
                c == '}' -> if (top) continue else break
                c == '{' -> put(b, seq(script))
                c == '^' || c == '_' -> b.append(scriptText(arg(true), c == '^'))
                c == '\\' -> command(b, script)
                // TeX ignores spaces in math; outside scripts they're kept, as the author spaced it
                c.isWhitespace() -> if (!script) put(b, " ")
                c == '&' || c == '~' -> put(b, " ")
                else -> put(b, c.toString())
            }
        }
        return b.toString()
    }

    /** One argument: a `{group}`, a command with its own arguments, or one character. */
    fun arg(script: Boolean): String {
        while (i < s.length && s[i].isWhitespace()) i++
        if (i >= s.length || s[i] == '}') return ""
        val c = s[i++]
        return when {
            c == '{' -> seq(script)
            c == '\\' -> StringBuilder().also { command(it, script) }.toString()
            c.isHighSurrogate() && i < s.length -> "$c${s[i++]}"
            else -> c.toString()
        }
    }

    fun command(b: StringBuilder, script: Boolean) {
        if (i >= s.length) return
        if (s[i] !in 'a'..'z' && s[i] !in 'A'..'Z') {  // a control symbol: \, \{ \\ …
            when (val c = s[i++]) {
                ',' -> put(b, " ")
                ';', ':', '>' -> put(b, " ")
                '!' -> {}
                '\\' -> { trimSpaces(b); b.append('\n') }
                '|' -> put(b, "‖")
                else -> put(b, if (c.isWhitespace()) " " else c.toString())
            }
            return
        }
        val start = i
        while (i < s.length && (s[i] in 'a'..'z' || s[i] in 'A'..'Z')) i++
        val name = s.substring(start, i)
        if (i < s.length && s[i] == '*') i++  // \operatorname*
        when (name) {
            in TEX_SYMBOLS -> {
                val spaced = !script && name in TEX_SPACED
                if (spaced) put(b, " ")
                put(b, TEX_SYMBOLS.getValue(name))
                if (spaced) put(b, " ")
            }
            in TEX_TEXT -> put(b, arg(script))
            "mathbb" -> put(b, arg(script).map { BLACKBOARD[it] ?: it.toString() }.joinToString(""))
            "frac", "dfrac", "tfrac", "cfrac" -> { val n = arg(script); val d = arg(script); put(b, "${paren(n)}/${paren(d)}") }
            "sqrt" -> {
                val e = if (s.startsWith("[", i)) s.indexOf(']', i) else -1
                val index = if (e < 0) "" else texToUnicode(s.substring(i + 1, e)).also { i = e + 1 }
                put(b, scriptText(index, true) + "√" + paren(arg(script)))
            }
            "binom", "dbinom", "tbinom" -> { val n = arg(script).trim(); val k = arg(script).trim(); put(b, "C($n, $k)") }
            "pmod" -> put(b, " (mod ${arg(script).trim()})")
            "begin", "end" -> arg(script)  // the environment's name; `&` and `\\` lay out its rows
            "left", "right", "middle", "big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr",
            "biggl", "biggr", "Biggl", "Biggr" -> if (s.startsWith(".", i)) i++  // `\left.` is no delimiter
            "displaystyle", "textstyle", "scriptstyle", "scriptscriptstyle", "limits", "nolimits" -> {}
            "quad" -> pad(b, 2)
            "qquad" -> pad(b, 4)
            in TEX_ACCENTS -> {
                val mark = TEX_ACCENTS.getValue(name)
                put(b, buildString { arg(script).codePoints().forEach { appendCodePoint(it); if (!Character.isWhitespace(it)) append(mark) } })
            }
            else -> {  // a named function (\log, \sin) or an unknown command: its name
                put(b, name)
                if (name in TEX_FUNCTIONS && s.startsWith("\\", i) && s.getOrNull(i + 1)?.isLetter() == true) put(b, " ")  // \sin\theta
            }
        }
    }
}

private const val OPENERS = "([{⟨⌊⌈"
private const val CLOSERS = ")]}⟩⌋⌉"

/** Appends [t] to [b] with one space at most between them, none after an opening or before a closing bracket. */
private fun put(b: StringBuilder, t: String) {
    if (t.isEmpty()) return
    val last = b.lastOrNull()
    if (t[0].isWhitespace() && (last == null || last.isWhitespace() || last in OPENERS)) { b.append(t.trimStart()); return }
    if (t[0] in CLOSERS) while (b.endsWith(' ')) b.setLength(b.length - 1)
    b.append(t)
}

private fun trimSpaces(b: StringBuilder) { while (b.endsWith(' ') || b.endsWith(' ')) b.setLength(b.length - 1) }

private fun pad(b: StringBuilder, n: Int) { trimSpaces(b); if (b.isNotEmpty() && !b.endsWith('\n')) b.append(" ".repeat(n)) }

private val SUP = ("0123456789+-−=()abcdefghijklmnoprstuvwxyzABDEGHIJKLMNOPRTUVW∘′" zip
    "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻᴬᴮᴰᴱᴳᴴᴵᴶᴷᴸᴹᴺᴼᴾᴿᵀᵁⱽᵂ°′").toMap()
private val SUB = ("0123456789+-−=()aehijklmnoprstuvx" zip "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ").toMap()

/** [t] as a superscript ([up]) or subscript: Unicode forms when every character has one, else `^x` or `^(…)`. */
private fun scriptText(t: String, up: Boolean): String {
    val map = if (up) SUP else SUB
    val tight = t.filterNot { it.isWhitespace() }
    if (tight.isEmpty()) return ""
    if (tight.all { it in map }) return tight.map { map.getValue(it) }.joinToString("")
    val x = t.trim()
    return (if (up) "^" else "_") + if (x.codePointCount(0, x.length) == 1 || wrapped(x)) x else "($x)"
}

private val ATOM_RE = Regex("[∂∇√]?(\\p{L}+|\\d+(\\.\\d+)?)[" + (SUP.values + SUB.values).joinToString("") + "]*")

/** A fraction's part or a root's radicand, in parentheses when it is more than one token ("2x", "n+1"; not "dx", "x²"). */
private fun paren(x: String): String {
    val t = x.trim()
    return if (t.isEmpty() || t.codePointCount(0, t.length) == 1 || ATOM_RE.matches(t) || wrapped(t)) t else "($t)"
}

/** True when [t] is one parenthesised group: "(a+b)", not "(a)+(b)". */
private fun wrapped(t: String): Boolean {
    if (t.length < 2 || t[0] != '(' || t.last() != ')') return false
    var depth = 0
    for ((k, c) in t.withIndex()) {
        if (c == '(') depth++
        else if (c == ')' && --depth == 0 && k < t.lastIndex) return false
    }
    return true
}

private val BLACKBOARD = mapOf('N' to "ℕ", 'Z' to "ℤ", 'Q' to "ℚ", 'R' to "ℝ", 'C' to "ℂ", 'P' to "ℙ", 'F' to "𝔽")

private val TEX_TEXT = setOf("operatorname", "mathrm", "text", "textrm", "mathit", "mathbf", "boldsymbol", "bm",
    "mathsf", "mathtt", "mathnormal", "textbf", "textit", "textsf", "texttt", "mbox", "emph", "boxed",
    "mathcal", "mathfrak", "mathscr")

private val TEX_ACCENTS = mapOf("hat" to '̂', "widehat" to '̂', "tilde" to '̃', "widetilde" to '̃',
    "bar" to '̄', "overline" to '̅', "underline" to '̲', "vec" to '⃗', "dot" to '̇', "ddot" to '̈')

private val TEX_FUNCTIONS = setOf("log", "ln", "exp", "sin", "cos", "tan", "sec", "csc", "cot", "arcsin", "arccos",
    "arctan", "sinh", "cosh", "tanh", "max", "min", "lim", "limsup", "liminf", "sup", "inf", "gcd", "lcm", "det",
    "dim", "ker", "deg", "arg", "Pr")

/** Binary operators and relations: a space on each side, outside sub- and superscripts (as TeX spaces them). */
private val TEX_SPACED = setOf("cdot", "times", "div", "circ", "ast", "star", "cup", "cap", "setminus", "land",
    "wedge", "lor", "vee", "oplus", "otimes", "bullet", "mod", "bmod",
    "le", "leq", "leqslant", "ge", "geq", "geqslant", "ne", "neq", "approx", "equiv", "sim", "simeq", "cong",
    "propto", "ll", "gg", "in", "notin", "ni", "subset", "subseteq", "supset", "supseteq", "to", "rightarrow",
    "leftarrow", "gets", "Rightarrow", "implies", "Leftarrow", "Leftrightarrow", "iff", "leftrightarrow",
    "longrightarrow", "Longrightarrow", "mapsto", "mid", "nmid", "parallel", "perp")

private val TEX_SYMBOLS = mapOf(
    "alpha" to "α", "beta" to "β", "gamma" to "γ", "delta" to "δ", "epsilon" to "ϵ", "varepsilon" to "ε",
    "zeta" to "ζ", "eta" to "η", "theta" to "θ", "vartheta" to "ϑ", "iota" to "ι", "kappa" to "κ",
    "lambda" to "λ", "mu" to "μ", "nu" to "ν", "xi" to "ξ", "omicron" to "ο", "pi" to "π", "varpi" to "ϖ",
    "rho" to "ρ", "varrho" to "ϱ", "sigma" to "σ", "varsigma" to "ς", "tau" to "τ", "upsilon" to "υ",
    "phi" to "ϕ", "varphi" to "φ", "chi" to "χ", "psi" to "ψ", "omega" to "ω",
    "Gamma" to "Γ", "Delta" to "Δ", "Theta" to "Θ", "Lambda" to "Λ", "Xi" to "Ξ", "Pi" to "Π",
    "Sigma" to "Σ", "Upsilon" to "Υ", "Phi" to "Φ", "Psi" to "Ψ", "Omega" to "Ω",
    "le" to "≤", "leq" to "≤", "leqslant" to "≤", "ge" to "≥", "geq" to "≥", "geqslant" to "≥",
    "ne" to "≠", "neq" to "≠", "approx" to "≈", "equiv" to "≡", "sim" to "∼", "simeq" to "≃", "cong" to "≅",
    "propto" to "∝", "ll" to "≪", "gg" to "≫", "in" to "∈", "notin" to "∉", "ni" to "∋",
    "subset" to "⊂", "subseteq" to "⊆", "supset" to "⊃", "supseteq" to "⊇", "cup" to "∪", "cap" to "∩",
    "setminus" to "∖", "emptyset" to "∅", "varnothing" to "∅", "forall" to "∀", "exists" to "∃", "neg" to "¬",
    "land" to "∧", "wedge" to "∧", "lor" to "∨", "vee" to "∨", "to" to "→", "rightarrow" to "→",
    "leftarrow" to "←", "gets" to "←", "leftrightarrow" to "↔", "longrightarrow" to "⟶",
    "Rightarrow" to "⇒", "implies" to "⇒", "Longrightarrow" to "⟹", "Leftarrow" to "⇐",
    "Leftrightarrow" to "⇔", "iff" to "⇔", "mapsto" to "↦", "infty" to "∞", "partial" to "∂", "nabla" to "∇",
    "cdot" to "·", "times" to "×", "div" to "÷", "pm" to "±", "mp" to "∓", "circ" to "∘", "ast" to "∗",
    "star" to "⋆", "bullet" to "•", "oplus" to "⊕", "otimes" to "⊗",
    "ldots" to "…", "dots" to "…", "cdots" to "…", "vdots" to "⋮", "ddots" to "⋱",
    "sum" to "∑", "prod" to "∏", "int" to "∫", "oint" to "∮", "mid" to "∣", "nmid" to "∤",
    "parallel" to "∥", "perp" to "⊥", "angle" to "∠", "lfloor" to "⌊", "rfloor" to "⌋", "lceil" to "⌈",
    "rceil" to "⌉", "langle" to "⟨", "rangle" to "⟩", "lbrace" to "{", "rbrace" to "}",
    "vert" to "|", "lvert" to "|", "rvert" to "|", "Vert" to "‖", "lVert" to "‖", "rVert" to "‖",
    "prime" to "′", "hbar" to "ℏ", "ell" to "ℓ", "aleph" to "ℵ", "degree" to "°",
    "therefore" to "∴", "top" to "⊤", "bot" to "⊥", "colon" to ":", "lt" to "<", "gt" to ">",
    "mod" to "mod", "bmod" to "mod",
)
