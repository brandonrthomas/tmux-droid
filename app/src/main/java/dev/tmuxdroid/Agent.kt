package dev.tmuxdroid

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import net.schmizz.keepalive.KeepAliveProvider
import net.schmizz.sshj.DefaultConfig
import net.schmizz.sshj.SSHClient
import net.schmizz.sshj.transport.verification.HostKeyVerifier
import net.schmizz.sshj.userauth.keyprovider.KeyProvider
import android.os.SystemClock
import java.io.BufferedReader
import java.io.IOException
import java.io.InputStreamReader
import java.io.OutputStream
import java.security.PublicKey
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger

// coerceInputValues: a null for a field with a default (e.g. "live": null) takes the default
// instead of failing the whole event.
val json = Json { ignoreUnknownKeys = true; explicitNulls = false; encodeDefaults = true; coerceInputValues = true }

// ---- protocol models (DESIGN.md "Agent protocol (v1)") ----

@Serializable
data class ServerConfig(
    val name: String,
    val host: String,
    val port: Int = 22,
    val user: String,
    val enabled: Boolean = true,
)

@Serializable
data class ClaudeInfo(
    val sessionId: String? = null,
    val name: String? = null,
    val transcript: Boolean = false,
    val state: String = "unknown",
    /** "claude", "pi" (pi coding agent), "codex" (Codex CLI) or "agy" (Antigravity CLI); all have the same shape. */
    val harness: String = "claude",
    /** Other panes whose agent writes this same session (one resumed it while this one ran). */
    val shared: List<String> = emptyList(),
    /** The helper picked this session by a fallback (newest file here, start times), not an exact match. */
    val guessed: Boolean = false,
) {
    val isPi: Boolean get() = harness == "pi"
    /** Claude and Codex turn an image path pasted on its own into "[Image #N]", agy into an attachment: the tray works. */
    val takesImages: Boolean get() = harness == "claude" || harness == "codex" || harness == "agy"
    /** Inbox / search-hit prefix. */
    val glyph: String get() = when (harness) { "pi" -> "π "; "codex" -> "◆ "; "agy" -> "▲ "; else -> "✦ " }
    val agentName: String get() = when (harness) { "pi" -> "pi"; "codex" -> "Codex"; "agy" -> "Antigravity"; else -> "Claude" }
}

@Serializable
data class Pane(
    val id: String,
    val session: String = "",
    val window: Int = 0,
    val windowName: String = "",
    val index: Int = 0,
    val title: String = "",
    val cwd: String = "",
    /** An agent in an sbx sandbox: its workspace's name (from SBX_WORKSPACE), where the pane's cwd is only
     *  the folder sbx was launched from. */
    val workspace: String? = null,
    val cmd: String = "",
    val active: Boolean = false,
    val width: Int = 0,
    val height: Int = 0,
    val activity: Long = 0,
    /** Changing constantly (a log, a ticker), so the agent no longer moves it up the inbox. */
    val live: Boolean = false,
    val claude: ClaudeInfo? = null,
) {
    /** The session's title; for an agent without one yet (a fresh agy or Codex), its name rather than a
     *  window name tmux took from a shell or the agent's own command ("bash", "antigravity"); else the
     *  window's name. */
    val displayName: String
        get() = claude?.name?.takeIf { it.isNotBlank() }
            ?: claude?.agentName?.takeIf { windowName.isBlank() || windowName in GENERIC_WINDOW_NAMES || windowName == cmd }
            ?: windowName.takeIf { it.isNotBlank() }
            ?: cmd
}

private val GENERIC_WINDOW_NAMES = setOf("bash", "zsh", "sh", "fish", "dash", "claude", "pi", "codex", "antigravity", "node")

@Serializable
data class ToolInfo(
    val name: String,
    val summary: String? = null,
    val input: String? = null,
    val output: String? = null,
    val error: Boolean = false,
    val truncated: Boolean = false,
)

@Serializable
data class Msg(
    val uuid: String,
    val t: String? = null,
    val role: String,
    val kind: String,
    val text: String? = null,
    val sidechain: Boolean = false,
    val tool: ToolInfo? = null,
    /** Images pasted with a prompt, by id; fetched with the helper's `image` op. */
    val images: List<String> = emptyList(),
)

@Serializable
data class SearchSnippet(val role: String = "", val text: String = "")

@Serializable
data class SearchResult(val pane: String, val count: Int = 0, val snippets: List<SearchSnippet> = emptyList())

