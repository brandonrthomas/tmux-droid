package dev.tmuxdroid

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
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
import net.schmizz.sshj.connection.channel.direct.Session
import net.schmizz.sshj.transport.verification.HostKeyVerifier
import android.os.SystemClock
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.Writer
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
const val MIN_HELPER_VERSION = "0.2.0"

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

/**
 * One SSH connection running `tdroid-agent serve`, reconnecting with backoff.
 * Replies are matched to requests by id; everything with an "ev" key goes to [events].
 * Pasted text (`send`) given while disconnected is queued and sent after the next hello if it is at
 * most [OFFLINE_MAX_AGE_MS] old; keys, live typing and wheel notches are never queued ([queueable]).
 * What never went out is reported on [dropped].
 *
 * Each run of the loop owns its SSH client ([Link]) and a generation number: after [stop] (or a
 * newer [start]) an old run, still blocked in a connect or a read, touches nothing shared.
 */
class AgentConnection(
    val server: ServerConfig,
    private val keys: KeyManager,
    private val hostKeys: HostKeyStore,
    private val scope: CoroutineScope,
) {
    private val _status = MutableStateFlow<ConnStatus>(ConnStatus.Idle)
    val status: StateFlow<ConnStatus> = _status
    private val _events = MutableSharedFlow<JsonObject>(extraBufferCapacity = 512)
    val events: SharedFlow<JsonObject> = _events
    private val _queued = MutableStateFlow(0)
    val queued: StateFlow<Int> = _queued
    private val _dropped = MutableSharedFlow<String>(extraBufferCapacity = 16)
    /** A note for each input that never went out ([droppedNote]). */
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
     * Serialises writes, and guards [offline] and its counters. Input checks "connected?" and writes
     * (or queues) under it, and a hello flushes the queue and publishes Connected under it, so new
     * input can neither overtake the flush nor be queued after it and stranded.
     */
    private val writeLock = Any()
    private val offline = ArrayDeque<QueuedInput>()
    /** Queued inputs pushed out by [OFFLINE_MAX] since the last hello (reported with the too-old ones). */
    private var evicted = 0
    /** Key inputs refused while offline since the last hello. */
    private var notSent = 0

    private var job: Job? = null
    /** App off screen: slower keepalives and pings (the helper's idle timeout is 120 s or more). */
    @Volatile private var background = false

    /** One run's SSH client, session and request stream. */
    private class Link(val client: SSHClient) {
        @Volatile var session: Session? = null
        @Volatile var writer: Writer? = null
        fun close() {
            writer = null
            runCatching { session?.close() }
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
        l?.close()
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
            delay(backoff)
            backoff = (backoff * 2).coerceAtMost(30_000L)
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
            val pins = hostKeys.verifier()
            c.addHostKeyVerifier(object : HostKeyVerifier by pins {
                override fun verify(hostname: String, port: Int, key: PublicKey): Boolean =
                    try { pins.verify(hostname, port, key) } catch (e: HostKeyMismatch) { mismatch = e; throw e }
            })
            c.connectTimeout = 10_000
            try {
                c.connect(server.host, server.port)
            } catch (e: Exception) {
                throw mismatch ?: e
            }
            c.connection.keepAlive.keepAliveInterval = keepAliveSeconds()
            c.authPublickey(server.user, keys.keyProvider())
            val s = c.startSession()
            l.session = s
            val cmd = s.exec("exec \"\$HOME/.local/bin/tdroid-agent\" serve")
            l.writer = cmd.outputStream.writer(Charsets.UTF_8)
            synchronized(lock) {
                if (generation != g) return  // stopped meanwhile; finally closes it
                link = l
            }
            val reader = BufferedReader(InputStreamReader(cmd.inputStream, Charsets.UTF_8))
            readLoop(g, l, reader) {
                // Pings keep the agent's idle watchdog fed, and a missed reply means the link
                // is dead: closing this run's client makes its read loop fail and reconnect.
                pinger?.cancel()
                pinger = scope.launch {
                    while (true) {
                        delay(pingEveryMs())
                        try {
                            request("ping", timeoutMs = 10_000)
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            l.close()
                        }
                    }
                }
                onHello()
            }
            val err = cmd.errorStream.bufferedReader().readText().trim()
            if (err.isNotEmpty()) throw AgentError(err.lines().last())
        } finally {
            pinger?.cancel()
            synchronized(lock) { if (link === l) link = null }
            l.close()
        }
    }

    private suspend fun readLoop(g: Int, l: Link, reader: BufferedReader, onHello: () -> Unit) {
        while (currentCoroutineContext().isActive) {
            val line = reader.readLine() ?: break
            if (line.isBlank()) continue
            val obj = try {
                json.parseToJsonElement(line).jsonObject
            } catch (e: Exception) {
                continue
            }
            val ev = obj["ev"]?.jsonPrimitive?.contentOrNull
            if (ev == null) {
                val id = obj["id"]?.jsonPrimitive?.contentOrNull?.toIntOrNull()
                if (id != null) pending.remove(id)?.complete(obj)
                continue
            }
            if (ev == "hello") {
                val hello = json.decodeFromJsonElement(Hello.serializer(), obj)
                // Queued input goes out before anything can see Connected (see [writeLock]).
                val note = synchronized(writeLock) {
                    if (!isCurrent(g)) return
                    val n = flushOffline(l)
                    publish(g, ConnStatus.Connected(hello))
                    n
                }
                note?.let { _dropped.tryEmit(it) }
                onHello()
            }
            if (!isCurrent(g)) return  // stopped while this line was on its way
            _events.emit(obj)
        }
    }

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
            withContext(Dispatchers.IO) { writeTo(l, obj.toString()) }
            // A plain exception, not withTimeout's TimeoutCancellationException: callers that rethrow
            // cancellation (the pinger) would otherwise take a timeout for their own cancellation.
            val reply = withTimeoutOrNull(timeoutMs) { d.await() } ?: throw AgentError("$op: no reply in ${timeoutMs / 1000} s")
            if (reply["ok"]?.jsonPrimitive?.booleanOrNull != true) {
                throw AgentError(reply["error"]?.jsonPrimitive?.contentOrNull ?: "agent error")
            }
            return reply
        } finally {
            pending.remove(id)
        }
    }

    /** Fire-and-forget input; `send` is queued while offline, other ops are refused ([queueable]). Replies are ignored. */
    suspend fun input(op: String, args: JsonObject) {
        val line = buildJsonObject {
            put("id", nextId.getAndIncrement())
            put("op", op)
            args.forEach { (k, v) -> put(k, v) }
        }.toString()
        withContext(Dispatchers.IO) {
            val note = synchronized(writeLock) {
                val l = link
                if (l != null && _status.value is ConnStatus.Connected) {
                    try {
                        writeTo(l, line)
                        return@withContext
                    } catch (e: Exception) {
                        // the link just died: treat as offline
                    }
                }
                if (!queueable(op)) return@synchronized droppedNote(0, ++notSent)
                offline.addLast(QueuedInput(op, SystemClock.elapsedRealtime(), line))
                while (offline.size > OFFLINE_MAX) { offline.removeFirst(); evicted++ }
                _queued.value = offline.size
                // Past its minute it would never go: drop it then, so the banner's count (and its
                // "sent if it reconnects within a minute") stays true while still offline.
                scope.launch { delay(OFFLINE_MAX_AGE_MS + 100); expireOffline() }
                null
            }
            note?.let { _dropped.tryEmit(it) }
        }
    }

    /** Drops queued inputs older than [OFFLINE_MAX_AGE_MS] and says so ([dropped]). */
    private fun expireOffline() {
        val note = synchronized(writeLock) {
            val (keep, tooOld) = replayable(offline.toList(), SystemClock.elapsedRealtime())
            if (tooOld == 0) return
            offline.clear()
            offline.addAll(keep)
            _queued.value = offline.size
            droppedNote(tooOld, 0)
        }
        note?.let { _dropped.tryEmit(it) }
    }

    /** Under [writeLock], at a hello: sends what is still fresh; returns a note about the rest. */
    private fun flushOffline(l: Link): String? {
        val (keep, tooOld) = replayable(offline.toList(), SystemClock.elapsedRealtime())
        val note = droppedNote(tooOld + evicted, 0)
        evicted = 0
        notSent = 0
        offline.clear()
        offline.addAll(keep)
        try {
            // Each is removed once written: if the link dies here, the rest wait for the next hello.
            while (offline.isNotEmpty()) {
                writeTo(l, offline.first().line)
                offline.removeFirst()
            }
        } finally {
            _queued.value = offline.size
        }
        return note
    }

    private fun writeTo(l: Link, line: String) = synchronized(writeLock) {
        val w = l.writer ?: throw NotConnected()
        w.write(line)
        w.write("\n")
        w.flush()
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
