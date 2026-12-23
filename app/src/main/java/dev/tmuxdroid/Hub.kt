package dev.tmuxdroid

import android.app.Application
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.provider.MediaStore
import android.util.Log
import android.webkit.MimeTypeMap
import android.widget.Toast
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineExceptionHandler
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import android.media.ExifInterface
import android.provider.OpenableColumns
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asAndroidBitmap
import androidx.compose.ui.graphics.asImageBitmap
import android.net.Uri
import android.util.Base64
import java.io.ByteArrayOutputStream
import java.io.InputStream
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.builtins.serializer
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.longOrNull

/** A pane on a particular server. Pane ids are only unique per tmux server. */
data class PaneRef(val server: String, val pane: String)

data class SearchHit(val server: String, val result: SearchResult)

/**
 * A file opened from a link in the open thread (helper `file`): [text] for markdown and text, [image]
 * for an image; [kind] is "" while it loads. [path] is the resolved path (the raw link until then).
 */
data class FileShown(val key: Long, val path: String, val kind: String = "", val line: Int? = null,
                     val text: String? = null, val image: ImageBitmap? = null)

/**
 * A tapped file link waiting for the user's choice ([Hub.fileAsk]): [size] is null while the helper is
 * asked; then [view] (null for a file the viewer can't show, or one too big) and [save] (download, and
 * open it in another app if `open`). A link's label hides its target, so nothing is fetched whole or
 * saved unasked.
 */
data class FileAsk(val key: Long, val path: String, val size: Long? = null,
                   val view: (() -> Unit)? = null, val save: ((open: Boolean) -> Unit)? = null)

/** Conversation search across servers; `pending` counts servers still searching. */
data class SearchState(val query: String, val pending: Int, val hits: List<SearchHit>, val errors: List<String> = emptyList())

data class ServerState(
    val config: ServerConfig,
    val status: ConnStatus = ConnStatus.Idle,
    val panes: List<Pane> = emptyList(),
    val queued: Int = 0,
    /** The tmux session the inbox shows for this server (null: all, or a helper without sessions). */
    val session: String? = null,
    /** Every pane on the server, the other sessions' too (`paneIds`); null: [panes] are all of them. */
    val allIds: Set<String>? = null,
)

/**
 * App-wide state: server connections, panes, the open thread, notifications.
 * Lives in [TdroidApp] (not a ViewModel), so [WatchService] can keep connections running
 * while no activity is on screen.
 */