/** A `list-dirs` reply: `path` resolved to an absolute path, its subdirectory names, sorted. */
@Serializable
data class DirListing(val path: String, val parent: String, val dirs: List<String> = emptyList(), val truncated: Boolean = false) {
    /** At `/` the helper sends `parent == path`: no Up row. */
    val atRoot: Boolean get() = parent == path
}

@Serializable
data class Cursor(val x: Int = 0, val y: Int = 0)

@Serializable
data class PromptOption(
    val key: String,
    val label: String,
    val selected: Boolean = false,
    /** Keys that pick this option when it has no number (pi): arrows from the highlighted item, then Enter. */
    val keys: List<String> = emptyList(),
    /** Text under the label (Claude's AskUserQuestion option descriptions, /rewind's "No code changes"). */
    val description: String? = null,
)

/** A numbered menu on screen (e.g. Claude's permission dialog), parsed by the agent. */
@Serializable
data class Prompt(
    val question: String = "", val detail: String = "", val options: List<PromptOption> = emptyList(),
    /** Claude's AskUserQuestion preview for the highlighted option (code, a command…), or null. */
    val preview: String? = null,
    /** The preview is the whole markdown from the AskUserQuestion call (else plain text read off the screen). */
    val previewMarkdown: Boolean = false,
    /** Claude's /model: the highlighted model's effort level (Left / Right move it); null for other menus. */
    val effort: String? = null,
    /** What closes that menu (session only, save as default). When set, the options only move its highlight. */
    val apply: List<PromptOption> = emptyList(),
    /** Names this menu for `pick` and `send` (docs/protocol.md): the helper refuses them once another is up. "" from an older helper. */
    val id: String = "",
)

/** A fresh agent's screen, read by the helper: "Claude Code" 2.1.325, model and folder rows, status rows. */
@Serializable
data class Intro(
    val agent: String = "",
    val version: String? = null,
    val details: List<String> = emptyList(),
    val status: List<String> = emptyList(),
)

/** A tmux session on a server (helper `sessions`). */
@Serializable
data class TmuxSession(val name: String = "", val windows: Int = 0, val attached: Int = 0, val created: Long = 0)

@Serializable
data class Screen(
    val pane: String = "",
    val text: String = "",
    val width: Int = 0,
    val height: Int = 0,
    val cursor: Cursor = Cursor(),
    val prompt: Prompt? = null,
    /** The agent's busy line without its spinner (Claude "Pondering… (12s · …)", pi "Working"), or null. */
    val status: String? = null,
    /** Claude's or Codex's input line: "" when empty, null when no input box shows (a menu, another agent). */
    val input: String? = null,
    /** Text in the input line that the helper can't give whole (some rows of a long one, a paste's label): said, never taken to edit. */
    val inputPart: String? = null,
    /** pi only, while it works: its screen rows for the turn in progress (not yet in its session file). */
    val live: String? = null,
    /** A full-screen program (alternate screen): no scrollback. */
    val alt: Boolean = false,
    /** A fresh agent with no session file yet: what its screen says about the session. */
    val intro: Intro? = null,
    /** The program turned on mouse reporting: drags scroll it with wheel notches (helper op `wheel`). */
    val mouse: Boolean = false,
    /** Scrollback above the screen: replaces what the app has when historyReset, else historyAppend adds to it. */
    val history: String? = null,
    val historyAppend: String? = null,
    val historyReset: Boolean = false,
)

@Serializable
data class Hello(
    val agent: String = "",
    val version: String = "",
    val proto: Int = 0,
    val host: String = "",
    val tmux: String = "",
    /** Op names the helper understands (helpers before 0.2.0 don't send it). */
    val ops: List<String> = emptyList(),
)

/** The oldest helper this app is written against. Older ones still connect, with a warning. */
const val MIN_HELPER_VERSION = "0.4.0"

/** Compares dotted versions numerically ("0.10.0" > "0.9.1"); missing or non-numeric parts count as 0. */
fun compareVersions(a: String, b: String): Int {
    fun parts(v: String) = v.trim().split('.').map { p -> p.takeWhile { it.isDigit() }.toIntOrNull() ?: 0 }
    val x = parts(a)
    val y = parts(b)
    for (i in 0 until maxOf(x.size, y.size)) {
        val c = x.getOrElse(i) { 0 }.compareTo(y.getOrElse(i) { 0 })
        if (c != 0) return c
    }
    return 0
}

fun Hello.isOutdated(): Boolean = compareVersions(version, MIN_HELPER_VERSION) < 0

/** "helper 0.1.0", as shown in the inbox pill. */
fun Hello.helperLabel(): String = "helper ${version.ifBlank { "?" }}"

/** The warning for an outdated helper (Servers card, thread banner), or null when it is current. */
fun Hello.outdatedNote(): String? =
    if (isOutdated()) "${helperLabel()} is out of date; update it to $MIN_HELPER_VERSION (see docs)" else null

sealed interface ConnStatus {
    data object Idle : ConnStatus
    data object Connecting : ConnStatus
    data class Connected(val hello: Hello) : ConnStatus
    data class Failed(val message: String, val retrying: Boolean) : ConnStatus
}

class AgentError(message: String) : Exception(message)
class NotConnected : Exception("not connected")

/** What [AgentConnection.input] reports for an input that never went out, and for one without a reply when the link dropped. */
internal const val NOT_SENT = "not sent: no connection"
internal const val MAY_NOT_HAVE_ARRIVED = "it may not have arrived: the connection dropped"
private const val WRITE_PIECE = 16 * 1024
private const val WAKE_ANSWER_MS = 3_000L

/**
 * One SSH connection running `tdroid-agent serve`, reconnecting with backoff.
 * Replies are matched to requests by id; everything with an "ev" key goes to [events].
 * Pasted text (`send`) given while disconnected is queued and sent after the next hello if it is at
 * most [OFFLINE_MAX_AGE_MS] old; keys, live typing and wheel notches are never queued ([queueable]).
 * Every input's failure reaches its caller; the count of refused keys goes to [dropped]. An input that may
 * have gone out is never sent again.
 *
 * Each run of the loop owns its SSH client ([Link]) and a generation number: after [stop] (or a
 * newer [start]) an old run, still blocked in a connect or a read, touches nothing shared.
 */