class Hub(private val app: Application) {
    // The handler is the last line of defence: one failing coroutine must not take the app down.
    // Only the exception's class is logged; messages can carry pane text or paths.
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate + CoroutineExceptionHandler { _, e ->
        Log.w("tdroid", "uncaught ${e.javaClass.name}")
        _error.value = "Internal error (${e.javaClass.simpleName})"
    })
    private val prefs = app.getSharedPreferences("tdroid", Context.MODE_PRIVATE)
    private val notifier = Notifier(app)
    /** The UI lock ([MainActivity] enforces it). */
    val lock = AppLock(app, prefs)

    /** Notification tap → MainActivity → here → NavHost opens the thread. */
    val pendingNav = MutableStateFlow<PaneRef?>(null)

    @Volatile private var uiVisible = false
    private val _watching = MutableStateFlow(prefs.getBoolean("watch", false))
    /** Background notifications enabled (WatchService running). */
    val watching: StateFlow<Boolean> = _watching
    private var idleStop: Job? = null
    val keys = KeyManager(app)
    /** Server list and host-key pins, encrypted with the Keystore key ([Vault]). */
    private val store = SecureStore(app)
    val hostKeys = HostKeyStore(app, store)
    /** Encrypted files that couldn't be read at start ("servers", "hostkeys"); the Servers screen says so. */
    val unreadable: StateFlow<List<String>> = store.unreadable

    private val _servers = MutableStateFlow<Map<String, ServerState>>(emptyMap())
    val servers: StateFlow<Map<String, ServerState>> = _servers

    private val _search = MutableStateFlow<SearchState?>(null)
    val search: StateFlow<SearchState?> = _search

    private val _snippets = MutableStateFlow(loadSnippets())
    /** Saved composer texts, newest first. Stored on the phone. */
    val snippets: StateFlow<List<String>> = _snippets

    private val _publicKey = MutableStateFlow<String?>(null)
    val publicKey: StateFlow<String?> = _publicKey

    private val _open = MutableStateFlow<PaneRef?>(null)
    val open: StateFlow<PaneRef?> = _open
    private val _screen = MutableStateFlow<Screen?>(null)
    val screen: StateFlow<Screen?> = _screen
    private val _scrollback = MutableStateFlow(Scrollback())
    /** The open pane's scrollback lines (oldest first, at most SCROLLBACK_MAX). */
    internal val scrollback: StateFlow<Scrollback> = _scrollback
    /** Bumped on each scrollback reset and pane switch ([Scrollback.epoch]). Main thread. */
    private var scrollbackEpoch = 0
    private val _messages = MutableStateFlow<List<Msg>>(emptyList())
    val messages: StateFlow<List<Msg>> = _messages
    /** Messages typed into the open Claude pane while it works, not yet delivered (helper `queued` event). */
    private val _queued = MutableStateFlow<List<String>>(emptyList())
    val queued: StateFlow<List<String>> = _queued
    /** The open pane's model and effort (thinking level), from its session file (helper `session` event). */
    private val _model = MutableStateFlow<Pair<String?, String?>>(null to null)
    val model: StateFlow<Pair<String?, String?>> = _model

    /** Unsent composer text per pane, kept while the app runs (leaving a thread keeps its draft). */
    val drafts = mutableMapOf<PaneRef, String>()
    /** The agent's input-line text a pane's composer took (Send replaces it there), kept with the draft. */
    val adoptedInput = mutableMapOf<PaneRef, String>()
    /** Panes last left in screen view (chat-capable panes open in chat view otherwise), kept while the app runs. */
    val screenView = mutableSetOf<PaneRef>()
    /** Each opened pane as last listed, so one that is gone keeps its title and chat view; kept while the app runs. */
    val lastPane = mutableMapOf<PaneRef, Pane>()
    /** Panes pinned to the top of the inbox (pinKey), in pin order; kept across restarts. */
    private val _pins = MutableStateFlow(prefs.getString("pins", "").orEmpty().split('\n').filter { it.isNotEmpty() })
    val pins: StateFlow<List<String>> = _pins
    /** Pins or unpins; true when it is pinned now. */
    fun togglePin(server: String, pane: String): Boolean {
        val k = pinKey(server, pane)
        val pin = k !in _pins.value
        setPins(if (pin) _pins.value + k else _pins.value - k)
        return pin
    }
    /** Per pane (pinKey): the activity time the user last saw, for the unread marker; kept across restarts. */
    private val _seen = MutableStateFlow(
        prefs.getString("seen", "").orEmpty().split('\n').mapNotNull { l ->
            val k = l.substringBeforeLast('=', ""); l.substringAfterLast('=').toLongOrNull()?.let { if (k.isEmpty()) null else k to it }
        }.toMap())
    val seen: StateFlow<Map<String, Long>> = _seen
    private fun setSeen(m: Map<String, Long>) {
        if (m == _seen.value) return
        _seen.value = m
        prefs.edit().putString("seen", m.entries.joinToString("\n") { "${it.key}=${it.value}" }).apply()
    }
    /**
     * The user has seen [ref] as it is now (opened, left, or watched it update). Only while the UI is on
     * screen and unlocked: activity on the last-open pane while the app is away or behind the lock
     * wasn't seen, and must stay unread.
     */
    private fun markSeen(ref: PaneRef) {
        if (!uiVisible || lock.locked.value) return
        val p = _servers.value[ref.server]?.panes?.firstOrNull { it.id == ref.pane } ?: return
        val k = pinKey(ref.server, ref.pane)
        if ((_seen.value[k] ?: Long.MIN_VALUE) < p.activity) setSeen(_seen.value + (k to p.activity))
    }

    private fun setPins(p: List<String>) {
        _pins.value = p
        prefs.edit().putString("pins", p.joinToString("\n")).apply()
    }
    /** Pinch-zoom factors for chat text and screen text, kept across restarts. */
    private val _chatZoom = MutableStateFlow(prefs.getFloat("chatZoom", 1f))
    val chatZoom: StateFlow<Float> = _chatZoom
    private val _screenZoom = MutableStateFlow(prefs.getFloat("screenZoom", 1f))
    val screenZoom: StateFlow<Float> = _screenZoom
    fun zoomChat(by: Float) { _chatZoom.value = (_chatZoom.value * by).coerceIn(0.6f, 2.5f); prefs.edit().putFloat("chatZoom", _chatZoom.value).apply() }
    fun zoomScreen(by: Float) { _screenZoom.value = (_screenZoom.value * by).coerceIn(0.5f, 3f); prefs.edit().putFloat("screenZoom", _screenZoom.value).apply() }
    private val _hasMore = MutableStateFlow(false)
    val hasMore: StateFlow<Boolean> = _hasMore
    /** The open pane's first `messages` event (initial) came: an empty list then is a chat with nothing in it yet. */
    private val _messagesLoaded = MutableStateFlow(false)
    val messagesLoaded: StateFlow<Boolean> = _messagesLoaded
    private val _error = MutableStateFlow<String?>(null)
    val error: StateFlow<String?> = _error

    private val connections = mutableMapOf<String, AgentConnection>()
    private val watchers = mutableMapOf<String, List<Job>>()
    /** Servers whose helper just said hello: their next `panes` event catches up on missed state changes. */
    private val resync = mutableSetOf<String>()

    init {
        scope.launch(Dispatchers.IO) {
            _publicKey.value = runCatching { keys.publicKey() }.getOrElse { "key error: ${it.message}" }
        }
        // Read on IO, applied on Main, so `connections` is only touched from the main thread.
        scope.launch {
            val configs = withContext(Dispatchers.IO) { loadConfigs().also(hostKeys::lostFor) }
            configs.forEach { applyConfig(it) }
        }
    }

    // ---- config ----

    /** Servers are added on the Servers screen; there are none built in. */
    private fun loadConfigs(): List<ServerConfig> {
        val raw = store.read("servers")
            ?: prefs.getString("servers", null)?.also { old ->
                // Versions before 0.2 kept the list in plain SharedPreferences: move it over.
                store.write("servers", old)
                prefs.edit().remove("servers").apply()
            }
            ?: return emptyList()
        return runCatching { json.decodeFromString(ListSerializer(ServerConfig.serializer()), raw) }
            .getOrDefault(emptyList())
    }

    private fun saveConfigs() {
        val list = _servers.value.values.map { it.config }
        store.write("servers", json.encodeToString(ListSerializer(ServerConfig.serializer()), list))
    }

    /** Adds a server; false if one with that name exists. */
    fun addServer(cfg: ServerConfig): Boolean {
        if (cfg.name in _servers.value) return false
        applyConfig(cfg)
        saveConfigs()
        return true
    }

    fun removeServer(name: String) {
        connections.remove(name)?.stop()
        watchers.remove(name)?.forEach { it.cancel() }
        _servers.update { it - name }
        if (_open.value?.server == name) _open.value = null
        rekeyPaneMarks(name, null)
        saveConfigs()
    }

    fun updateServer(old: String, cfg: ServerConfig) {
        connections.remove(old)?.stop()
        watchers.remove(old)?.forEach { it.cancel() }
        _servers.update { (it - old) }
        if (cfg.name != old) rekeyPaneMarks(old, cfg.name)
        applyConfig(cfg)
        saveConfigs()
    }

    /** Pins and seen-times of server [old] move to [new] (a rename), or go ([new] null: deleted). */
    private fun rekeyPaneMarks(old: String, new: String?) {
        _pins.value.mapNotNull { rekeyServer(it, old, new) }.let { if (it != _pins.value) setPins(it) }
        setSeen(_seen.value.entries.mapNotNull { (k, v) -> rekeyServer(k, old, new)?.let { it to v } }.toMap())
        val session = prefs.getString(sessionPref(old), null)
        prefs.edit().remove(sessionPref(old)).apply {
            if (new != null && session != null) putString(sessionPref(new), session)
        }.apply()
    }

    private fun applyConfig(cfg: ServerConfig) {
        _servers.update { it + (cfg.name to ServerState(cfg)) }
        if (!cfg.enabled) return
        val conn = AgentConnection(cfg, keys::keyProvider, hostKeys.verifier(), scope)
        conn.setBackground(!uiVisible)
        connections[cfg.name] = conn
        watchers[cfg.name] = listOf(
            scope.launch { conn.status.collect { st -> patch(cfg.name) { it.copy(status = st) }; onStatus(cfg.name, st) } },
            scope.launch { conn.queued.collect { q -> patch(cfg.name) { it.copy(queued = q) } } },
            scope.launch { conn.dropped.collect { note -> _error.value = "${cfg.name}: $note" } },
            // One collector per connection keeps its events in order. The JSON is decoded here, off
            // the main thread; state is applied on it. A malformed event is reported, not fatal.
            scope.launch(Dispatchers.Default, start = CoroutineStart.UNDISPATCHED) {
                conn.events.collect { ev ->
                    val decoded = runCatching { decode(cfg.name, ev) }
                    withContext(Dispatchers.Main.immediate) {
                        decoded.mapCatching { onEvent(cfg.name, ev, it) }.onFailure { badEvent(cfg.name, ev) }
                    }
                }
            },
        )
        // A process started at boot with notifications off has nothing to connect for.
        if (uiVisible || _watching.value) conn.start()
    }

    private fun patch(server: String, f: (ServerState) -> ServerState) =
        _servers.update { m -> m[server]?.let { m + (server to f(it)) } ?: m }

    fun reconnect(server: String) {
        connections[server]?.let { it.stop(); it.start() }
    }

    // ---- conversation search / pane actions ----

    /** Numbers searches, so a reply to an older (or cleared) search is dropped. Main thread. */
    private var searchGen = 0

    fun searchConversations(query: String) {
        val gen = ++searchGen
        val live = connections.filter { _servers.value[it.key]?.status is ConnStatus.Connected }
        _search.value = SearchState(query, live.size, emptyList())
        for ((name, conn) in live) scope.launch {
            val hits = runCatching { conn.request("search", args("query" to query), timeoutMs = 60_000) }
                .mapCatching { reply -> decodeList(SearchResult.serializer(), reply["results"]).map { SearchHit(name, it) } }
            if (gen != searchGen) return@launch
            _search.update { st ->
                if (st == null) return@update null
                val pending = (st.pending - 1).coerceAtLeast(0)
                hits.fold(
                    onSuccess = { st.copy(pending = pending, hits = mergeHits(st.hits, it)) },
                    onFailure = { st.copy(pending = pending, errors = st.errors + "$name: ${it.message}") },
                )
            }
        }
    }

    fun clearSearch() {
        searchGen++
        _search.value = null
    }

    suspend fun newWindow(server: String, cwd: String, cmd: String, name: String): PaneRef {
        val r = conn(server).request("new-window", args(
            "cwd" to cwd.ifBlank { null }, "cmd" to cmd.ifBlank { null }, "name" to name.ifBlank { null }))
        return PaneRef(server, paneOf(r))
    }

    suspend fun renameWindow(ref: PaneRef, name: String) {
        conn(ref.server).request("rename-window", args("pane" to ref.pane, "name" to name))
    }

    suspend fun killPane(ref: PaneRef) {
        conn(ref.server).request("kill-pane", args("pane" to ref.pane))
    }

    private fun conn(server: String) = connections[server] ?: throw AgentError("$server is not connected")

    private fun paneOf(reply: JsonObject): String =
        reply["pane"]?.jsonPrimitive?.contentOrNull ?: throw AgentError("the helper's reply has no pane")

    /** Splits [ref]'s pane; `cwd` null keeps the pane's own directory (the helper's default). */
    suspend fun splitPane(ref: PaneRef, direction: String, cwd: String?, cmd: String): PaneRef {
        val r = conn(ref.server).request("split-pane", args(
            "pane" to ref.pane, "direction" to direction, "cwd" to cwd, "cmd" to cmd.ifBlank { null }))
        return PaneRef(ref.server, paneOf(r))
    }

    /** Subdirectories of `path` on [server] (`~` is expanded there). */
    suspend fun listDirs(server: String, path: String, hidden: Boolean): DirListing {
        val r = conn(server).request("list-dirs", args("path" to path, "hidden" to hidden))
        return json.decodeFromJsonElement(DirListing.serializer(), r)
    }

    /** Creates folder [name] inside [parent] on [server] (helper `make-dir`) and returns its path. */
    suspend fun makeDir(server: String, parent: String, name: String): String {
        val r = conn(server).request("make-dir", args("path" to parent, "name" to name))
        return r["path"]?.jsonPrimitive?.contentOrNull ?: throw AgentError("make-dir: no path in reply")
    }

    // ---- snippets ----

    // ---- key row ----

    private val _customKeys = MutableStateFlow(runCatching {
        json.decodeFromString(ListSerializer(KeyButton.serializer()), prefs.getString("customKeys", null) ?: "[]")
    }.getOrDefault(emptyList()))
    val customKeys: StateFlow<List<KeyButton>> = _customKeys
    private val _keyRow = MutableStateFlow(
        prefs.getString("keyRow", null)?.let { raw ->
            runCatching { json.decodeFromString(ListSerializer(String.serializer()), raw) }.getOrNull()
        }?.let { cleanKeyRow(it, keyCatalog(_customKeys.value).keys) }?.let(::withShiftOnce)?.let(::withNewDefault) ?: DEFAULT_KEY_ROW)

    /** A saved row still equal to the old default (never arranged) takes the new default ([migrateKeyRow]). */
    private fun withNewDefault(row: List<String>): List<String> = migrateKeyRow(row).also {
        if (it != row) prefs.edit().putString("keyRow", json.encodeToString(ListSerializer(String.serializer()), it)).apply()
    }

    /** Shift joined the default row later: put it after Alt in a saved row, once (so hiding it sticks). */
    private fun withShiftOnce(row: List<String>): List<String> {
        if (prefs.getBoolean("keyRowShiftAdded", false)) return row
        prefs.edit().putBoolean("keyRowShiftAdded", true).apply()
        if ("s:shift" in row) return row
        val at = row.indexOf("s:alt").let { if (it < 0) row.size else it + 1 }
        return row.toMutableList().apply { add(at, "s:shift") }.also {
            prefs.edit().putString("keyRow", json.encodeToString(ListSerializer(String.serializer()), it)).apply()
        }
    }
    /** The thread's key row: button ids in order (see KeyButton). */
    val keyRow: StateFlow<List<String>> = _keyRow

    fun setKeyRow(row: List<String>) {
        _keyRow.value = cleanKeyRow(row, keyCatalog(_customKeys.value).keys)
        prefs.edit().putString("keyRow", json.encodeToString(ListSerializer(String.serializer()), _keyRow.value)).apply()
    }

    /** Adds the user's own button at the end of the row. */
    fun addCustomKey(label: String, keys: List<String>, text: String?, latch: Boolean = false) {
        val b = KeyButton("c:${System.currentTimeMillis()}", label.trim(), keys, text?.takeIf { it.isNotEmpty() }, latch && text == null)
        saveCustomKeys(_customKeys.value + b)
        setKeyRow(_keyRow.value + b.id)
    }

    fun removeCustomKey(id: String) {
        saveCustomKeys(_customKeys.value.filter { it.id != id })
        setKeyRow(_keyRow.value - id)
    }

    private fun saveCustomKeys(list: List<KeyButton>) {
        _customKeys.value = list
        prefs.edit().putString("customKeys", json.encodeToString(ListSerializer(KeyButton.serializer()), list)).apply()
    }

    private fun loadSnippets(): List<String> {
        val raw = prefs.getString("snippets", null)
            ?: return listOf("continue", "yes, go ahead", "run the tests", "/compact", "/clear")
        return runCatching { json.decodeFromString(ListSerializer(String.serializer()), raw) }.getOrDefault(emptyList())
    }

    private fun saveSnippets(list: List<String>) {
        _snippets.value = list
        prefs.edit().putString("snippets", json.encodeToString(ListSerializer(String.serializer()), list)).apply()
    }

    fun addSnippet(text: String) {
        val t = text.trim()
        if (t.isNotEmpty()) saveSnippets(listOf(t) + _snippets.value.filter { it != t })
    }

    fun removeSnippet(text: String) = saveSnippets(_snippets.value.filter { it != text })

    // ---- events ----

    private fun onStatus(server: String, st: ConnStatus) {
        if (st is ConnStatus.Connected) { sendMode(server); applySession(server, st.hello) }
    }

    // ---- tmux sessions ----

    /** Servers waiting for the user to pick a tmux session (first start, or the chosen one is gone). */
    private val _needsSession = MutableStateFlow<List<String>>(emptyList())
    val needsSession: StateFlow<List<String>> = _needsSession

    private fun sessionPref(server: String) = "tmuxSession:$server"
    private fun noAskPref(server: String) = "tmuxSessionNoAsk:$server"

    /** Servers the app itself is asking about (not the user, through the server's pill). Main thread. */
    private val autoAsked = mutableSetOf<String>()
    fun askedByApp(server: String) = server in autoAsked

    /** Asks on connect, unless the user said not to for this server. */
    private fun autoAsk(server: String) {
        if (prefs.getBoolean(noAskPref(server), false)) return
        autoAsked += server
        askSession(server)
    }

    /** On connect: tell the helper which session to work on, or ask the user if none was chosen yet. */
    private fun applySession(server: String, hello: Hello) {
        if ("session" !in hello.ops) return  // an older helper: every session's panes
        val chosen = prefs.getString(sessionPref(server), null)
        if (chosen == null) return autoAsk(server)
        scope.launch {
            runCatching { conn(server).request("session", args("session" to chosen)) }
                .onFailure { autoAsk(server) }  // gone: ask again
        }
    }

    suspend fun listSessions(server: String): List<TmuxSession> {
        val r = conn(server).request("sessions")
        return (r["sessions"] as? JsonArray)?.let { decodeList(TmuxSession.serializer(), it) }.orEmpty()
    }

    /** Show only [name]'s panes for [server] from now on (kept across restarts). */
    suspend fun chooseSession(server: String, name: String) {
        conn(server).request("session", args("session" to name))
        prefs.edit().putString(sessionPref(server), name).remove(noAskPref(server)).apply()
        skipSessionPick(server)
    }

    suspend fun createSession(server: String, name: String) {
        conn(server).request("new-session", args("name" to name.trim()))
        chooseSession(server, name.trim())
    }

    /** Closes the question. [forGood]: no asking on connect any more, until a session is chosen (the server's pill asks). */
    fun skipSessionPick(server: String, forGood: Boolean = false) {
        if (forGood) prefs.edit().putBoolean(noAskPref(server), true).apply()
        autoAsked -= server
        _needsSession.update { it - server }
    }

    fun askSession(server: String) = _needsSession.update { if (server in it) it else it + server }

    /** The heavy part of an event, decoded off the main thread by [decode]. */
    private sealed interface Decoded {
        data class Panes(val panes: List<Pane>, val session: String? = null, val allIds: Set<String>? = null) : Decoded
        data class Scr(val screen: Screen) : Decoded
        data class Messages(val msgs: List<Msg>) : Decoded
    }

    private fun isOpen(server: String, ev: JsonObject) =
        _open.value == PaneRef(server, ev["pane"]?.jsonPrimitive?.contentOrNull ?: "")

    /** Any thread. Null for events with nothing heavy to decode, or for a pane that isn't open. */
    private fun decode(server: String, ev: JsonObject): Decoded? = when (ev["ev"]?.jsonPrimitive?.contentOrNull) {
        "panes" -> (ev["panes"] as? JsonArray)?.let {
            // A pane of a window linked into two sessions is listed twice by helpers before 0.4.0.
            Decoded.Panes(decodeList(Pane.serializer(), it).distinctBy { p -> p.id }, ev["session"]?.jsonPrimitive?.contentOrNull,
                (ev["paneIds"] as? JsonArray)?.mapNotNull { id -> id.jsonPrimitive.contentOrNull }?.toSet())
        }
        "screen" -> if (isOpen(server, ev)) Decoded.Scr(json.decodeFromJsonElement(Screen.serializer(), ev)) else null
        "messages" -> if (isOpen(server, ev)) (ev["messages"] as? JsonArray)?.let { Decoded.Messages(decodeList(Msg.serializer(), it)) } else null
        else -> null
    }

    private fun badEvent(server: String, ev: JsonObject) {
        val name = runCatching { ev["ev"]?.jsonPrimitive?.contentOrNull }.getOrNull()?.take(24) ?: "?"
        _error.value = "$server sent a \"$name\" event the app can't read"
    }

    private fun onEvent(server: String, ev: JsonObject, decoded: Decoded?) {
        lastEventAt[server] = android.os.SystemClock.elapsedRealtime()
        when (ev["ev"]?.jsonPrimitive?.contentOrNull) {
            "hello" -> resync += server
            "panes" -> {
                val d = decoded as? Decoded.Panes ?: return
                val panes = d.panes
                val old = _servers.value[server]?.panes.orEmpty()
                val before = old.mapNotNull { p -> p.claude?.let { p.id to it.state } }.toMap()
                patch(server) { it.copy(panes = panes, session = d.session, allIds = d.allIds) }
                // The open agent started another conversation (/clear, /new) or has none yet: its old
                // messages go. The helper sends the panes list before the new file's messages.
                _open.value?.takeIf { it.server == server }?.let { ref ->
                    val was = old.firstOrNull { it.id == ref.pane }?.claude ?: return@let
                    val now = panes.firstOrNull { it.id == ref.pane }?.claude ?: return@let
                    if (now.sessionId != was.sessionId) {
                        _messages.value = emptyList()
                        _hasMore.value = false
                        _messagesLoaded.value = false
                        _model.value = null to null
                        // Opened again, the helper reads the new file from the start: it sends nothing
                        // when the agent goes back to a file it was already following (/resume after /clear).
                        // Not in the background, where `open` would zoom the user's tmux window: coming back opens it.
                        if (uiVisible) paneRequest(server, "open", ref.pane)
                    }
                }
                // One session shown: prune against every pane on the server, so other sessions' pins stay.
                val alive = d.allIds ?: panes.map { it.id }.toSet()
                prunePins(_pins.value, server, alive).let { if (it != _pins.value) setPins(it) }
                setSeen(reconcileSeen(_seen.value, server, panes.associate { it.id to it.activity }, alive))
                _open.value?.let { if (it.server == server) markSeen(it) }
                // A (re)started helper sends no `state` for changes made while the link was down, so
                // compare with what we knew. Only here: within a connection, `state` events are the
                // source (a later panes event repeats the same change and would alert twice).
                if (resync.remove(server)) {
                    val noPrompt = JsonObject(emptyMap())
                    for (p in panes) {
                        val now = p.claude?.state ?: continue
                        val was = before[p.id] ?: continue  // new pane: nothing to compare
                        if (now != was) maybeNotify(server, p.id, now, was, noPrompt)
                    }
                }
            }
            "activity" -> {
                val id = ev["pane"]?.jsonPrimitive?.contentOrNull ?: return
                val t = ev["activity"]?.jsonPrimitive?.longOrNull ?: return
                val live = ev["live"]?.jsonPrimitive?.booleanOrNull ?: false
                patch(server) { s -> s.copy(panes = s.panes.map { if (it.id == id) it.copy(activity = t, live = live) else it }) }
                if (_open.value == PaneRef(server, id)) markSeen(PaneRef(server, id))  // being watched
            }
            "state" -> {
                val id = ev["pane"]?.jsonPrimitive?.contentOrNull ?: return
                val state = ev["state"]?.jsonPrimitive?.contentOrNull ?: return
                patch(server) { s ->
                    s.copy(panes = s.panes.map { p ->
                        if (p.id == id && p.claude != null) p.copy(claude = p.claude.copy(state = state)) else p
                    })
                }
                maybeNotify(server, id, state, ev["prev"]?.jsonPrimitive?.contentOrNull, ev)
            }
            "screen" -> {
                val scr = (decoded as? Decoded.Scr)?.screen ?: return
                if (_open.value == PaneRef(server, scr.pane)) {
                    lastViewUpdate = android.os.SystemClock.elapsedRealtime()
                    _screen.value = scr
                    when {
                        scr.historyReset -> _scrollback.value = scrollbackReset(scr.history, ++scrollbackEpoch)
                        scr.historyAppend != null -> _scrollback.update { scrollbackAppend(it, scr.historyAppend) }
                    }
                }
            }
            "messages" -> {
                if (!isOpen(server, ev)) return
                lastViewUpdate = android.os.SystemClock.elapsedRealtime()
                val msgs = (decoded as? Decoded.Messages)?.msgs ?: return
                val initial = ev["initial"]?.jsonPrimitive?.booleanOrNull == true
                if (initial) {
                    _messages.value = upsert(emptyList(), msgs)  // also drops repeated uuids
                    // Helpers before 0.2.0 don't send `more`: assume there is older history.
                    _hasMore.value = ev["more"]?.jsonPrimitive?.booleanOrNull ?: true
                    _messagesLoaded.value = true
                } else {
                    _messages.update { upsert(it, msgs) }
                }
            }
            "session" -> {
                val pane = ev["pane"]?.jsonPrimitive?.contentOrNull
                if (_open.value != PaneRef(server, pane ?: "")) return
                _model.value = ev["model"]?.jsonPrimitive?.contentOrNull to ev["effort"]?.jsonPrimitive?.contentOrNull
            }
            "queued" -> {
                if (!isOpen(server, ev)) return
                _queued.value = decodeList(String.serializer(), ev["messages"])
            }
            "error" -> _error.value = ev["error"]?.jsonPrimitive?.contentOrNull
        }
    }

    // ---- actions ----

    fun openPane(ref: PaneRef) {
        notifier.cancel(ref)
        markSeen(ref)
        val prev = _open.value
        if (prev == ref) return
        _open.value = ref
        lastViewUpdate = android.os.SystemClock.elapsedRealtime()
        _files.value = emptyList()
        _fileAsk.value = null
        _error.value = null  // a note about the last thread ("key input not sent") isn't about this one
        _screen.value = null
        _scrollback.value = Scrollback(++scrollbackEpoch)
        _messages.value = emptyList()
        _queued.value = emptyList()
        _model.value = null to null
        _hasMore.value = false
        _messagesLoaded.value = false
        if (prev != null && prev.server != ref.server) paneRequest(prev.server, "close", prev.pane)
        paneRequest(ref.server, "open", ref.pane) { _error.value = "open: ${it.message}" }
    }

    /** Closes [ref] if it is still the open pane. Going thread → thread, the old screen is disposed
     *  after the new one has opened its pane; that one must stay open. */
    fun closePane(ref: PaneRef) {
        markSeen(ref)
        releaseImages(ref)
        if (_open.value != ref) return
        _open.value = null
        paneRequest(ref.server, "close", ref.pane)
    }

    // `open`/`close` to one server go out in the order they were made: each is its own coroutine, and
    // without the lock a fast back-and-open could reach the helper as open-then-close. Main thread.
    private val paneLocks = mutableMapOf<String, Mutex>()

    private fun paneRequest(server: String, op: String, pane: String, onFailure: (Throwable) -> Unit = {}) {
        val lock = paneLocks.getOrPut(server) { Mutex() }
        // Mutex is fair, and Main.immediate runs up to withLock at once, so call order is lock order.
        scope.launch {
            lock.withLock { runCatching { connections[server]?.request(op, args("pane" to pane)) }.onFailure(onFailure) }
        }
    }

    // Input must reach the pane in the order it was given (live typing sends one call per key). Each
    // call is its own coroutine, so they queue on a fair (FIFO) mutex instead of racing to the socket.
    // One per server: a server whose link is slow or busy (an upload chunk on the wire) never holds up
    // typing to another. Main thread.
    private val inputLocks = mutableMapOf<String, Mutex>()
    private fun inputLock(server: String) = inputLocks.getOrPut(server) { Mutex() }

    // Input goes to the pane of the screen it was typed on ([ref]), never to whatever `_open` is now.
    private fun input(ref: PaneRef, op: String, args: JsonObject, onFail: (String) -> Unit = ::inputFailed) {
        val order = inputLock(ref.server)
        scope.launch { order.withLock { connections[ref.server]?.input(op, args, onFail = onFail) ?: onFail(NOT_SENT) } }
    }

    private fun inputFailed(error: String) {
        _error.value = inputError("Input", error)
    }

    /** What a failed `send` of [text] does: the text goes back to its thread's composer, or its draft when that thread is closed. */
    private fun giveBack(ref: PaneRef, text: String): (String) -> Unit = { error ->
        scope.launch {
            val note = inputError("Message", error)
            if (_open.value != ref) {
                drafts[ref] = listOfNotNull(drafts[ref]?.ifBlank { null }, text).joinToString("\n")
                _error.value = "$note. It is back in its thread's draft."
            }
            _sendFailed.tryEmit(SendFailed(ref, text, note))
        }
    }

    /** [replace]: the helper empties the agent's input line first (it holds the message the composer took from it). */
    fun send(ref: PaneRef, text: String, replace: Boolean = false, shownPrompt: String? = null) {
        val watch = watchSend(ref)
        val failed = if (text.isEmpty()) ::inputFailed else giveBack(ref, text)
        input(ref, "send", args("pane" to ref.pane, "text" to text, "enter" to true, "replace" to replace, "prompt" to shownPrompt)) {
            watch.cancel()  // nothing will come: its reload would hide why
            failed(it)
        }
    }

    /** A message the helper refused or couldn't deliver, so the composer can take [text] back. */
    data class SendFailed(val ref: PaneRef, val text: String, val error: String)
    private val _sendFailed = MutableSharedFlow<SendFailed>(extraBufferCapacity = 16)
    val sendFailed: SharedFlow<SendFailed> = _sendFailed

    /** One tap on the card of [prompt]: exactly one of [option] / [apply] (indexes into its lists) or [effort] ("Left" / "Right"). */
    fun pick(ref: PaneRef, prompt: Prompt, option: Int? = null, apply: Int? = null, effort: String? = null) {
        val hello = (_servers.value[ref.server]?.status as? ConnStatus.Connected)?.hello
            ?: return inputFailed(NOT_SENT)  // never queued: the menu may be gone by then
        if ("pick" in hello.ops && prompt.id.isNotEmpty()) return input(ref, "pick",
            args("pane" to ref.pane, "prompt" to prompt.id, "option" to option, "apply" to apply, "effort" to effort))
        // tmux types the key "10" as 1, then 0, and the 1 answers option 1.
        if (option != null && prompt.options[option].let { it.keys.isEmpty() && it.key.toIntOrNull() in 10..99 })
            return inputFailed("options past 9 need a newer helper on ${ref.server}, or the arrow keys")
        val keys = option?.let { promptKeys(prompt.options[it]) } ?: apply?.let { promptKeys(prompt.apply[it]) } ?: listOfNotNull(effort)
        keys(ref, *keys.toTypedArray())
    }

    /** When the open pane's last screen or messages event came (elapsedRealtime); per server, any event. */
    private var lastViewUpdate = 0L
    private val lastEventAt = mutableMapOf<String, Long>()

    /**
     * A message sent to the open pane is normally followed by a screen event within a second (the
     * pane echoes it). Sometimes nothing came until the thread was left and opened again (cause not
     * found yet, 2026-12-20): after 4 s without one, reload the view the way reopening does, and say
     * so with what the link looked like, so a repeat can be traced.
     */
    private fun watchSend(ref: PaneRef): Job {
        val sent = android.os.SystemClock.elapsedRealtime()
        return scope.launch {
            delay(4_000)
            // Offline, a send is queued and nothing can come: reloading would only blank the last view.
            if (_open.value != ref || lastViewUpdate >= sent || !uiVisible ||
                _servers.value[ref.server]?.status !is ConnStatus.Connected) return@launch
            val st = _servers.value[ref.server]?.status
            val quiet = lastEventAt[ref.server]?.let { (android.os.SystemClock.elapsedRealtime() - it) / 1000 }
            _open.value = null
            openPane(ref)  // clears the error line: the note goes after
            sendMode(ref.server)  // a helper left in background mode would send this one view and stop again
            _error.value = "No update 4 s after sending, so the view was reloaded (link: ${st?.javaClass?.simpleName ?: "none"}, " +
                "last event from ${ref.server} ${quiet?.let { "${it}s ago" } ?: "never"})"
        }
    }

    fun keys(ref: PaneRef, vararg names: String) =
        input(ref, "keys", args("pane" to ref.pane, "keys" to names.toList()))

    /**
     * A file waiting to go with the next message to a Claude pane: uploaded at once, pasted on Send.
     * [name] and [image] are filled in once the provider has been asked (off the main thread).
     */
    data class Attachment(val key: Long, val uri: Uri, val thumb: androidx.compose.ui.graphics.ImageBitmap? = null,
                          val path: String? = null, val error: String? = null,
                          val name: String = "", val image: Boolean = false)
    private val _attachments = MutableStateFlow<Map<PaneRef, List<Attachment>>>(emptyMap())
    val attachments: StateFlow<Map<PaneRef, List<Attachment>>> = _attachments
    /** Running upload per attachment key, cancelled when its attachment is removed. Main thread. */
    private val uploadJobs = mutableMapOf<Long, Job>()

    private fun updateAttachment(ref: PaneRef, key: Long, f: (Attachment) -> Attachment) =
        _attachments.update { m -> m + (ref to m[ref].orEmpty().map { if (it.key == key) f(it) else it }) }

    /** Queue a file for [ref]'s next message: thumbnail and upload start now (uploads to one server go one at a time). */
    fun attach(ref: PaneRef, uri: Uri) {
        val key = System.nanoTime()
        _attachments.update { m -> m + (ref to m[ref].orEmpty() + Attachment(key, uri)) }
        uploadJobs[key] = scope.launch {
            val f = withContext(Dispatchers.IO) { pickedFile(uri) }
            updateAttachment(ref, key) { it.copy(name = f.name, image = f.image) }
            if (f.image) {
                val thumb = withContext(Dispatchers.IO) { runCatching { thumbnail(uri) }.getOrNull() }
                updateAttachment(ref, key) { it.copy(thumb = thumb) }
            }
            runAttachmentUpload(ref, key, uri, f)
        }
    }

    /** Uploads a failed attachment again (a tap on it in the tray). */
    fun retryAttachment(ref: PaneRef, key: Long) {
        val a = _attachments.value[ref]?.firstOrNull { it.key == key && it.error != null } ?: return
        updateAttachment(ref, key) { it.copy(error = null) }
        uploadJobs[key] = scope.launch {
            runAttachmentUpload(ref, key, a.uri, withContext(Dispatchers.IO) { pickedFile(a.uri) })
        }
    }

    private suspend fun runAttachmentUpload(ref: PaneRef, key: Long, uri: Uri, f: PickedFile) {
        try {
            val p = upload(ref.server, uri, f)
            updateAttachment(ref, key) { it.copy(path = p) }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            updateAttachment(ref, key) { it.copy(error = e.message ?: "upload failed") }
        } finally {
            if (uploadJobs[key] === currentCoroutineContext()[Job]) uploadJobs.remove(key)
        }
    }

    fun detach(ref: PaneRef, key: Long) {
        uploadJobs.remove(key)?.cancel()
        _attachments.update { m -> m + (ref to m[ref].orEmpty().filter { it.key != key }) }
    }

    private val _draftAdds = MutableStateFlow<Map<PaneRef, List<String>>>(emptyMap())
    /** Upload paths waiting to be added to a pane's draft (non-Claude panes); the thread screen takes them. */
    val draftAdds: StateFlow<Map<PaneRef, List<String>>> = _draftAdds
    /** The paths waiting for [ref]'s draft, removed from [draftAdds]. Main thread. */
    fun takeDraftAdds(ref: PaneRef): List<String> {
        val adds = _draftAdds.value[ref].orEmpty()
        if (adds.isNotEmpty()) _draftAdds.update { it - ref }
        return adds
    }
    private val _uploadNotes = MutableStateFlow<Map<PaneRef, String>>(emptyMap())
    /** Per pane: the state of its non-Claude uploads ("Uploading…", or why one failed). */
    val uploadNotes: StateFlow<Map<PaneRef, String>> = _uploadNotes
    fun clearUploadNote(ref: PaneRef) = _uploadNotes.update { it - ref }

    /**
     * For a pane that isn't Claude: uploads [uris] one by one and adds each path to [ref]'s draft. Runs in
     * the Hub's scope, so it carries on across a rotation or leaving the thread; the paths wait in
     * [draftAdds] until the thread screen takes them. Stops at the first failure.
     */
    fun uploadToDraft(ref: PaneRef, uris: List<Uri>) {
        if (uris.isEmpty()) return
        scope.launch {
            _uploadNotes.update { it + (ref to if (uris.size == 1) "Uploading…" else "Uploading ${uris.size} files…") }
            for (uri in uris) {
                try {
                    val path = upload(ref.server, uri, withContext(Dispatchers.IO) { pickedFile(uri) })
                    _draftAdds.update { it + (ref to it[ref].orEmpty() + path) }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    _uploadNotes.update { it + (ref to "Upload failed: ${e.message ?: "error"} (tap to hide)") }
                    return@launch
                }
            }
            _uploadNotes.update { it - ref }
        }
    }

    /**
     * Sends [text] with [ref]'s queued files: each path is pasted on its own (Claude and Codex turn an
     * image path pasted alone into "[Image #N]", agy into an attachment, within ~50 ms), then, after a pause, the text and Enter.
     * Sends nothing, keeping the tray, and returns the reason while an upload runs or failed, while the
     * pane no longer runs one of them (the paths would land in a shell), or while the server is offline (queued
     * pastes would replay without the pause). Null when sent.
     */
    fun sendWithImages(ref: PaneRef, text: String, replace: Boolean = false, shownPrompt: String? = null): String? {
        val atts = _attachments.value[ref].orEmpty()
        if (atts.any { it.path == null && it.error == null }) return "An attachment is still uploading. Send again in a moment."
        if (atts.any { it.error != null }) return "An attachment failed: remove the failed attachment (✕) or tap it to retry."
        val st = _servers.value[ref.server]
        val agent = st?.panes?.firstOrNull { it.id == ref.pane }?.claude
        if (agent?.takesImages != true) {
            return "This pane isn't running Claude, Codex or Antigravity now, so the attachments weren't pasted. Remove them with ✕."
        }
        // agy stages the files ("1 media attached") and ignores Enter with no text: they would go out
        // later, with whatever is sent next.
        if (agent.harness == "agy" && text.isBlank()) return "Antigravity sends files only with a message: type one, then Send."
        val c = connections[ref.server]
        if (c == null || st.status !is ConnStatus.Connected) return "Not connected to ${ref.server}: nothing was sent."
        // An image path pasted on its own becomes "[Image #N]"; any other file's path stays text, so it
        // gets a space after it to keep it apart from what follows (Claude can read the file there).
        val paths = atts.mapNotNull { a -> a.path?.let { a to if (a.image) it else "$it " } }
        _attachments.update { it - ref }
        val order = inputLock(ref.server)
        scope.launch {
            order.withLock {
                for ((i, ap) in paths.withIndex()) {
                    val (a, p) = ap
                    c.input("send", args("pane" to ref.pane, "text" to p, "enter" to false,
                        "replace" to (replace && i == 0), "prompt" to shownPrompt), queue = false) {
                        _attachments.update { m -> m + (ref to m[ref].orEmpty() + a) }
                        _error.value = inputError("Attachment", it)
                    }
                }
                if (paths.isNotEmpty()) delay(300)
                // An empty text is a bare Enter, as a `send` so that [shownPrompt] guards it too.
                c.input("send", args("pane" to ref.pane, "text" to text, "enter" to true, "replace" to (replace && paths.isEmpty()),
                    "prompt" to shownPrompt), queue = false, onFail = if (text.isEmpty()) ::inputFailed else giveBack(ref, text))
            }
        }
        return null
    }

    /**
     * Decodes an image with its long side at most [limit] px: sampled by a power of 2 while that keeps
     * the long side ≥ [limit] (cheap, less memory), then scaled down to [limit] exactly, then turned
     * upright by its EXIF orientation. [open] is called three times (orientation, bounds, pixels); it
     * streams, so the file is never held in memory whole. Null when the phone can't decode it.
     */
    private fun decodeBounded(limit: Int, open: () -> InputStream?): Bitmap? {
        val orientation = exifOrientation(open)
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        open()?.use { BitmapFactory.decodeStream(it, null, bounds) }
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null
        val opts = BitmapFactory.Options().apply { inSampleSize = sampleSize(bounds.outWidth, bounds.outHeight, limit) }
        val bmp = open()?.use { BitmapFactory.decodeStream(it, null, opts) } ?: return null
        val (w, h) = fitWithin(bmp.width, bmp.height, limit)
        val sized = if (w == bmp.width && h == bmp.height) bmp
            else Bitmap.createScaledBitmap(bmp, w, h, true).also { if (it !== bmp) bmp.recycle() }
        return upright(sized, orientation)
    }

    /** The image's EXIF orientation (1 = upright); 1 when it has none or it can't be read. */
    private fun exifOrientation(open: () -> InputStream?): Int = runCatching {
        open()?.use { ExifInterface(it).getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL) }
    }.getOrNull() ?: ExifInterface.ORIENTATION_NORMAL

    /** [bmp] turned as EXIF [orientation] says ([exifTransform]); the same bitmap when it is upright. */
    private fun upright(bmp: Bitmap, orientation: Int): Bitmap {
        val (degrees, mirror) = exifTransform(orientation)
        if (degrees == 0 && !mirror) return bmp
        val m = Matrix().apply { setRotate(degrees.toFloat()); if (mirror) postScale(-1f, 1f) }
        return Bitmap.createBitmap(bmp, 0, 0, bmp.width, bmp.height, m, true).also { if (it !== bmp) bmp.recycle() }
    }

    private fun thumbnail(uri: Uri): ImageBitmap? =
        decodeBounded(256) { app.contentResolver.openInputStream(uri) }?.asImageBitmap()

    /** Decoded transcript images, up to 64 MB of pixels; emptied when memory is short ([trimMemory]). */
    private val imageCache = object : android.util.LruCache<String, ImageBitmap>(64 * 1024 * 1024) {
        override fun sizeOf(key: String, value: ImageBitmap) = value.asAndroidBitmap().allocationByteCount
    }

    private fun imageKeyPrefix(ref: PaneRef) = "${ref.server}|${ref.pane}|"

    /** Drops [ref]'s cached transcript images, unless it is open again by then (a rotation reopens it). */
    private fun releaseImages(ref: PaneRef) {
        scope.launch {
            delay(5_000)
            if (_open.value == ref) return@launch
            val prefix = imageKeyPrefix(ref)
            imageCache.snapshot().keys.filter { it.startsWith(prefix) }.forEach { imageCache.remove(it) }
        }
    }

    /** The system is short of memory, or the UI went away (TdroidApp.onTrimMemory): drop the decoded images. */
    fun trimMemory() = imageCache.evictAll()

    /** A pasted image of [ref]'s transcript (helper `image`), decoded at most 1600 px on its long side. */
    suspend fun image(ref: PaneRef, id: String): ImageBitmap? {
        val key = imageKeyPrefix(ref) + id
        imageCache.get(key)?.let { return it }
        val r = runCatching { conn(ref.server).request("image", args("image" to id), timeoutMs = 60_000) }.getOrNull() ?: return null
        val data = r["data"]?.jsonPrimitive?.contentOrNull ?: return null
        val bmp = withContext(Dispatchers.Default) {
            runCatching {
                val raw = Base64.decode(data, Base64.DEFAULT)
                decodeBounded(1600) { raw.inputStream() }
            }.getOrNull()
        } ?: return null
        return bmp.asImageBitmap().also { imageCache.put(key, it) }
    }

    // ---- file links ----

    private val _files = MutableStateFlow<List<FileShown>>(emptyList())
    /** The open thread's file viewers, newest last; Back closes the last ([closeFile]). */
    val files: StateFlow<List<FileShown>> = _files
    private var fileKeys = 0L
    fun closeFile() = _files.update { it.dropLast(1) }
    private val _fileAsk = MutableStateFlow<FileAsk?>(null)
    /** A save waiting for the user: a link's label hides its target, so nothing is saved unasked. */
    val fileAsk: StateFlow<FileAsk?> = _fileAsk
    fun dismissFileAsk() { _fileAsk.value = null }

    /**
     * A file link tapped in the open thread ([isFileLink]): the helper resolves [target] against the
     * pane's agent folder, or [base] (the folder of the file it was tapped in), and sends its kind,
     * size and first chunk. Then the user picks ([fileAsk]): View for markdown, text, web pages and
     * images up to [FILE_VIEW_MAX] (the viewer, [files]), or Download (to Downloads, optionally opened
     * in another app). Errors and saves are toasts, which show over a viewer too. Main thread.
     */
    fun openFileLink(target: String, base: String? = null) {
        val ref = _open.value ?: return
        val t = target.trim().removeSurrounding("<", ">")  // [x](<My File.md>)
        val c = connections[ref.server] ?: return toast("${ref.server} is not connected")
        if ("file" !in ((_servers.value[ref.server]?.status as? ConnStatus.Connected)?.hello?.ops ?: emptyList()))
            return toast("Update the helper on ${ref.server} to open file links")
        val key = ++fileKeys
        _fileAsk.value = FileAsk(key, t)  // shows at once, "checking" until the reply
        scope.launch {
            try {
                val r = c.request("file", args("pane" to ref.pane, "path" to t, "base" to base), timeoutMs = 60_000)
                val path = r["path"]?.jsonPrimitive?.contentOrNull ?: t
                val kind = r["kind"]?.jsonPrimitive?.contentOrNull ?: "other"
                val size = r["size"]?.jsonPrimitive?.longOrNull ?: 0L
                val line = r["line"]?.jsonPrimitive?.intOrNull
                val first = withContext(Dispatchers.Default) { Base64.decode(r["data"]?.jsonPrimitive?.contentOrNull ?: "", Base64.DEFAULT) }
                if (_fileAsk.value?.key != key) return@launch  // cancelled meanwhile
                val viewable = kind != "other" && size <= FILE_VIEW_MAX
                _fileAsk.value = FileAsk(key, path, size,
                    view = if (viewable) ({ _fileAsk.value = null; viewFile(c, ref, path, kind, size, line, first) }) else null,
                    save = { open -> _fileAsk.value = null; download(c, ref, path, size, first, open) })
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (_fileAsk.value?.key == key) _fileAsk.value = null
                toast("Can't open $t: ${e.message ?: e.javaClass.simpleName}")
            }
        }
    }

    /** Downloads the file a viewer shows (its Download button): fetched again, as bytes. */
    fun downloadFile(path: String) {
        val ref = _open.value ?: return
        val c = connections[ref.server] ?: return toast("${ref.server} is not connected")
        scope.launch {
            try {
                val r = c.request("file", args("pane" to ref.pane, "path" to "file://" + Uri.encode(path, "/")), timeoutMs = 60_000)
                val first = withContext(Dispatchers.Default) { Base64.decode(r["data"]?.jsonPrimitive?.contentOrNull ?: "", Base64.DEFAULT) }
                download(c, ref, path, r["size"]?.jsonPrimitive?.longOrNull ?: first.size.toLong(), first, open = false)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                toast("Can't save $path: ${e.message ?: e.javaClass.simpleName}")
            }
        }
    }

    /** The rest of a file after its [first] chunk, then the viewer for it. */
    private fun viewFile(c: AgentConnection, ref: PaneRef, path: String, kind: String, size: Long, line: Int?, first: ByteArray) {
        val key = ++fileKeys
        _files.update { it + FileShown(key, path) }  // a spinner until it has loaded
        scope.launch {
            try {
                var bytes = first
                while (bytes.size < size) {  // the helper sends a file in chunks
                    val more = c.request("file", args("pane" to ref.pane, "path" to "file://" + Uri.encode(path, "/"),
                        "offset" to bytes.size), timeoutMs = 60_000)
                    if (more["size"]?.jsonPrimitive?.longOrNull != size) throw AgentError("it changed while loading")
                    val chunk = Base64.decode(more["data"]?.jsonPrimitive?.contentOrNull ?: "", Base64.DEFAULT)
                    if (chunk.isEmpty()) break
                    bytes += chunk
                }
                val shown = if (kind == "image") {
                    val bmp = withContext(Dispatchers.Default) { decodeBounded(2048) { bytes.inputStream() } }
                        ?: throw AgentError("not an image this phone can decode")
                    FileShown(key, path, kind, image = bmp.asImageBitmap())
                } else FileShown(key, path, kind, line, String(bytes, Charsets.UTF_8))
                _files.update { l -> l.map { if (it.key == key) shown else it } }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                _files.update { l -> l.filter { it.key != key } }
                toast("Can't open $path: ${e.message ?: e.javaClass.simpleName}")
            }
        }
    }

    /** Saves a file to Downloads from its [first] chunk on, then opens it in another app if [open]. */
    private fun download(c: AgentConnection, ref: PaneRef, path: String, size: Long, first: ByteArray, open: Boolean) {
        scope.launch {
            try {
                if (size > first.size) toast("Saving ${path.substringAfterLast('/')}…")  // more chunks to fetch
                val (name, uri) = saveToDownloads(c, ref, path, size, first)
                toast("Saved $name to Downloads")
                if (open) openSaved(uri, name)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                toast("Can't save $path: ${e.message ?: e.javaClass.simpleName}")
            }
        }
    }

    /**
     * Saves a server file to the phone's Downloads (MediaStore), [first] being its first chunk; the rest
     * comes by `offset`, a chunk per request. Returns the saved name (MediaStore may add " (1)"). A
     * half-written file is deleted.
     */
    private suspend fun saveToDownloads(c: AgentConnection, ref: PaneRef, path: String, size: Long, first: ByteArray): Pair<String, Uri> {
        val name = path.substringAfterLast('/')
        val cr = app.contentResolver
        val values = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, name)
            put(MediaStore.Downloads.IS_PENDING, 1)
            MimeTypeMap.getSingleton().getMimeTypeFromExtension(name.substringAfterLast('.', "").lowercase())
                ?.let { put(MediaStore.Downloads.MIME_TYPE, it) }
        }
        val uri = cr.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: throw AgentError("can't create it in Downloads")
        try {
            withContext(Dispatchers.IO) {
                (cr.openOutputStream(uri) ?: throw AgentError("can't write to Downloads")).use { out ->
                    var bytes = first
                    var done = 0L
                    while (true) {
                        out.write(bytes)
                        done += bytes.size
                        if (done >= size || bytes.isEmpty()) break
                        // The resolved path as a file: URI, so a "#" or ":12" in it isn't taken for a line.
                        val r = c.request("file", args("pane" to ref.pane, "path" to "file://" + Uri.encode(path, "/"),
                            "offset" to done), timeoutMs = 60_000)
                        if (r["size"]?.jsonPrimitive?.longOrNull != size) throw AgentError("it changed while saving")
                        bytes = Base64.decode(r["data"]?.jsonPrimitive?.contentOrNull ?: "", Base64.DEFAULT)
                    }
                }
            }
            cr.update(uri, ContentValues().apply { put(MediaStore.Downloads.IS_PENDING, 0) }, null, null)
        } catch (e: Throwable) {
            runCatching { cr.delete(uri, null, null) }
            throw e
        }
        return (runCatching {
            cr.query(uri, arrayOf(MediaStore.Downloads.DISPLAY_NAME), null, null, null)?.use { if (it.moveToFirst()) it.getString(0) else null }
        }.getOrNull() ?: name) to uri
    }

    /** Hands a file saved to Downloads to an app that opens its type (a zip to Files, a PDF to a reader). */
    private fun openSaved(uri: Uri, name: String) {
        val mime = app.contentResolver.getType(uri)
            ?: MimeTypeMap.getSingleton().getMimeTypeFromExtension(name.substringAfterLast('.', "").lowercase()) ?: "*/*"
        val view = Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        if (view.resolveActivity(app.packageManager) == null) return toast("No app here opens $name; it is in Downloads")
        runCatching {
            app.startActivity(Intent.createChooser(view, "Open $name").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }.onFailure { toast("No app here opens $name; it is in Downloads") }
    }

    private fun toast(text: String) = Toast.makeText(app, text, Toast.LENGTH_LONG).show()

    /** Text pasted into [ref]'s pane with no Enter (bracketed paste, as `send` does). */
    fun paste(ref: PaneRef, text: String, replace: Boolean = false) =
        input(ref, "send", args("pane" to ref.pane, "text" to text, "enter" to false, "replace" to replace), giveBack(ref, text))

    /** What the provider says about a picked file. [size] is null when it doesn't say. */
    private data class PickedFile(val name: String, val mime: String, val size: Long?, val image: Boolean)

    /** Content-provider queries: call off the main thread. */
    private fun pickedFile(uri: Uri): PickedFile {
        val cr = app.contentResolver
        val mime = runCatching { cr.getType(uri) }.getOrNull() ?: ""
        var name: String? = null
        var size: Long? = null
        runCatching {
            cr.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { c ->
                if (c.moveToFirst()) {
                    name = c.getString(0)
                    size = if (c.isNull(1)) null else c.getLong(1).takeIf { it >= 0 }
                }
            }
        }
        return PickedFile(name ?: uri.lastPathSegment ?: "file", mime, size, mime.startsWith("image/"))
    }

    /** Upload paths, one file at a time per server: a burst of picks can't hold every file in memory at once. Main thread. */
    private val uploadLocks = mutableMapOf<String, Mutex>()

    /**
     * Copies a picked file to [server] (helper `upload`, ~/.cache/tdroid/uploads, mode 600) and returns
     * its path there. A common-format image up to 3.5 MB that is upright goes as it is; any other image
     * (larger, HEIC, or turned by EXIF) is re-encoded as an upright JPEG with its long side at most
     * 2048 px, decoded from a stream with sampling. Any other file goes as it is, keeping its extension.
     * Limits ([uploadRefusal]): images up to 60 MB, other files up to 256 MB, checked before reading.
     */
    private suspend fun upload(server: String, uri: Uri, f: PickedFile): String {
        uploadRefusal(f.image, f.size)?.let { throw AgentError(it) }
        return uploadLocks.getOrPut(server) { Mutex() }.withLock {
            val c = conn(server)
            val version = (_servers.value[server]?.status as? ConnStatus.Connected)?.hello?.version
                ?: throw AgentError("$server is not connected")
            withContext(Dispatchers.IO) {
                if (f.image) uploadImage(c, server, version, uri, f) else uploadPlain(c, server, version, uri, f)
            }
        }
    }

    private suspend fun uploadPlain(c: AgentConnection, server: String, version: String, uri: Uri, f: PickedFile): String {
        val cr = app.contentResolver
        val ext = f.name.substringAfterLast('.', "").lowercase().takeIf { it.matches(Regex("[a-z0-9]{1,5}")) }
            ?: android.webkit.MimeTypeMap.getSingleton().getExtensionFromMimeType(f.mime) ?: "bin"
        val input = cr.openInputStream(uri) ?: throw AgentError("can't read the file")
        return input.use {
            sendUpload(c, server, version, "file.$ext", CappedInputStream(it, UPLOAD_FILE_MAX, "file too large (over 256 MB)"), f.size)
        }
    }

    private suspend fun uploadImage(c: AgentConnection, server: String, version: String, uri: Uri, f: PickedFile): String {
        val cr = app.contentResolver
        // Through exifTransform: an image without the tag reads as ORIENTATION_UNDEFINED (0), not NORMAL,
        // and comparing with NORMAL re-encoded every PNG (and EXIF-less JPEG) as a JPEG.
        val upright = exifTransform(exifOrientation { cr.openInputStream(uri) }) == (0 to false)
        val asIs = upright && f.size != null && f.size <= UPLOAD_AS_IS_MAX && f.mime in AS_IS_TYPES
        if (asIs) {
            val ext = f.mime.substringAfter('/').replace("jpeg", "jpg")
            val input = cr.openInputStream(uri) ?: throw AgentError("can't read the image")
            return input.use {
                sendUpload(c, server, version, "image.$ext", CappedInputStream(it, UPLOAD_FILE_MAX, "image larger than the phone said"), f.size)
            }
        }
        // The provider may not know the size: the stream itself stops past the limit.
        val streams = mutableListOf<CappedInputStream>()
        val bmp = decodeBounded(2048) {
            cr.openInputStream(uri)?.let { CappedInputStream(it, UPLOAD_IMAGE_MAX, "image too large (over 60 MB)").also(streams::add) }
        }
        if (streams.any { it.exceeded }) throw AgentError("image too large (over 60 MB)")
        bmp ?: throw AgentError("not an image this phone can decode")
        val bytes = ByteArrayOutputStream().also { bmp.compress(Bitmap.CompressFormat.JPEG, 88, it) }.toByteArray()
        bmp.recycle()
        return sendUpload(c, server, version, "image.jpg", bytes.inputStream(), bytes.size.toLong())
    }

    /**
     * Sends one upload. To a helper that takes chunks ([chunkedUploads]) it goes in UPLOAD_CHUNK pieces
     * under one random token, one request each, so no single line carries the file and other input
     * to the server goes out between them. An older helper gets it in one request, up to 4 MB.
     */
    private suspend fun sendUpload(c: AgentConnection, server: String, version: String, name: String, input: InputStream, size: Long?): String {
        fun pathOf(r: JsonObject) = r["path"]?.jsonPrimitive?.contentOrNull ?: throw AgentError("upload: the helper's reply has no path")
        fun b64(b: ByteArray) = Base64.encodeToString(b, Base64.NO_WRAP)
        if (!chunkedUploads(version)) {
            val note = "the helper on $server takes files up to 4 MB: update it to $CHUNKED_UPLOAD_VERSION or later"
            if (size != null && size > UPLOAD_SINGLE_MAX) throw AgentError(note)
            val raw = CappedInputStream(input, UPLOAD_SINGLE_MAX, note).readBytes()
            return pathOf(c.request("upload", args("name" to name, "data" to b64(raw)), timeoutMs = 120_000))
        }
        val token = uploadToken()
        var path: String? = null
        uploadChunks(input, UPLOAD_CHUNK) { bytes, part ->
            val r = c.request("upload", args("name" to name, "data" to b64(bytes),
                "token" to part?.let { token }, "part" to part), timeoutMs = 60_000)
            if (part == null || part == "last") path = pathOf(r)
        }
        return path ?: throw AgentError("upload: the helper's reply has no path")
    }

    /** Mouse-wheel notches into [ref]'s pane (its program must have mouse reporting on). */
    fun wheel(ref: PaneRef, up: Boolean, count: Int) =
        input(ref, "wheel", args("pane" to ref.pane, "up" to up, "count" to count.coerceIn(1, 50)))

    /** Live typing: characters sent literally to [ref]'s pane, no paste, no Enter. */
    fun type(ref: PaneRef, text: String) =
        input(ref, "type", args("pane" to ref.pane, "text" to text))

    fun loadOlder() {
        val ref = _open.value ?: return
        val first = _messages.value.firstOrNull()?.uuid
        scope.launch {
            runCatching {
                val r = conn(ref.server).request("history", args("pane" to ref.pane, "before" to first, "limit" to 50))
                val older = decodeList(Msg.serializer(), r["messages"])
                if (_open.value == ref) {
                    _messages.update { cur -> prependOlder(cur, older) }
                    _hasMore.value = r["more"]?.jsonPrimitive?.booleanOrNull == true
                }
            }.onFailure { _error.value = "history: ${it.message}" }
        }
    }

    /** A note for the thread's error banner. */
    fun reportError(message: String) {
        _error.value = message
    }

    fun clearError() {
        _error.value = null
    }

    // ---- foreground / background ----

    /** Started activities: a notification tap over a file picker makes a second MainActivity, and either may stop first. */
    private var started = 0

    /** Called by MainActivity onStart/onStop. */
    fun activityStarted() { if (++started == 1) setUiVisible(true) }
    fun activityStopped() { if (--started == 0) setUiVisible(false) }

    private fun setUiVisible(visible: Boolean) {
        uiVisible = visible
        idleStop?.cancel()
        connections.values.forEach { it.setBackground(!visible) }
        if (visible) {
            connections.values.forEach { it.wake() }
            notifier.cancelAll()
        } else if (!_watching.value) {
            // Nothing to watch for: drop the connections once the app has been away a minute.
            idleStop = scope.launch {
                delay(60_000)
                connections.values.forEach { it.stop() }
            }
        }
        connections.keys.forEach { sendMode(it) }
    }

    fun setWatching(on: Boolean) {
        prefs.edit().putBoolean("watch", on).apply()
        _watching.value = on
        val intent = Intent(app, WatchService::class.java)
        if (on) runCatching { app.startForegroundService(intent) } else app.stopService(intent)
        if (!on && !uiVisible) setUiVisible(false)
    }

    /**
     * Called by [WatchService] when it starts, also with no activity (after a reboot, or a sticky
     * restart): connects every enabled server, in background mode unless the UI is up.
     */
    fun startBackground() {
        if (!_watching.value) return
        idleStop?.cancel()
        connections.values.forEach { it.start() }
    }

    /** Make sure the service runs if the user turned it on. Call only while an activity is visible. */
    fun restoreWatching() {
        if (_watching.value) runCatching { app.startForegroundService(Intent(app, WatchService::class.java)) }
    }

    private fun sendMode(server: String) {
        val lock = paneLocks.getOrPut(server) { Mutex() }
        scope.launch {
            // In order, and read once it's this one's turn: a "background" that arrives last stops the open pane's updates.
            lock.withLock {
                runCatching { connections[server]?.request("mode", args("mode" to if (uiVisible) "foreground" else "background")) }
            }
            // The agent forgets the open pane on background mode and on a reconnect: re-open it.
            val ref = _open.value
            if (uiVisible && ref?.server == server) paneRequest(server, "open", ref.pane)
        }
    }

    private fun maybeNotify(server: String, paneId: String, state: String, prev: String?, ev: JsonObject) {
        val ref = PaneRef(server, paneId)
        if (state == "working" || (prev == "waiting" && state != "waiting")) {
            notifier.cancel(ref)  // answered or resumed elsewhere
            if (state == "working") return
        }
        if (uiVisible) return
        val pane = _servers.value[server]?.panes?.firstOrNull { it.id == paneId } ?: return
        when {
            state == "waiting" -> {
                val prompt = ev["prompt"]?.takeIf { it !is JsonNull }
                    ?.let { runCatching { json.decodeFromJsonElement(Prompt.serializer(), it) }.getOrNull() }
                val body = listOfNotNull(prompt?.question?.takeIf { it.isNotBlank() },
                    prompt?.detail?.lines()?.lastOrNull()?.takeIf { it.isNotBlank() }).joinToString(" · ")
                notifier.post(ref, "${pane.displayName} needs you", body.ifBlank { "Waiting for input" })
            }
            // waiting → idle: a menu was answered and the turn ended between two 5 s polls
            state == "idle" && (prev == "working" || prev == "waiting") ->
                notifier.post(ref, "${pane.displayName} finished", "$server · ${pane.cwd.replace(Regex("^/home/[^/]+"), "~")}")
        }
    }
}

/** The user's words for a failed input: [error] is the helper's reply, [NOT_SENT] or [MAY_NOT_HAVE_ARRIVED]. */
internal fun inputError(what: String, error: String): String =
    if (error.startsWith("menu changed")) "$what not sent: the menu on screen changed first. Check it and try again" else "$what: $error"