class AgentConnection(
    val server: ServerConfig,
    private val key: () -> KeyProvider,
    private val pins: HostKeyVerifier,
    private val scope: CoroutineScope,
    private val now: () -> Long = SystemClock::elapsedRealtime,
) {
    private val _status = MutableStateFlow<ConnStatus>(ConnStatus.Idle)
    val status: StateFlow<ConnStatus> = _status
    private val _events = MutableSharedFlow<JsonObject>(extraBufferCapacity = 512)
    val events: SharedFlow<JsonObject> = _events
    private val _queued = MutableStateFlow(0)
    val queued: StateFlow<Int> = _queued
    private val _dropped = MutableSharedFlow<String>(extraBufferCapacity = 16)
    /** A note for key inputs refused while offline ([droppedNote]). */
    val dropped: SharedFlow<String> = _dropped

    private val pending = ConcurrentHashMap<Int, CompletableDeferred<JsonObject>>()
    private val nextId = AtomicInteger(1)

    /** Guards [generation], [link] and status changes; held only briefly (never across socket I/O). */
    private val lock = Any()
    /** Bumped by [start] and [stop]: a run whose number is stale leaves shared state alone. */
    private var generation = 0
    /** The current run's link, once its helper process is started; null otherwise. */
    @Volatile private var link: Link? = null

    /**
     * Guards the order of input, [offline], [notSent] and [Link.unanswered]; never held across socket I/O.
     * Input checks "connected?" and is handed to the link (or queued) under it, and a hello flushes the
     * queue and publishes Connected under it, so new input can neither overtake the flush nor be queued
     * after it and stranded.
     */
    private val writeLock = Any()
    private val offline = ArrayDeque<Input>()
    /** Key inputs refused while offline since the last hello. */
    private var notSent = 0

    private var job: Job? = null
    /** Ends the wait before the next retry ([wake]). */
    private val retryNow = Channel<Unit>(Channel.CONFLATED)
    /** App off screen: slower keepalives and pings (the helper's idle timeout is 120 s or more). */
    @Volatile private var background = false

    /** An input until its reply comes: [onFail] hears why it didn't arrive, or that it may not have. */
    private class Input(val id: Int, val queued: QueuedInput, val onFail: (String) -> Unit)

    /** One run's SSH client and what is on its way over it. */
    private class Link(val client: SSHClient) {
        /** Lines for the helper, written in order by a coroutine of the run's own: a dead link blocks only that. */
        val lines = Channel<String>(Channel.UNLIMITED)
        /** Inputs handed to [lines] with no reply yet, oldest first. Guarded by [writeLock]. */
        val unanswered = LinkedHashMap<Int, Input>()
        /** When a line last came, or a piece of one last went out. */
        @Volatile var aliveAt = 0L

        /** Runs [writeLoop]. */
        @Volatile var writer: Job? = null

        /**
         * Not on the main thread. sshj's own close waits for locks a write stuck on a dead link holds, so that
         * ends first: closing the socket frees one stuck there, cancelling one waiting for the channel's window.
         */
        fun close() {
            lines.cancel()
            runCatching { client.socket?.close() }
            writer?.cancel()
            runCatching { client.disconnect() }
        }
    }

    private fun keepAliveSeconds() = if (background) 60 else 15
    private fun pingEveryMs() = if (background) 90_000L else 30_000L

    /** Takes effect at the next keepalive or ping tick; no reconnect. */
    fun setBackground(on: Boolean) {
        background = on
        runCatching { link?.client?.connection?.keepAlive?.keepAliveInterval = keepAliveSeconds() }
    }

    fun start() {
        if (job?.isActive == true) return
        val g = synchronized(lock) { ++generation }
        job = scope.launch(Dispatchers.IO) { runLoop(g) }
    }

    fun stop() {
        val l = synchronized(lock) {
            generation++
            _status.value = ConnStatus.Idle
            link.also { link = null }
        }
        job?.cancel()
        job = null
        if (l != null) scope.launch(Dispatchers.IO) { l.close() }
        failPending(NotConnected())
    }

    private fun isCurrent(g: Int) = synchronized(lock) { generation == g }

    private fun publish(g: Int, st: ConnStatus) = synchronized(lock) { if (generation == g) _status.value = st }

    private suspend fun runLoop(g: Int) {
        var backoff = 1_000L
        while (currentCoroutineContext().isActive && isCurrent(g)) {
            try {
                publish(g, ConnStatus.Connecting)
                connectAndRead(g) { backoff = 1_000L }
                publish(g, ConnStatus.Failed("agent exited", retrying = true))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                val mismatch = hostKeyMismatch(e)
                if (mismatch != null) {
                    // Retrying can't help, and must not: the user decides (Forget host key).
                    publish(g, ConnStatus.Failed(mismatch.message ?: "host key mismatch", retrying = false))
                    if (isCurrent(g)) failPending(mismatch)
                    return
                }
                publish(g, ConnStatus.Failed(rootMessage(e), retrying = true))
            }
            if (isCurrent(g)) failPending(NotConnected())
            val woken = withTimeoutOrNull(backoff) { retryNow.receive() } != null
            backoff = if (woken) 1_000L else (backoff * 2).coerceAtMost(30_000L)
        }
    }

    private suspend fun connectAndRead(g: Int, onHello: () -> Unit) {
        // KEEP_ALIVE sends keepalive@openssh.com requests and disconnects after 5 unanswered
        // (sshj's default only sends heartbeats and never notices a dead link).
        val c = SSHClient(DefaultConfig().apply { keepAliveProvider = KeepAliveProvider.KEEP_ALIVE })
        val l = Link(c)
        var pinger: Job? = null
        try {
            // sshj wraps what a verifier throws (TransportException), so remember a mismatch here.
            var mismatch: HostKeyMismatch? = null
            c.addHostKeyVerifier(object : HostKeyVerifier by pins {
                override fun verify(hostname: String, port: Int, key: PublicKey): Boolean =
                    try { pins.verify(hostname, port, key) } catch (e: HostKeyMismatch) { mismatch = e; throw e }
            })
            c.connectTimeout = 10_000
            // sshj starts its keepalive thread inside connect(), and only if the interval is set by then.
            c.connection.keepAlive.keepAliveInterval = keepAliveSeconds()
            c.timeout = 15_000  // a server that accepts but never sends its SSH banner
            try {
                c.connect(server.host, server.port)
            } catch (e: Exception) {
                throw mismatch ?: e
            }
            c.socket?.soTimeout = 0  // an idle link is fine
            c.authPublickey(server.user, key())
            val cmd = c.startSession().exec("exec \"\$HOME/.local/bin/tdroid-agent\" serve")
            l.writer = scope.launch(Dispatchers.IO) { writeLoop(l, cmd.outputStream) }
            synchronized(lock) {
                if (generation != g) return  // stopped meanwhile; finally closes it
                link = l
            }
            val reader = BufferedReader(InputStreamReader(cmd.inputStream, Charsets.UTF_8))
            readLoop(g, l, reader) {
                // Pings keep the agent's idle watchdog fed, and a missed reply means the link
                // is dead: closing this run's client makes its read loop fail and reconnect.
                pinger?.cancel()
                pinger = scope.launch(Dispatchers.IO) {
                    do delay(pingEveryMs()) while (answers(l, 10_000))
                    l.close()
                }
                onHello()
            }
            val err = cmd.errorStream.bufferedReader().readText().trim()
            if (err.isNotEmpty()) throw AgentError(err.lines().last())
        } finally {
            pinger?.cancel()
            synchronized(lock) { if (link === l) link = null }
            l.close()
            synchronized(writeLock) { l.unanswered.values.toList().also { l.unanswered.clear() } }
                .forEach { it.onFail(MAY_NOT_HAVE_ARRIVED) }
        }
    }

    private suspend fun readLoop(g: Int, l: Link, reader: BufferedReader, onHello: () -> Unit) {
        while (currentCoroutineContext().isActive) {
            val line = reader.readLine() ?: break
            l.aliveAt = now()
            if (line.isBlank()) continue
            val obj = try {
                json.parseToJsonElement(line).jsonObject
            } catch (e: Exception) {
                continue
            }
            val ev = obj["ev"]?.jsonPrimitive?.contentOrNull
            if (ev == null) {
                val id = obj["id"]?.jsonPrimitive?.contentOrNull?.toIntOrNull()
                if (id != null) {
                    pending.remove(id)?.complete(obj)
                    val input = synchronized(writeLock) { l.unanswered.remove(id) }
                    if (input != null) replyError(obj)?.let(input.onFail)
                }
                continue
            }
            if (ev == "hello") {
                val hello = json.decodeFromJsonElement(Hello.serializer(), obj)
                // Queued input goes out before anything can see Connected (see [writeLock]).
                val tooOld = synchronized(writeLock) {
                    if (!isCurrent(g)) return
                    flushOffline(l).also { publish(g, ConnStatus.Connected(hello)) }
                }
                tooOld.forEach { it.onFail(NOT_SENT) }
                onHello()
            }
            if (!isCurrent(g)) return  // stopped while this line was on its way
            _events.emit(obj)
        }
    }

    /** The error of a refused request, null for an ok reply. */
    private fun replyError(reply: JsonObject): String? =
        if (reply["ok"]?.jsonPrimitive?.booleanOrNull == true) null else reply["error"]?.jsonPrimitive?.contentOrNull ?: "agent error"

    suspend fun request(op: String, args: JsonObject = JsonObject(emptyMap()), timeoutMs: Long = 15_000): JsonObject {
        val id = nextId.getAndIncrement()
        val obj = buildJsonObject {
            put("id", id)
            put("op", op)
            args.forEach { (k, v) -> put(k, v) }
        }
        val d = CompletableDeferred<JsonObject>()
        pending[id] = d
        try {
            val l = link ?: throw NotConnected()
            if (l.lines.trySend(obj.toString()).isFailure) throw NotConnected()
            // A plain exception, not withTimeout's TimeoutCancellationException: callers that rethrow
            // cancellation (the pinger) would otherwise take a timeout for their own cancellation.
            val reply = withTimeoutOrNull(timeoutMs) { d.await() } ?: throw AgentError("$op: no reply in ${timeoutMs / 1000} s")
            replyError(reply)?.let { throw AgentError(it) }
            return reply
        } finally {
            pending.remove(id)
        }
    }

    /**
     * Input that nobody waits for: it goes out in call order, and [onFail] (any thread) hears when the
     * helper refused it or the link dropped before the reply. Offline, `send` is queued unless [queue] is
     * false, and other ops are refused ([queueable]).
     */
    fun input(op: String, args: JsonObject, queue: Boolean = true, onFail: (String) -> Unit) {
        val id = nextId.getAndIncrement()
        val line = buildJsonObject {
            put("id", id)
            put("op", op)
            args.forEach { (k, v) -> put(k, v) }
        }.toString()
        val i = Input(id, QueuedInput(op, now(), line), onFail)
        var note: String? = null
        val unsent = synchronized(writeLock) {
            val l = link
            when {
                l != null && _status.value is ConnStatus.Connected && hand(l, i) -> null
                !queueable(op) -> { note = droppedNote(0, ++notSent); null }
                !queue -> i
                else -> {
                    offline.addLast(i)
                    val evicted = if (offline.size > OFFLINE_MAX) offline.removeFirst() else null
                    _queued.value = offline.size
                    // Past its minute it would never go: drop it then, so the banner's count (and its
                    // "sent if it reconnects within a minute") stays true while still offline.
                    scope.launch { delay(OFFLINE_MAX_AGE_MS + 100); expireOffline() }
                    evicted
                }
            }
        }
        unsent?.onFail(NOT_SENT)
        note?.let { _dropped.tryEmit(it) }
    }

    /** Under [writeLock]: puts [i] on [l]'s way out; false when that link is closed. */
    private fun hand(l: Link, i: Input): Boolean =
        l.lines.trySend(i.queued.line).isSuccess.also { if (it) l.unanswered[i.id] = i }

    /** Drops queued inputs older than [OFFLINE_MAX_AGE_MS] and says so. */
    private fun expireOffline() = synchronized(writeLock) { takeTooOld() }.forEach { it.onFail(NOT_SENT) }

    /** Under [writeLock]: removes and returns the queued inputs past their minute. */
    private fun takeTooOld(): List<Input> {
        val keep = replayable(offline.map { it.queued }, now()).first
        val tooOld = offline.filter { it.queued !in keep }
        offline.removeAll(tooOld)
        _queued.value = offline.size
        return tooOld
    }

    /** Under [writeLock], at a hello: sends what is still fresh; returns the rest. */
    private fun flushOffline(l: Link): List<Input> {
        val tooOld = takeTooOld()
        notSent = 0
        while (offline.isNotEmpty() && hand(l, offline.first())) offline.removeFirst()
        _queued.value = offline.size
        return tooOld
    }

    /** Writes [l]'s lines to the helper until the link closes. */
    private suspend fun writeLoop(l: Link, out: OutputStream) {
        try {
            for (line in l.lines) {
                val bytes = (line + "\n").toByteArray()
                runInterruptible {
                    for (at in bytes.indices step WRITE_PIECE) {
                        out.write(bytes, at, minOf(WRITE_PIECE, bytes.size - at))
                        l.aliveAt = now()
                    }
                    out.flush()
                }
                l.aliveAt = now()
            }
        } catch (e: IOException) {
            l.close()  // the read loop ends and reconnects
        }
    }

    /** Whether [l]'s helper answers within [ms], or something still moves on the link (a slow upload ahead of the ping). */
    private suspend fun answers(l: Link, ms: Long): Boolean {
        while (true) {
            try {
                request("ping", timeoutMs = ms)
                return true
            } catch (e: NotConnected) {
                return false
            } catch (e: AgentError) {
                // The ping itself counted as movement when it went out: hence the slack.
                if (now() - l.aliveAt >= ms * 9 / 10) return false
            }
        }
    }

    /**
     * The app came on screen: start if stopped, end a wait between retries, and replace a link that
     * gives no answer in [WAKE_ANSWER_MS]. (After an outage the server's TCP can hold its replies back
     * for 15-35 s while input still arrives.)
     */
    fun wake() {
        start()
        val l = link
        if (_status.value is ConnStatus.Failed) retryNow.trySend(Unit)
        else if (l != null && _status.value is ConnStatus.Connected) scope.launch(Dispatchers.IO) {
            if (!answers(l, WAKE_ANSWER_MS)) {
                retryNow.trySend(Unit)
                l.close()
            }
        }
    }

    private fun failPending(e: Exception) {
        pending.values.forEach { it.completeExceptionally(e) }
        pending.clear()
    }

    private fun hostKeyMismatch(e: Throwable): HostKeyMismatch? =
        generateSequence(e) { t -> t.cause?.takeIf { it !== t } }.take(16).filterIsInstance<HostKeyMismatch>().firstOrNull()

    private fun rootMessage(e: Throwable): String {
        var t: Throwable = e
        while (t.cause != null && t.cause !== t) t = t.cause!!
        return t.message ?: t.javaClass.simpleName
    }
}

fun args(vararg pairs: Pair<String, Any?>): JsonObject = buildJsonObject {
    for ((k, v) in pairs) when (v) {
        null -> {}
        is String -> put(k, v)
        is Int -> put(k, v)
        is Long -> put(k, v)
        is Boolean -> put(k, v)
        is JsonElement -> put(k, v)
        is List<*> -> put(k, kotlinx.serialization.json.JsonArray(v.map { kotlinx.serialization.json.JsonPrimitive(it.toString()) }))
        else -> put(k, v.toString())
    }
}
