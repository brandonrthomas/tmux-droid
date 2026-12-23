package dev.tmuxdroid

import android.Manifest
import android.content.ClipData
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.PowerManager
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.currentStateAsState
import android.content.ClipboardManager
import android.content.Context
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.gestures.rememberDraggableState
import androidx.compose.foundation.gestures.draggable
import androidx.compose.foundation.gestures.Orientation
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.input.InputTransformation
import androidx.compose.foundation.text.input.TextFieldLineLimits
import androidx.compose.foundation.text.input.rememberTextFieldState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.combinedClickable
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.rememberCoroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.UriHandler
import android.widget.Toast
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.mikepenz.markdown.m3.Markdown
import com.mikepenz.markdown.m3.markdownColor
import com.mikepenz.markdown.m3.markdownTypography
import com.mikepenz.markdown.model.markdownAnnotator
import com.mikepenz.markdown.model.markdownAnnotatorConfig
import com.mikepenz.markdown.model.rememberMarkdownState
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.TextField
import androidx.compose.material3.TextFieldDefaults
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.material.icons.filled.Check
import androidx.compose.material3.SmallFloatingActionButton
import androidx.compose.ui.text.TextStyle
import androidx.compose.runtime.snapshotFlow
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.text.selection.DisableSelection
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.ui.zIndex
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.foundation.gestures.detectDragGesturesAfterLongPress
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.vector.addPathNodes
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import androidx.compose.ui.platform.LocalView
import android.view.WindowManager
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.layout.ContentScale
import androidx.compose.foundation.Image
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.key
import androidx.compose.runtime.withFrameNanos
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.unit.Density
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.ui.input.nestedscroll.NestedScrollConnection
import androidx.compose.ui.input.nestedscroll.NestedScrollSource
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import com.mikepenz.markdown.compose.LocalMarkdownColors
import com.mikepenz.markdown.compose.LocalMarkdownDimens
import com.mikepenz.markdown.compose.LocalMarkdownPadding
import com.mikepenz.markdown.compose.LocalMarkdownTypography
import com.mikepenz.markdown.compose.components.markdownComponents
import com.mikepenz.markdown.compose.elements.MarkdownCodeBackground
import com.mikepenz.markdown.compose.elements.MarkdownCodeBlock
import com.mikepenz.markdown.compose.elements.MarkdownCodeFence
import com.mikepenz.markdown.compose.elements.MarkdownTableBasicText
import com.mikepenz.markdown.annotator.annotatorSettings
import com.mikepenz.markdown.annotator.buildMarkdownAnnotatedString
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.buildAnnotatedString
import org.intellij.markdown.MarkdownElementTypes
import org.intellij.markdown.ast.ASTNode
import org.intellij.markdown.ast.getTextInNode
import org.intellij.markdown.flavours.gfm.GFMElementTypes
import org.intellij.markdown.flavours.gfm.GFMTokenTypes
import kotlinx.coroutines.Job
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive


private fun ago(t: Long): String {
    if (t <= 0) return ""
    val s = System.currentTimeMillis() / 1000 - t
    return when {
        s < 60 -> "now"
        s < 3600 -> "${s / 60}m"
        s < 86400 -> "${s / 3600}h"
        else -> "${s / 86400}d"
    }
}

private fun shortCwd(cwd: String) = cwd.replace(Regex("^/home/[^/]+"), "~")

/** Where a pane works: an sbx agent's workspace name, else its folder. */
private fun paneWhere(p: Pane) = p.workspace?.let { "sbx: $it" } ?: shortCwd(p.cwd)

private fun statusText(st: ConnStatus): String = when (st) {
    ConnStatus.Idle -> "off"
    ConnStatus.Connecting -> "connecting…"
    is ConnStatus.Connected -> st.hello.outdatedNote() ?: "tmux ${st.hello.tmux}"
    is ConnStatus.Failed -> if (st.retrying) "retrying: ${st.message}" else st.message
}

private fun ConnStatus.outdated(): Boolean = this is ConnStatus.Connected && hello.isOutdated()

// ---------------- inbox ----------------

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun InboxScreen(vm: Hub, onOpen: (PaneRef) -> Unit, onSettings: () -> Unit) {
    val servers by vm.servers.collectAsStateWithLifecycle()
    val search by vm.search.collectAsStateWithLifecycle()
    var query by rememberSaveable { mutableStateOf("") }
    var filter by rememberSaveable { mutableStateOf("all") }
    var showNew by remember { mutableStateOf(false) }
    val pins by vm.pins.collectAsStateWithLifecycle()
    val seen by vm.seen.collectAsStateWithLifecycle()
    LaunchedEffect(query) { if (search != null && search?.query != query) vm.clearSearch() }
    if (showNew) NewWindowDialog(vm, onDismiss = { showNew = false }, onCreated = { showNew = false; onOpen(it) })
    // First start (or the chosen session is gone): pick the tmux session to attach to, one server at a time.
    val needsSession by vm.needsSession.collectAsStateWithLifecycle()
    // Only once the inbox is the settled screen: a back swipe from a thread composes the inbox as its
    // preview (STARTED), and a dialog window opening then cancels the gesture, so Back never got here.
    val life by LocalLifecycleOwner.current.lifecycle.currentStateAsState()
    if (life.isAtLeast(Lifecycle.State.RESUMED)) needsSession.firstOrNull()?.let { server -> SessionPicker(vm, server) }
    val rows = servers.values.flatMap { s -> s.panes.map { s.config.name to it } }
        .filter { (_, p) ->
            when (filter) {
                "claude" -> p.claude != null
                "waiting" -> p.claude?.state == "waiting" || p.claude?.state == "idle"
                "shells" -> p.claude == null
                else -> true
            }
        }
        .filter { (srv, p) ->
            query.isBlank() || listOf(p.displayName, p.cwd, p.workspace.orEmpty(), p.cmd, p.windowName, p.session, srv, p.title)
                .any { it.contains(query, ignoreCase = true) }
        }
        .let { list -> inboxOrder(list, { (srv, p) -> pinKey(srv, p.id) }, { it.second.activity }, pins) }

    val counts = remember(servers) {
        val all = servers.values.flatMap { it.panes }
        mapOf(
            "all" to all.size,
            "claude" to all.count { it.claude != null },
            "waiting" to all.count { it.claude?.state == "waiting" || it.claude?.state == "idle" },
            "shells" to all.count { it.claude == null },
        )
    }

    Scaffold(
        containerColor = Tone.Ink,
        topBar = {
            TopAppBar(
                title = { Text("tmux-droid", style = MaterialTheme.typography.titleLarge) },
                actions = {
                    IconButton(onClick = { showNew = true }) { Icon(Icons.Default.Add, contentDescription = "New window") }
                    IconButton(onClick = onSettings) { Icon(Icons.Default.Settings, contentDescription = "Servers") }
                },
                colors = TopAppBarDefaults.topAppBarColors(containerColor = Tone.Ink),
            )
        },
    ) { pad ->
        Column(Modifier.padding(pad).fillMaxSize()) {
            // One pill per enabled server: its connection at a glance. Tap to reconnect.
            if (servers.values.any { it.config.enabled }) Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = 16.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                servers.values.filter { it.config.enabled }.forEach { s ->
                    ServerPill(s, onReconnect = { vm.reconnect(s.config.name) }, onSwitchSession = { vm.askSession(s.config.name) })
                }
            }
            SearchField(query, { query = it }, Modifier.padding(horizontal = 16.dp, vertical = 10.dp))
            Row(Modifier.padding(horizontal = 8.dp), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                for ((key, label) in listOf("all" to "All", "waiting" to "Your turn", "claude" to "Agents", "shells" to "Shells")) {
                    FilterTab(label, counts[key] ?: 0, filter == key) { filter = key }
                }
            }
            HorizontalDivider(color = Tone.Line)
            // A row moving to the top (a pin, new activity) lands above the view, since LazyColumn keeps
            // the first visible row in place: at the top, stay at the top. A pin scrolls up to show it.
            val listState = rememberLazyListState()
            val scope = rememberCoroutineScope()
            val topKey = rows.firstOrNull()?.let { (srv, p) -> "$srv/${p.id}" }
            val lastTop = remember { arrayOf(topKey) }
            SideEffect {
                if (topKey != lastTop[0]) {
                    lastTop[0] = topKey
                    if (listState.firstVisibleItemIndex == 0 && listState.firstVisibleItemScrollOffset == 0) listState.requestScrollToItem(0)
                }
            }
            LazyColumn(Modifier.fillMaxSize(), state = listState) {
                if (servers.isEmpty()) item {
                    Column(Modifier.fillMaxWidth().padding(24.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Text("No servers yet", style = MaterialTheme.typography.titleMedium)
                        Text("Add a server you can reach over SSH. It needs tmux, python3 and the tdroid-agent helper.",
                            style = MaterialTheme.typography.bodyMedium, color = Tone.Muted)
                        Button(onClick = onSettings) { Text("Add a server") }
                    }
                }
                if (query.trim().length >= 2) item {
                    val st = search
                    if (st == null) {
                        TextButton(onClick = { vm.searchConversations(query.trim()) }, modifier = Modifier.padding(horizontal = 8.dp)) {
                            Icon(Icons.Default.Search, contentDescription = null, modifier = Modifier.size(18.dp))
                            Spacer(Modifier.size(8.dp))
                            Text("Search conversations for “${query.trim()}”")
                        }
                    } else {
                        Text(
                            if (st.pending > 0) "Searching conversations…"
                            else "Found in ${st.hits.size} conversation${if (st.hits.size == 1) "" else "s"}",
                            style = MaterialTheme.typography.labelLarge, color = Tone.Muted,
                            modifier = Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
                        )
                        st.errors.forEach { Text(it, color = Tone.Danger, style = MaterialTheme.typography.labelSmall, modifier = Modifier.padding(horizontal = 16.dp)) }
                    }
                }
                items(search?.hits.orEmpty(), key = { "hit/${it.server}/${it.result.pane}" }) { hit ->
                    val p = servers[hit.server]?.panes?.firstOrNull { it.id == hit.result.pane }
                    Column(
                        Modifier.fillMaxWidth().clickable { onOpen(PaneRef(hit.server, hit.result.pane)) }
                            .padding(horizontal = 19.dp, vertical = 10.dp),
                        verticalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text("${p?.claude?.glyph ?: "✦ "}${p?.displayName ?: hit.result.pane}",
                                style = MaterialTheme.typography.titleSmall, maxLines = 1, overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f))
                            Text("${hit.result.count} match${if (hit.result.count == 1) "" else "es"}",
                                style = MaterialTheme.typography.labelSmall, color = Tone.Working)
                        }
                        hit.result.snippets.lastOrNull { it.role != "system" }?.let {
                            Text("${if (it.role == "user") "You" else (p?.claude?.agentName ?: "Claude")}: ${plainMarkdown(it.text)}",
                                style = MaterialTheme.typography.bodySmall, color = Tone.Muted, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        }
                    }
                    HorizontalDivider(color = Tone.Line, modifier = Modifier.padding(start = 19.dp))
                }
                items(rows, key = { "${it.first}/${it.second.id}" }) { (srv, p) ->
                    PaneRow(srv, p, showServer = servers.values.count { it.config.enabled } > 1,
                        pinned = pinKey(srv, p.id) in pins,
                        onPin = { if (vm.togglePin(srv, p.id)) scope.launch { listState.animateScrollToItem(0) } },
                        unread = isUnread(p.activity, seen[pinKey(srv, p.id)])) { onOpen(PaneRef(srv, p.id)) }
                    HorizontalDivider(color = Tone.Line, modifier = Modifier.padding(start = 19.dp))
                }
            }
        }
    }
}

@Composable
private fun ServerPill(s: ServerState, onReconnect: () -> Unit, onSwitchSession: () -> Unit) {
    var menu by remember { mutableStateOf(false) }
    val connected = s.status is ConnStatus.Connected
    Box {
        ServerPillBody(s) { if (connected) menu = true else onReconnect() }
        if (!LocalLocked.current) DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
            DropdownMenuItem(text = { Text("Switch tmux session") }, onClick = { menu = false; onSwitchSession() })
            DropdownMenuItem(text = { Text("Reconnect") }, onClick = { menu = false; onReconnect() })
        }
    }
}

/** The pill itself: a status dot, the server's name, and its tmux session when one is chosen. */
@Composable
private fun ServerPillBody(s: ServerState, onClick: () -> Unit) {
    val (dot, label) = when (val st = s.status) {
        is ConnStatus.Connected ->
            if (st.hello.isOutdated()) Tone.NeedsYou to "${s.config.name}  ${st.hello.helperLabel()}"
            else Tone.Ready to (s.config.name + (s.session?.let { " · $it" } ?: ""))
        ConnStatus.Connecting -> Tone.Working to "${s.config.name}  connecting"
        is ConnStatus.Failed -> Tone.Danger to "${s.config.name}  ${if (st.retrying) "retrying" else "failed"}"
        ConnStatus.Idle -> Tone.Muted to "${s.config.name}  off"
    }
    Row(
        Modifier.clip(RoundedCornerShape(50)).background(Tone.Panel).clickable(onClick = onClick)
            .padding(horizontal = 10.dp, vertical = 5.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(7.dp).background(dot, CircleShape))
        Spacer(Modifier.size(7.dp))
        Text(label, style = MaterialTheme.typography.labelMedium, color = Tone.Text, maxLines = 1)
    }
}

@Composable
private fun SearchField(value: String, onChange: (String) -> Unit, modifier: Modifier = Modifier) {
    TextField(
        value = value,
        onValueChange = onChange,
        placeholder = { Text("Search panes", color = Tone.Muted) },
        leadingIcon = { Icon(Icons.Default.Search, contentDescription = null, tint = Tone.Muted) },
        trailingIcon = if (value.isNotEmpty()) {
            { IconButton(onClick = { onChange("") }) { Icon(Icons.Default.Close, contentDescription = "Clear", tint = Tone.Muted) } }
        } else null,
        singleLine = true,
        shape = RoundedCornerShape(12.dp),
        colors = flatFieldColors(),
        modifier = modifier.fillMaxWidth(),
    )
}

@Composable
private fun flatFieldColors() = TextFieldDefaults.colors(
    focusedContainerColor = Tone.Panel, unfocusedContainerColor = Tone.Panel, disabledContainerColor = Tone.Panel,
    focusedIndicatorColor = Color.Transparent, unfocusedIndicatorColor = Color.Transparent,
    disabledIndicatorColor = Color.Transparent,
)

/** A filter as a text tab with its count; the selected one is underlined in the action colour. */
@Composable
private fun FilterTab(label: String, count: Int, selected: Boolean, onClick: () -> Unit) {
    Column(
        Modifier.clip(RoundedCornerShape(8.dp)).clickable(onClick = onClick).padding(horizontal = 8.dp, vertical = 6.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Row(verticalAlignment = Alignment.Bottom) {
            Text(label, style = MaterialTheme.typography.labelLarge, color = if (selected) Tone.Text else Tone.Muted)
            Spacer(Modifier.size(5.dp))
            Text("$count", style = MaterialTheme.typography.labelSmall, color = if (selected) Tone.Working else Tone.Muted)
        }
        Spacer(Modifier.size(6.dp))
        Box(Modifier.height(2.dp).width(28.dp).background(if (selected) Tone.Working else Color.Transparent, RoundedCornerShape(1.dp)))
    }
}

@Composable
private fun PaneRow(server: String, p: Pane, showServer: Boolean, pinned: Boolean = false, onPin: () -> Unit = {},
                    unread: Boolean = false, onClick: () -> Unit) {
    val state = p.claude?.state
    val rail = stateColor(state) ?: if (p.live) Tone.Live else Color.Transparent
    val haptics = LocalHapticFeedback.current
    // Long-press pins the pane to the top of the inbox (or unpins it).
    Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min)
        .combinedClickable(onClick = onClick, onLongClick = { haptics.performHapticFeedback(HapticFeedbackType.LongPress); onPin() })) {
        // The state rail: the row's one splash of colour.
        Box(Modifier.width(3.dp).fillMaxHeight().padding(vertical = 10.dp).background(rail, RoundedCornerShape(topEnd = 2.dp, bottomEnd = 2.dp)))
        Column(Modifier.weight(1f).padding(start = 16.dp, end = 16.dp, top = 11.dp, bottom = 11.dp),
            verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                p.claude?.let {
                    Text(it.glyph.trim(), style = MaterialTheme.typography.titleSmall, color = stateColor(state) ?: Tone.Muted)
                    Spacer(Modifier.size(7.dp))
                }
                Text(p.displayName, style = MaterialTheme.typography.titleSmall, color = Tone.Text,
                    maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                Spacer(Modifier.size(8.dp))
                // Unread: the agent did something since you last looked (a finished turn, a new message).
                if (unread) Box(Modifier.padding(end = 6.dp).size(8.dp).clip(CircleShape).background(Tone.Working))
                if (pinned) Text("📌", fontSize = 11.sp, modifier = Modifier.padding(end = 6.dp))
                Text(ago(p.activity), style = MaterialTheme.typography.labelSmall, color = Tone.Muted)
            }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                stateLabel(state)?.let { Text(it, style = MaterialTheme.typography.labelMedium, color = stateColor(state)!!) }
                if (p.live) Text("Live", style = MaterialTheme.typography.labelMedium, color = Tone.Live)
                if (showServer) Text(server, style = MaterialTheme.typography.labelMedium, color = Tone.Muted)
                Text("${p.session}:${p.window}.${p.index}", style = monoSmall, color = Tone.Muted, maxLines = 1)
                // Cut from the start: the end is the folder's own name.
                Text(paneWhere(p), style = monoSmall, color = Tone.Muted, maxLines = 1, overflow = TextOverflow.StartEllipsis,
                    modifier = Modifier.weight(1f, fill = false))
            }
        }
    }
}

// ---------------- thread ----------------

private const val LIVE_SENTINEL = "        "


@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ThreadScreen(vm: Hub, ref: PaneRef, onBack: () -> Unit, onOpen: (PaneRef) -> Unit) {
    // Close on any exit (system back too), so the agent stops streaming this pane.
    DisposableEffect(ref) {
        vm.openPane(ref)
        onDispose { vm.closePane(ref) }
    }
    val servers by vm.servers.collectAsStateWithLifecycle()
    val screen by vm.screen.collectAsStateWithLifecycle()
    val messages by vm.messages.collectAsStateWithLifecycle()
    val hasMore by vm.hasMore.collectAsStateWithLifecycle()
    val loaded by vm.messagesLoaded.collectAsStateWithLifecycle()
    val error by vm.error.collectAsStateWithLifecycle()
    val server = servers[ref.server]
    // Killed or closed elsewhere: the helper's pane list (every session's) no longer has it.
    val ids = server?.allIds ?: server?.panes?.mapTo(HashSet()) { it.id }
    val gone = server?.status is ConnStatus.Connected && !ids.isNullOrEmpty() && ref.pane !in ids
    // A pane no longer listed keeps its last title and view (chat for an agent) under the "gone" banner.
    val pane = server?.panes?.firstOrNull { it.id == ref.pane }?.also { vm.lastPane[ref] = it } ?: vm.lastPane[ref]
    // Any detected agent gets the chat view, even before its session file exists (a fresh pi or
    // Codex writes it at the first message; the agent starts streaming it then).
    val isChat = pane?.claude != null
    val sessionModel by vm.model.collectAsStateWithLifecycle()
    var showScreen by rememberSaveable(ref) { mutableStateOf(ref in vm.screenView) }
    LaunchedEffect(ref, showScreen) { if (showScreen) vm.screenView += ref else vm.screenView -= ref }
    var wrap by rememberSaveable { mutableStateOf(false) }
    var draft by rememberSaveable(ref) { mutableStateOf(vm.drafts[ref] ?: "") }
    // The Hub's copy is newer than the saved one when a message came back while this thread wasn't on screen.
    remember(ref) { vm.drafts[ref]?.let { if (it != draft) draft = it }; ref }
    // A message that came back undelivered while the box held a new draft: offered over the composer.
    var returned by remember(ref) { mutableStateOf("") }
    fun withReturned() = listOf(returned, draft).filter { it.isNotEmpty() }.joinToString("\n")
    // The field's own value (text + cursor). When `draft` changes from outside (a snippet, a file's path,
    // a send), the cursor goes to the end; while typing, the field keeps its cursor.
    var draftField by remember(ref) { mutableStateOf(TextFieldValue(draft, TextRange(draft.length))) }
    LaunchedEffect(ref, draft, returned) { withReturned().let { if (it.isEmpty()) vm.drafts.remove(ref) else vm.drafts[ref] = it } }
    // Sticky modifiers: latched by a tap, applied to the next key chip or to what Send sends, then released.
    var ctrl by rememberSaveable(ref) { mutableStateOf(false) }
    var alt by rememberSaveable(ref) { mutableStateOf(false) }
    var shift by rememberSaveable(ref) { mutableStateOf(false) }
    var armed by remember(ref) { mutableStateOf(listOf<KeyButton>()) }  // the user's toggle buttons, on until the next key
    fun modified(key: String) = modifiedKey(key, ctrl, alt, shift)
    // One ^C only readies an agent's exit, for under a second (0.8 s in Claude), and only its screen says
    // so. For 4 s after that the banner says it here, and the next ^C goes twice, which exits for sure.
    var exitArmed by remember(ref) { mutableStateOf(false) }
    val exitShown = remember(screen?.text, isChat) { isChat && exitHint(screen?.text.orEmpty()) }
    LaunchedEffect(exitShown) { if (exitShown) exitArmed = true else { delay(4000); exitArmed = false } }
    // Esc right after sending: Claude withdraws the message and puts its text back in its input line. For
    // 3 s after an Esc from here, an empty composer takes what shows up there.
    var escSent by remember(ref) { mutableIntStateOf(0) }
    var escArmed by remember(ref) { mutableStateOf(false) }
    LaunchedEffect(ref, escSent) { if (escSent > 0) { escArmed = true; delay(3000); escArmed = false } }
    fun sendKey(key: String) {
        val keys = armedKeys(if (ctrl || alt || shift) modified(key) else key, armed)
        if (keys.lastOrNull() == "Escape") escSent++
        val exit = exitArmed && isChat && keys == listOf("C-c")
        vm.keys(ref, *(if (exit) keys + keys else keys).toTypedArray())
        if (exit) exitArmed = false
        ctrl = false; alt = false; shift = false; armed = emptyList()
    }
    // Live mode: every keyboard edit goes straight to the pane. The field holds a few spaces (so a
    // Backspace on "nothing" still registers); each edit is diffed against them and undone in the same
    // step, so the next key (adb sends a burst) always lands on the spaces again, never on a field still
    // holding the last key (that re-sent it: "xyz" arrived as "xxyxyz").
    var live by rememberSaveable(ref) { mutableStateOf(false) }
    // The live bubble (pi's turn in progress) can be tapped away; it comes back with the next turn,
    // or with a tap on the status row.
    var liveClosed by remember(ref) { mutableStateOf(false) }
    val liveNow = screen?.live != null
    LaunchedEffect(liveNow) { if (!liveNow) liveClosed = false }
    val liveField = rememberTextFieldState(LIVE_SENTINEL)
    val liveFocus = remember { FocusRequester() }
    val liveInput = remember(ref) { InputTransformation {
        val (deleted, typed) = liveEdit(originalText.toString(), asCharSequence().toString())
        revertAllChanges()
        repeat(deleted) { sendKey("BSpace") }
        val plain = StringBuilder()
        fun flush() { if (plain.isNotEmpty()) { vm.type(ref, plain.toString()); plain.clear() } }
        for (ch in typed) when {
            ch == '\n' -> { flush(); sendKey("Enter") }
            ctrl || alt -> { flush(); sendKey(charKey(ch)) }
            else -> plain.append(ch)
        }
        flush()
    } }
    LaunchedEffect(live) { if (live) liveFocus.requestFocus() }
    // The agent's input line (screen `input`): Claude's and Codex's rewind close their menu on your old message
    // there. An empty composer takes it to edit, and Send then replaces it (`adopted`: the text taken).
    var armedInput by remember(ref) { mutableStateOf(true) }
    var adopted by remember(ref) { mutableStateOf(vm.adoptedInput[ref]) }
    LaunchedEffect(ref, adopted) { val a = adopted; if (a == null) vm.adoptedInput.remove(ref) else vm.adoptedInput[ref] = a }
    // The last message sent in place of an adopted one: if it comes back, the input line still holds that one.
    var sentOver by remember(ref) { mutableStateOf<Pair<String, String>?>(null) }
    LaunchedEffect(ref) {
        vm.sendFailed.collect { f ->
            if (f.ref != ref) return@collect
            if (draft.isEmpty()) draft = f.text else returned = listOf(returned, f.text).filter { it.isNotEmpty() }.joinToString("\n")
            if (adopted == null) adopted = sentOver?.takeIf { it.first == f.text }?.second
            vm.reportError(f.error)
        }
    }
    LaunchedEffect(screen) {
        val s = screen?.takeIf { it.pane == ref.pane } ?: return@LaunchedEffect  // not the last thread's
        inputToAdopt(draft, live, s.input, armedInput || escArmed)?.let { draft = it; adopted = it }
        if (s.input == "") adopted = null
        armedInput = inputArmed(armedInput, s.prompt != null, s.input)
    }
    // Text that stays in the input line for a moment: what a Send pastes is there only until its Enter.
    var heldInput by remember(ref) { mutableStateOf<String?>(null) }
    val inputText = screen?.input ?: screen?.inputPart
    LaunchedEffect(ref, inputText) { heldInput = null; delay(800); heldInput = inputText }
    val ctx = LocalContext.current
    var menu by remember { mutableStateOf(false) }
    var agentMenu by remember { mutableStateOf(false) }
    var renaming by remember { mutableStateOf(false) }
    var killing by remember { mutableStateOf(false) }
    var splitting by remember { mutableStateOf(false) }
    var editingKeys by rememberSaveable { mutableStateOf(false) }  // the open editor survives a rotation
    val keyRow by vm.keyRow.collectAsStateWithLifecycle()
    val customKeys by vm.customKeys.collectAsStateWithLifecycle()
    val catalog = remember(customKeys) { keyCatalog(customKeys) }
    if (editingKeys) KeyRowEditor(vm, keyRow, customKeys, onDone = { editingKeys = false })
    val actionScope = rememberCoroutineScope()
    // Files. For Claude they wait in a tray above the composer (uploaded at once, one at a time per
    // server, removable with ✕) and go with the next Send: each path pasted on its own, which Claude
    // turns into "[Image #N]". Elsewhere the uploaded path is added to the draft as text; that upload
    // runs in the Hub, so a rotation or leaving the thread doesn't cancel it, and its paths wait there
    // (draftAdds) until this screen takes them.
    var attachNote by remember(ref) { mutableStateOf<String?>(null) }
    val allAttachments by vm.attachments.collectAsStateWithLifecycle()
    val attachments = allAttachments[ref].orEmpty()
    val uploadNotes by vm.uploadNotes.collectAsStateWithLifecycle()
    val draftAdds by vm.draftAdds.collectAsStateWithLifecycle()
    LaunchedEffect(ref, draftAdds[ref]) {
        for (path in vm.takeDraftAdds(ref)) draft = if (draft.isBlank()) path else "$draft $path"
    }
    // Any files, several at once (the system picker; Photos is one of its sources).
    val pickFiles = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        if (uris.isEmpty()) return@rememberLauncherForActivityResult
        if (pane?.claude?.takesImages == true) uris.forEach { vm.attach(ref, it) }
        else vm.uploadToDraft(ref, uris)
    }
    if (splitting) SplitPaneDialog(vm, ref, pane?.cwd, onDismiss = { splitting = false },
        onCreated = { splitting = false; onOpen(it) })
    if (renaming) TextInputDialog(
        title = "Rename window", initial = pane?.windowName ?: "", confirm = "Rename",
        onDismiss = { renaming = false },
        onConfirm = { name -> renaming = false; actionScope.launch { runCatching { vm.renameWindow(ref, name) } } },
    )
    // Named by its place (session:window.pane): the display name is often the window's, shared by its split panes.
    if (killing && !LocalLocked.current) AlertDialog(
        onDismissRequest = { killing = false },
        title = { Text("Kill pane ${pane?.let { "${it.session}:${it.window}.${it.index}" } ?: ref.pane}?") },
        text = { Text("This closes this pane (“${pane?.displayName ?: ref.pane}”) and ends whatever is running in it (${pane?.cmd ?: "?"}).") },
        confirmButton = {
            TextButton(onClick = {
                killing = false
                actionScope.launch { if (runCatching { vm.killPane(ref) }.isSuccess) onBack() }
            }) { Text("Kill", color = Tone.Danger) }
        },
        dismissButton = { TextButton(onClick = { killing = false }) { Text("Cancel") } },
    )
    // A file link tapped in this thread (Hub.openFileLink): the newest one opened, over the thread.
    val files by vm.files.collectAsStateWithLifecycle()
    files.lastOrNull()?.let { f -> if (!LocalLocked.current) key(f.key) { FileViewer(f, vm::closeFile, vm::openFileLink, vm::downloadFile) } }
    val fileAsk by vm.fileAsk.collectAsStateWithLifecycle()
    fileAsk?.let { ask ->
        AlertDialog(
            onDismissRequest = vm::dismissFileAsk,
            title = { Text(ask.path.substringAfterLast('/').ifEmpty { ask.path }, maxLines = 2, overflow = TextOverflow.Ellipsis) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(ask.path, style = monoSmall)
                    Text(ask.size?.let { sizeText(it) } ?: "Checking…", style = MaterialTheme.typography.labelMedium, color = Tone.Muted)
                }
            },
            confirmButton = {
                Row {
                    ask.save?.let { save ->
                        TextButton(onClick = { save(false) }) { Text("Download") }
                        if (ask.view == null) TextButton(onClick = { save(true) }) { Text("Download & open") }
                    }
                    ask.view?.let { TextButton(onClick = it) { Text("View") } }
                }
            },
            dismissButton = { TextButton(onClick = vm::dismissFileAsk) { Text("Cancel") } },
        )
    }

    // A menu on screen means waiting, a busy line working, even before the 5 s state poll catches up.
    val state = if (gone) null else if (screen?.prompt != null) "waiting"
        else if (isChat && screen?.status != null) "working" else pane?.claude?.state
    // A menu Claude waits on with no card (one the helper can't read) takes typed text and Enter all the same.
    // A visible input line means no menu: an idle Claude can read "waiting" (its idle Notification hook on a
    // screen the parser isn't sure of), and Send must not lock then.
    val unrecognised = isChat && state == "unknown" && screen?.input == null
    var stateKnown by remember(ref) { mutableStateOf(false) }
    var layoutUnknown by remember(ref) { mutableStateOf(false) }
    LaunchedEffect(ref, isChat, unrecognised) {
        layoutUnknown = false
        if (unrecognised) { delay(unknownDelay(stateKnown)); layoutUnknown = true } else stateKnown = isChat
    }
    val menuUp = menuUp(screen?.prompt != null, state, screen?.input) || layoutUnknown
    // The menu card's last tap that counted (tapCounts): one tap answers one menu.
    var picked by remember(ref) { mutableStateOf<Prompt?>(null) }
    var pickedAt by remember(ref) { mutableLongStateOf(0L) }
    LaunchedEffect(error, screen?.prompt == null) { if (error != null || screen?.prompt == null) picked = null }
    Scaffold(
        containerColor = Tone.Ink,
        topBar = {
            Column {
                TopAppBar(
                    navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") } },
                    title = {
                        Column {
                            Text(pane?.displayName ?: ref.pane, style = MaterialTheme.typography.titleMedium,
                                maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                                // State and server keep their width; the model and the folder share what is left.
                                stateLabel(state)?.let { Text(it, style = MaterialTheme.typography.labelMedium, color = stateColor(state)!!, softWrap = false) }
                                // The agent's model and effort, from its session file (chat-capable panes only). Not in the
                                // screen view: the agent's own footer shows them there, and its Wrap button leaves no room ("Ge…").
                                // A fallback pick, not an exact match: the chat may be another session in this folder.
                                if (isChat && pane?.claude?.guessed == true)
                                    Text("guess", style = MaterialTheme.typography.labelMedium, color = Tone.NeedsYou, softWrap = false)
                                if (isChat && !showScreen) modelLine(sessionModel.first, sessionModel.second)?.let {
                                    // 3 shares to the folder's 1: the folder is cut from its start and still reads (it got "gpt-6…")
                                    Text(it, style = MaterialTheme.typography.labelMedium, color = Tone.Text, maxLines = 1,
                                        overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(3f, fill = false))
                                }
                                Text(ref.server, style = MaterialTheme.typography.labelMedium, color = Tone.Muted, softWrap = false)
                                pane?.let { Text(paneWhere(it), style = monoSmall, color = Tone.Muted, maxLines = 1, overflow = TextOverflow.StartEllipsis,
                                    modifier = Modifier.weight(1f, fill = false)) }
                            }
                        }
                    },
                    actions = {
                        // The Agent button: the harness's own model / rewind / resume menu, whatever the harness.
                        val agentItems = pane?.claude?.harness?.let(::agentActions).orEmpty()
                        // Offline a command would be queued and typed later, maybe into a menu that opened meanwhile.
                        val agentOn = !gone && server?.status is ConnStatus.Connected
                        if (agentItems.isNotEmpty()) Box {
                            IconButton(onClick = { agentMenu = true }, enabled = agentOn) {
                                Text(pane?.claude?.glyph?.trim() ?: "", fontSize = 20.sp, color = if (agentOn) Tone.Text else Tone.Muted,
                                    modifier = Modifier.semantics { contentDescription = "Agent menu" })
                            }
                            if (!LocalLocked.current) DropdownMenu(expanded = agentMenu, onDismissRequest = { agentMenu = false }) {
                                // Typed into an open menu, a command would land in it, and its Enter pick an option.
                                // Typed after text in the input line (not the composer's), it would go out glued to it.
                                val inputBusy = !inputText.isNullOrEmpty() && adopted == null
                                if (menuUp) DropdownMenuItem(text = { Text(if (layoutUnknown) "Screen layout not recognised: check Screen" else "Close the menu on screen first", color = Tone.Muted) },
                                    onClick = {}, enabled = false)
                                else if (inputBusy) DropdownMenuItem(text = { Text("Empty ${pane?.claude?.agentName}'s input line first", color = Tone.Muted) },
                                    onClick = {}, enabled = false)
                                for (a in agentItems) DropdownMenuItem(
                                    text = { Text(a.label) },
                                    enabled = !menuUp && !inputBusy && !(a.idleOnly && state == "working"),
                                    onClick = {
                                        agentMenu = false
                                        when (val s = a.send) {
                                            // keys want an empty input line (Esc Esc does nothing with text there): text the composer took is emptied first
                                            is SendAction.Keys -> { if (adopted != null) vm.paste(ref, "", replace = true); vm.keys(ref, *s.keys.toTypedArray()) }
                                            // the composer's draft stays; a message it took from the input line is replaced there
                                            is SendAction.Text -> vm.send(ref, s.text, replace = adopted != null, shownPrompt = shownPromptId(screen?.prompt))
                                            else -> {}
                                        }
                                        if (state == "working") a.busyNote?.let { Toast.makeText(ctx, it, Toast.LENGTH_LONG).show() }
                                        if (a.screen) showScreen = true
                                    },
                                )
                            }
                        }
                        if (isChat) TextButton(onClick = { showScreen = !showScreen }) { Text(if (showScreen) "Chat" else "Screen") }
                        if (!isChat || showScreen) TextButton(onClick = { wrap = !wrap }) { Text(if (wrap) "No wrap" else "Wrap") }
                        Box {
                            IconButton(onClick = { menu = true }) { Icon(Icons.Default.MoreVert, contentDescription = "More") }
                            if (!LocalLocked.current) DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                                DropdownMenuItem(text = { Text("Edit key row") }, onClick = { menu = false; editingKeys = true })
                                DropdownMenuItem(text = { Text("Rename window") }, onClick = { menu = false; renaming = true })
                                DropdownMenuItem(text = { Text("Split pane") }, onClick = { menu = false; splitting = true })
                                DropdownMenuItem(text = { Text("Kill pane", color = Tone.Danger) }, onClick = { menu = false; killing = true })
                            }
                        }
                    },
                    colors = TopAppBarDefaults.topAppBarColors(containerColor = Tone.Ink),
                )
                // The state rail again, under the header.
                Box(Modifier.fillMaxWidth().height(2.dp).background(stateColor(state) ?: Tone.Line))
            }
        },
        bottomBar = {
            Column(Modifier.navigationBarsPadding().imePadding()) {
                val st = server?.status
                if (gone) Banner("This pane is gone: it was closed or killed. What shows is how it last looked; Send is off.")
                if (exitArmed && isChat) Banner("^C again exits ${pane?.claude?.agentName}", color = Tone.NeedsYou)
                pane?.claude?.shared?.takeIf { it.isNotEmpty() && !showScreen }?.let { others ->
                    val names = others.joinToString { id -> server?.panes?.firstOrNull { it.id == id }?.displayName?.let { "$it ($id)" } ?: id }
                    Banner("$names writes this same session too, so this chat shows whichever wrote last. /clear or exit the other one to separate them.",
                        color = Tone.NeedsYou)
                }
                if (st != null && st !is ConnStatus.Connected) {
                    Banner(statusText(st) + if (server.queued > 0) ". ${server.queued} queued, sent if it reconnects within a minute" else "")
                }
                (st as? ConnStatus.Connected)?.hello?.outdatedNote()?.let { Banner(it, color = Tone.NeedsYou) }
                error?.let { Banner("$it (tap to dismiss)", Modifier.clickable { vm.clearError() }) }
                if (returned.isNotEmpty()) Banner("Not sent: “${returned.lineSequence().first().take(60)}” (tap to put it before your draft)",
                    Modifier.clickable { draft = withReturned(); returned = "" })
                if (layoutUnknown) Banner(LAYOUT_NOTE, color = Tone.NeedsYou)
                attachNote?.let { Banner(it, Modifier.clickable { attachNote = null }) }
                if (!live) inputNote(pane?.claude?.agentName ?: "The agent", if (draft.isEmpty()) heldInput else inputText, adopted, draft,
                    hidden = isChat && !showScreen, whole = screen?.inputPart == null)?.let {
                    Banner(it, Modifier.clickable(enabled = draft.isEmpty() && screen?.inputPart == null) { heldInput?.let { t -> draft = t; adopted = t } }, color = Tone.NeedsYou)
                }
                uploadNotes[ref]?.let { Banner(it, Modifier.clickable { vm.clearUploadNote(ref) }) }
                if (attachments.isNotEmpty()) AttachmentTray(attachments, onRemove = { vm.detach(ref, it) },
                    onRetry = { attachNote = null; vm.retryAttachment(ref, it) })
                // The agent's busy line (Claude's spinner text, pi's "Working" / "Compacting…"), which
                // the chat view otherwise wouldn't show.
                val status = screen?.status
                if (isChat && !showScreen && status != null && screen?.prompt == null) {
                    Row(
                        Modifier.fillMaxWidth().clickable(enabled = liveClosed) { liveClosed = false }
                            .padding(horizontal = 16.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        CircularProgressIndicator(Modifier.size(12.dp), color = Tone.Working, strokeWidth = 2.dp)
                        Spacer(Modifier.size(10.dp))
                        Text(status, style = MaterialTheme.typography.labelMedium, maxLines = 1, overflow = TextOverflow.Ellipsis,
                            color = Tone.Working, modifier = Modifier.weight(1f))
                        if (liveClosed) Text("show live", style = MaterialTheme.typography.labelSmall, color = Tone.Muted)
                    }
                }
                screen?.prompt?.let { p ->
                    PromptCard(p, onPick = { option, apply, effort ->
                        val now = android.os.SystemClock.elapsedRealtime()
                        if (tapCounts(picked, p, now - pickedAt)) {
                            if (effort == null && !(option != null && isStep(p.options[option]))) { picked = p; pickedAt = now }
                            vm.pick(ref, p, option, apply, effort)
                        }
                    })
                }
                // Long-press a button and slide it to move it; the order is saved when it's let go.
                var order by remember(keyRow) { mutableStateOf(keyRow) }
                var dragId by remember { mutableStateOf<String?>(null) }
                var dragDx by remember { mutableFloatStateOf(0f) }
                val chipWidths = remember { mutableStateMapOf<String, Int>() }
                val gapPx = with(LocalDensity.current) { 6.dp.roundToPx() }
                val haptics = LocalHapticFeedback.current
                val rowState = rememberLazyListState()
                LazyRow(
                    state = rowState,
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 4.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    // The user's key row (⋮ → Edit key row): buttons in their chosen order.
                    items(order, key = { it }) { id ->
                        val dragging = dragId == id
                        Box(Modifier
                            .onSizeChanged { chipWidths[id] = it.width + gapPx }
                            .zIndex(if (dragging) 1f else 0f)
                            .graphicsLayer {
                                translationX = if (dragging) dragDx else 0f
                                if (dragging) { scaleX = 1.1f; scaleY = 1.1f; alpha = 0.9f }
                            }
                            .pointerInput(id) {
                                detectDragGesturesAfterLongPress(
                                    onDragStart = { dragId = id; dragDx = 0f; haptics.performHapticFeedback(HapticFeedbackType.LongPress) },
                                    onDrag = { change, amount ->
                                        change.consume()
                                        dragDx += amount.x
                                        val (moved, rest) = dragReorder(order, id, dragDx) { chipWidths[it] ?: Int.MAX_VALUE }
                                        order = moved; dragDx = rest
                                    },
                                    onDragEnd = {
                                        dragId = null; dragDx = 0f; vm.setKeyRow(order)
                                        // Moved to the front, the chip lands off screen: the row keeps its old first
                                        // chip in place. Once the new order is laid out, bring it into view.
                                        val i = order.indexOf(id)
                                        actionScope.launch {
                                            withFrameNanos { }
                                            val li = rowState.layoutInfo
                                            val chip = li.visibleItemsInfo.firstOrNull { it.key == id }
                                            if (i >= 0 && (chip == null || chip.offset < li.viewportStartOffset ||
                                                    chip.offset + chip.size > li.viewportEndOffset)) rowState.animateScrollToItem(i)
                                        }
                                    },
                                    onDragCancel = { dragId = null; dragDx = 0f; order = keyRow },
                                )
                            }) {
                        when (id) {
                            "s:snippets" -> SnippetChip(vm, draft, onPick = { draft = withSnippet(draft, it) })
                            "s:attach" -> IconChip(Paperclip, "Attach files") { pickFiles.launch(arrayOf("*/*")) }
                            // Insert: the message box's text goes into the pane as typed text, with no Enter after,
                            // so it can be finished or edited there (a bracketed paste, like Send).
                            // Not in live mode: the message box (and its draft) is hidden there.
                            "s:insert" -> KeyChip("Insert") { if (!live && !gone && draft.isNotEmpty()) {
                                vm.paste(ref, draft, replace = adopted != null); draft = ""; adopted = null  // as Send does after a rewind
                            } }
                            "s:ctrl" -> KeyChip("Ctrl", selected = ctrl) { ctrl = !ctrl }
                            "s:alt" -> KeyChip("Alt", selected = alt) { alt = !alt }
                            "s:shift" -> KeyChip("Shift", selected = shift) { shift = !shift }
                            "s:fn" -> FnChip { sendKey(it) }
                            else -> catalog[id]?.let { b ->
                                KeyChip(b.label, selected = armed.any { it.id == b.id }) {
                                    when {
                                        b.latch -> armed = if (armed.any { it.id == b.id }) armed.filter { it.id != b.id } else armed + b
                                        b.text != null -> vm.paste(ref, b.text)
                                        b.keys.size == 1 -> sendKey(b.keys[0])  // Ctrl/Alt latch applies
                                        b.keys.isNotEmpty() -> vm.keys(ref, *b.keys.toTypedArray())
                                    }
                                }
                            }
                        }
                        }
                    }
                }
                if (live) Text("Live: every key goes straight to the pane", style = MaterialTheme.typography.labelMedium,
                    color = Tone.Live, modifier = Modifier.padding(horizontal = 16.dp, vertical = 2.dp))
                Row(Modifier.padding(start = 12.dp, end = 12.dp, top = 4.dp, bottom = 10.dp), verticalAlignment = Alignment.Bottom) {
                    // Live-mode toggle. Turning it on shows the screen, where the typing echoes.
                    Box(
                        Modifier.size(52.dp).clip(CircleShape).background(if (live) Tone.Live else Tone.Panel)
                            .clickable { live = !live; if (live && isChat) showScreen = true },
                        contentAlignment = Alignment.Center,
                    ) { Text("⌨", fontSize = 22.sp, color = if (live) Tone.Ink else Tone.Text) }
                    Spacer(Modifier.size(8.dp))
                    if (live) TextField(
                        state = liveField,
                        inputTransformation = liveInput,
                        lineLimits = TextFieldLineLimits.SingleLine,
                        shape = RoundedCornerShape(22.dp),
                        colors = flatFieldColors(),
                        // Password type: the keyboard commits each key at once (no suggestions, no swipe).
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, autoCorrectEnabled = false,
                            imeAction = ImeAction.Send),
                        onKeyboardAction = { sendKey("Enter") },
                        modifier = Modifier.weight(1f).focusRequester(liveFocus).border(1.5.dp, Tone.Live, RoundedCornerShape(22.dp)),
                    ) else TextField(
                        value = if (draftField.text == draft) draftField else TextFieldValue(draft, TextRange(draft.length)),
                        onValueChange = { draftField = it; draft = it.text },
                        placeholder = {
                            Text(
                                when {
                                    ctrl || alt -> "Keys to send with ${listOfNotNull("Ctrl".takeIf { ctrl }, "Alt".takeIf { alt }).joinToString("+")}"
                                    shift -> "Send adds a new line"
                                    isChat -> "Message ${pane?.claude?.agentName}"
                                    else -> "Command"
                                },
                                color = if (ctrl || alt || shift) Tone.Working else Tone.Muted,
                            )
                        },
                        maxLines = 6,
                        shape = RoundedCornerShape(22.dp),
                        colors = flatFieldColors(),
                        modifier = Modifier.weight(1f),
                    )
                    Spacer(Modifier.size(8.dp))
                    // What Send does: see sendAction (Logic.kt). Disabled for an empty box while a menu
                    // is up: Enter there picks the highlighted option.
                    FilledIconButton(
                        onClick = {
                            val replace = adopted != null  // the input line holds the message the composer took
                            sentOver = adopted?.let { draft to it }
                            when (val a = sendAction(draft, live, ctrl, alt, attachments.isNotEmpty(), shift)) {
                                is SendAction.Keys -> {  // armed toggles go with the last key (Enter, or the last character)
                                    vm.keys(ref, *(a.keys.dropLast(1) + armedKeys(a.keys.last(), armed)).toTypedArray())
                                    if (live) {  // only Enter went: the hidden draft stays
                                        ctrl = false; alt = false; shift = false; armed = emptyList()
                                        return@FilledIconButton
                                    }
                                }
                                is SendAction.PasteThen -> { vm.paste(ref, a.text, replace); vm.keys(ref, *a.keys.toTypedArray()) }
                                // Refused (uploading, failed, not Claude, offline): tray and draft stay.
                                is SendAction.WithImages -> vm.sendWithImages(ref, a.text, replace, shownPromptId(screen?.prompt))?.let {
                                    attachNote = "$it (tap to hide)"
                                    return@FilledIconButton
                                }
                                is SendAction.Text -> vm.send(ref, a.text, replace, shownPromptId(screen?.prompt))
                            }
                            ctrl = false; alt = false; shift = false; armed = emptyList()
                            draft = ""
                            adopted = null
                            attachNote = null  // why an earlier Send was refused: this one went
                        },
                        // Off for a gone pane: what it sent would vanish with the draft.
                        enabled = !gone && sendEnabled(draft, live, ctrl, alt, promptShown = menuUp, shift = shift || armed.isNotEmpty()),
                        modifier = Modifier.size(52.dp),
                    ) { Icon(Icons.AutoMirrored.Filled.Send, contentDescription = if (draft.isEmpty() && attachments.isEmpty()) "Send Enter" else "Send") }
                }
            }
        },
    ) { pad ->
        Box(Modifier.padding(pad).fillMaxSize()) {
            if (isChat && !showScreen) {
                val queued by vm.queued.collectAsStateWithLifecycle()
                val chatZoom by vm.chatZoom.collectAsStateWithLifecycle()
                val loadImage: suspend (String) -> ImageBitmap? = remember(ref) { { id -> vm.image(ref, id) } }
                CompositionLocalProvider(LocalImageLoader provides loadImage) {
                ChatView(messages, hasMore, onOlder = vm::loadOlder, queued = queued, zoom = chatZoom, onZoom = vm::zoomChat,
                    intro = screen?.intro, agent = pane?.claude?.agentName ?: "the agent",
                    live = screen?.live?.takeIf { !showScreen && !liveClosed },
                    onCloseLive = { liveClosed = true },
                    // Loading until the first messages event; an empty one (a fresh file, Claude's /clear) is a new chat.
                    empty = if (pane?.claude?.transcript == true && !loaded) null
                    else "No messages yet. Send one and the conversation shows up here. Until then, ${pane?.claude?.agentName ?: "the agent"}'s screen:")
                }
            } else {
                val scrollback by vm.scrollback.collectAsStateWithLifecycle()
                val screenZoom by vm.screenZoom.collectAsStateWithLifecycle()
                // Codex draws its replies' links as underlined labels: their targets come from its messages.
                val fileLabels = remember(messages, isChat) {
                    if (isChat) fileLinkLabels(messages.filter { it.role == "assistant" }.mapNotNull { it.text }) else null
                }
                ScreenView(screen, wrap, scrollback, zoom = screenZoom, onZoom = vm::zoomScreen, onScroll = { up, n, wheel ->
                    if (wheel) vm.wheel(ref, up, n) else vm.keys(ref, *Array(n) { if (up) "PPage" else "NPage" })
                }, claude = pane?.claude?.harness == "claude", onKey = { vm.keys(ref, it) }, fileLabels = fileLabels)
            }
        }
    }
}

@Composable
private fun ScreenView(
    screen: Screen?, wrap: Boolean, scrollback: Scrollback,
    zoom: Float = 1f, onZoom: (Float) -> Unit = {},
    onScroll: (up: Boolean, count: Int, wheel: Boolean) -> Unit = { _, _, _ -> },
    claude: Boolean = false, onKey: (String) -> Unit = {},
    /** An agent pane's file links by label (linkUnderlined); null: not an agent pane. */
    fileLabels: Map<String, String>? = null,
) {
    val fg = MaterialTheme.colorScheme.onSurface
    val bg = MaterialTheme.colorScheme.surface
    fun styled(s: String) = linkify(Ansi.toAnnotated(s, fg, bg)).let { if (fileLabels != null) linkUnderlined(it, fileLabels) else it }
    // capture-pane returns every row of the pane, mostly blank below the prompt. Drop the
    // trailing blank rows so scrolling to the bottom lands on the last real line.
    // Wrap's hanging indent stops at half the view (indentRuns).
    val cap = hangingCap(LocalConfiguration.current.screenWidthDp - 16f, 10 * zoom * LocalDensity.current.fontScale * MONO_EM_PER_CHAR)
    val text = remember(screen?.text, screen?.alt, fg, bg, wrap, cap, fileLabels) {
        var lines = (screen?.text ?: "").lines().dropLastWhile { Ansi.strip(it).isBlank() }
        // A full-screen program (pi, htop…) leaves blank bands inside its own screen (pi: between its
        // conversation and its footer). A phone has no room to spare: keep at most one blank row.
        if (screen?.alt == true) lines = lines.filterIndexed { i, l ->
            !(Ansi.strip(l).isBlank() && i > 0 && Ansi.strip(lines[i - 1]).isBlank())
        }
        styled(lines.joinToString("\n")).let { if (wrap) indentRuns(it, cap) else listOf(it) }
    }
    // Scrollback in chunks of SCROLLBACK_CHUNK lines by absolute line number (Scrollback.start), each
    // styled once and cached: an append rebuilds only the last chunk, and trimming the front drops
    // whole chunks without moving the others' boundaries.
    val history = if (screen?.alt == true) Scrollback(scrollback.epoch) else scrollback
    val chunkCache = remember(history.epoch, fg, bg, wrap, cap, fileLabels) { HashMap<Long, Pair<Int, List<AnnotatedString>>>() }
    val chunks = remember(history, chunkCache) {
        val parts = scrollbackChunks(history)
        chunkCache.keys.retainAll(parts.mapTo(HashSet()) { it.first })
        parts.map { (k, ls) ->
            val hit = chunkCache[k]?.takeIf { it.first == ls.size }?.second
            k to (hit ?: styled(ls.joinToString("\n")).let { a -> if (wrap) indentRuns(a, cap) else listOf(a) }
                .also { chunkCache[k] = ls.size to it })
        }
    }
    val v = rememberScrollState()
    val h = rememberScrollState()
    // A slightly diagonal flick can lock the drag sideways and fling a wide pane to its right edge,
    // where only full-width rows show: ↓ then also brings the view back to the left.
    val sideways by remember { derivedStateOf { h.value > 0 } }
    // Follow new output while at the bottom; stop following once the user scrolls up.
    var follow by remember { mutableStateOf(true) }
    LaunchedEffect(v) {
        snapshotFlow { v.isScrollInProgress to v.value }.collect { (moving, value) ->
            if (moving) follow = value >= v.maxValue - 48
        }
    }
    // Whatever made the text taller (new output, Wrap, zoom): stay at the bottom while following.
    LaunchedEffect(v) {
        snapshotFlow { v.maxValue }.collect { if (follow && !v.isScrollInProgress) v.scrollTo(it) }
    }
    val scope = rememberCoroutineScope()
    if (screen == null) {
        Text("Loading…", Modifier.padding(16.dp), color = MaterialTheme.colorScheme.onSurfaceVariant)
        return
    }
    val style = TextStyle(fontFamily = PlexMono, fontSize = (10 * zoom).sp, lineHeight = (13 * zoom).sp)
    // A full-screen program (Claude, pi…) has no scrollback here: what the local scroll can't use of a
    // finger drag is sent to the program. With mouse reporting on (Claude), as wheel notches, one per
    // 1.5 text lines of drag; otherwise as PgUp/PgDn, one per 40% of the view's height.
    val wheel = screen?.mouse == true
    // It doesn't tell us it is scrolled up, except Claude, on its screen: else ↓ counts the steps sent up.
    var above by remember(screen.alt) { mutableIntStateOf(0) }
    val scrolledUp = remember(screen.text, screen.alt, claude, above) {
        screen.alt && if (claude) claudeScrolledUp(screen.text) else above > 0
    }
    val pageKey = rememberUpdatedState(if (screen.alt) { up: Boolean, n: Int, w: Boolean ->
        above = (above + if (up) n else -n).coerceAtLeast(0)
        onScroll(up, n, w)
    } else null)
    val pageStep = remember { mutableFloatStateOf(Float.MAX_VALUE) }
    // Read through State: the remembered connection below would otherwise keep the step of the first zoom.
    val wheelStep = rememberUpdatedState(with(LocalDensity.current) { (13 * zoom).sp.toPx() * 1.5f })
    val useWheel = rememberUpdatedState(wheel)
    // Two routes, sharing one accumulator: when the text is taller than the view, the local scroll
    // takes the drag and passes on what it can't use (nested scroll); when it fits, the local scroll
    // never starts a drag (seen on a 22-row Claude pane), so a draggable on the outer box gets it.
    val pageDrag = remember {
        object : NestedScrollConnection {
            var pending = 0f
            fun drag(dy: Float): Boolean {
                val send = pageKey.value ?: return false
                val (n, rest) = dragSteps(pending, dy, if (useWheel.value) wheelStep.value else pageStep.floatValue)
                pending = rest
                if (n != 0) send(n > 0, kotlin.math.abs(n), useWheel.value)
                return true
            }
            override fun onPostScroll(consumed: Offset, available: Offset, source: NestedScrollSource): Offset {
                if (source != NestedScrollSource.UserInput || available.y == 0f || !drag(available.y)) return Offset.Zero
                return Offset(0f, available.y)
            }
        }
    }
    val pageDragState = rememberDraggableState { pageDrag.drag(it) }
    // Anchored to the bottom: when there is less than a screenful, the last line sits just above
    // the composer, like a terminal.
    Box(Modifier.fillMaxSize().pinchZoom(onZoom).nestedScroll(pageDrag)
        .draggable(pageDragState, Orientation.Vertical, enabled = screen.alt)) {
        SelectionContainer {
            BoxWithConstraints(Modifier.fillMaxSize()) {
                val viewport = maxHeight
                pageStep.floatValue = constraints.maxHeight * 0.4f
                Box(Modifier.fillMaxSize().verticalScroll(v).let { if (wrap) it else it.horizontalScroll(h) }) {
                    Column(Modifier.heightIn(min = viewport).padding(8.dp), verticalArrangement = Arrangement.Bottom) {
                        for ((k, c) in chunks) key(k) { for (t in c) Text(t, style = style, softWrap = wrap) }
                        for (t in text) Text(t, style = style, softWrap = wrap)
                    }
                }
            }
        }
        if (!follow || (!wrap && sideways) || scrolledUp) ToBottomButton(Modifier.align(Alignment.BottomEnd)) {
            // Scrolls now: on an idle pane no new output would ever bring the view down.
            follow = true
            scope.launch { v.scrollTo(v.maxValue); h.scrollTo(0); follow = true }
            if (scrolledUp && claude) onKey("C-End")
            else if (scrolledUp) {
                // Some more than went up: output since then has moved the bottom further down.
                var n = above + if (wheel) 50 else 2
                while (n > 0) { onScroll(false, minOf(n, 50), wheel); n -= 50 }
                above = 0
            }
        }
    }
}

/** ↓ in the lower right corner of a view that isn't at its bottom. */
@Composable
private fun ToBottomButton(modifier: Modifier, onClick: () -> Unit) = SmallFloatingActionButton(
    onClick = onClick, containerColor = Tone.Raised, contentColor = Tone.Text,
    modifier = modifier.padding(12.dp).semantics { contentDescription = "Scroll to the bottom" },
) { Text("↓", fontSize = 18.sp) }

@Composable
private fun ChatView(
    messages: List<Msg>, hasMore: Boolean, onOlder: () -> Unit, empty: String? = null,
    live: String? = null, onCloseLive: () -> Unit = {}, queued: List<String> = emptyList(),
    zoom: Float = 1f, onZoom: (Float) -> Unit = {}, intro: Intro? = null, agent: String = "the agent",
) {
    if (messages.isEmpty() && live == null && queued.isEmpty()) {
        // A session with nothing in its chat yet (a fresh agent): what its screen says about it, as a card.
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (hasMore) TextButton(onClick = onOlder, modifier = Modifier.fillMaxWidth()) { Text("Load older") }
            Text(empty ?: "Loading…", style = MaterialTheme.typography.bodyMedium, color = Tone.Muted)
            if (empty != null && intro != null) IntroCard(intro)
        }
        return
    }
    // reverseLayout puts the newest message (index 0) at the bottom. LazyColumn keeps the
    // current item in place when newer ones are inserted, so follow them explicitly, but only
    // while the reader's own last scroll ended at the very bottom. (Judging "near the bottom" by
    // item index snapped a reader back down when they started a scroll on the tall live bubble.)
    val listState = rememberLazyListState()
    var follow by remember { mutableStateOf(true) }
    LaunchedEffect(listState) {
        snapshotFlow { listState.isScrollInProgress }.collect { moving ->
            if (!moving) follow = !listState.canScrollBackward  // reverse layout: backward = toward the newest
        }
    }
    val newest = messages.lastOrNull()?.uuid
    LaunchedEffect(newest) {
        if (follow) listState.animateScrollToItem(0)
    }
    LaunchedEffect(live) {
        if (live != null && follow && !listState.isScrollInProgress) listState.scrollToItem(0)
    }
    LaunchedEffect(queued.size) {
        if (queued.isNotEmpty() && follow && !listState.isScrollInProgress) listState.scrollToItem(0)
    }
    // Unique even for a blank or repeated uuid: a duplicate LazyColumn key would crash the app.
    val keys = remember(messages) { msgKeys(messages) }
    // Pinch scales the chat's text (sp sizes) through the density's font scale.
    val d = LocalDensity.current
    val scope = rememberCoroutineScope()
    Box(Modifier.fillMaxSize()) {
    CompositionLocalProvider(LocalDensity provides Density(d.density, d.fontScale * zoom)) {
    LazyColumn(
        Modifier.fillMaxSize().pinchZoom(onZoom),
        state = listState,
        reverseLayout = true,
        contentPadding = PaddingValues(horizontal = 14.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        // Typed while the agent works: below everything, dimmed, until the agent takes them in.
        items(queued.withIndex().reversed().toList(), key = { "queued:${it.index}:${it.value.hashCode()}" }) { (_, text) ->
            Column(Modifier.fillMaxWidth().padding(start = 48.dp), horizontalAlignment = Alignment.End) {
                Bubble(text, Tone.Mine, Tone.Text, 0.55f)
                Text("Queued", style = MaterialTheme.typography.labelSmall, color = Tone.Muted,
                    modifier = Modifier.padding(top = 2.dp, end = 4.dp))
            }
        }
        if (live != null) item(key = "live") { LiveBubble(live, agent, onClose = onCloseLive) }
        itemsIndexed(messages.asReversed(), key = { i, _ -> keys[keys.size - 1 - i] }) { _, m -> MessageItem(m) }
        if (hasMore) item { TextButton(onClick = onOlder, modifier = Modifier.fillMaxWidth()) { Text("Load older") } }
    }
    }
    if (!follow) ToBottomButton(Modifier.align(Alignment.BottomEnd)) { follow = true; scope.launch { listState.scrollToItem(0) } }
    }
}

/**
 * Two-finger pinch reports its zoom step; one-finger drags pass through untouched. Looks at the
 * Initial pass so a pinch is taken before the scrolling child below can treat it as a drag.
 */
private fun Modifier.pinchZoom(onZoom: (Float) -> Unit): Modifier = pointerInput(Unit) {
    awaitEachGesture {
        awaitFirstDown(requireUnconsumed = false)
        do {
            val event = awaitPointerEvent(PointerEventPass.Initial)
            if (event.changes.count { it.pressed } >= 2) {
                val z = event.calculateZoom()
                if (z != 1f) onZoom(z)
                event.changes.forEach { it.consume() }
            }
        } while (event.changes.any { it.pressed })
    }
}

/**
 * pi's, Codex's or agy's turn in progress, straight from its screen: the reasoning and reply it is streaming before
 * they reach its session file. Replaced by the real messages when the turn's message completes.
 */
@Composable
private fun LiveBubble(text: String, agent: String, onClose: () -> Unit) {
    val fg = Tone.Text
    val cap = hangingCap(LocalConfiguration.current.screenWidthDp - 48f, 11 * LocalDensity.current.fontScale * MONO_EM_PER_CHAR)
    val annotated = remember(text, cap) { indentRuns(linkify(Ansi.toAnnotated(text.lines().joinToString("\n") { it.trimEnd() }, fg, Tone.Ink)), cap) }
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Tone.Panel)
            .border(1.dp, Tone.Working.copy(alpha = 0.4f), RoundedCornerShape(12.dp))
            .clickable(onClick = onClose).padding(10.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            CircularProgressIndicator(Modifier.size(10.dp), color = Tone.Working, strokeWidth = 1.5.dp)
            Spacer(Modifier.size(8.dp))
            Text("Live from $agent's screen", style = MaterialTheme.typography.labelMedium, color = Tone.Working,
                modifier = Modifier.weight(1f))
            Text("tap to hide", style = MaterialTheme.typography.labelSmall, color = Tone.Muted)
        }
        // Capped height, pinned to the newest line. The live text is a window of pi's screen whose
        // row count wobbles by one as blank rows scroll past; past the cap only the text moves, so
        // the box itself never jumps.
        // Scrollable with a finger (a drag at its top or bottom edge passes on to the chat). The helper
        // sends the turn append-only (rows that scrolled off pi's screen stay), so text above the
        // reader never moves. It follows new text while the reader is at the bottom: their last scroll
        // ended there, or they were sitting at the old bottom when the text grew.
        val inner = rememberScrollState()
        var followInner by remember { mutableStateOf(true) }
        LaunchedEffect(inner) {
            snapshotFlow { inner.isScrollInProgress }.collect { moving ->
                if (!moving) followInner = inner.value >= inner.maxValue - 24
            }
        }
        LaunchedEffect(inner) {
            var lastMax = 0
            snapshotFlow { inner.maxValue }.collect { max ->
                if (!inner.isScrollInProgress && (followInner || inner.value >= lastMax - 24)) {
                    followInner = true
                    inner.scrollTo(max)
                }
                lastMax = max
            }
        }
        val cap = (LocalConfiguration.current.screenHeightDp * 0.4f).dp
        Box(Modifier.fillMaxWidth().heightIn(max = cap).verticalScroll(inner)) {
            Column { for (t in annotated) Text(t, fontFamily = PlexMono, fontSize = 11.sp, lineHeight = 15.sp) }
        }
    }
}

@Composable
private fun MessageItem(m: Msg) {
    val alpha = if (m.sidechain) 0.55f else 1f
    when {
        // A chat marker ("Conversation compacted", "Interrupted"): a dim centred line, no bubble.
        m.kind == "notice" -> Text(m.text.orEmpty(), style = MaterialTheme.typography.labelSmall, color = Tone.Muted,
            textAlign = TextAlign.Center, modifier = Modifier.fillMaxWidth())
        m.kind == "tool" && m.tool != null -> ToolCard(m.tool, alpha)
        m.kind == "thinking" -> Collapsible("Thinking", m.text ?: "", alpha)
        m.role == "user" -> Column(Modifier.fillMaxWidth().padding(start = 48.dp), horizontalAlignment = Alignment.End) {
            Bubble(m.text ?: "", Tone.Mine, Tone.Text, alpha, m.images)
        }
        // A reply, with a copy button under it at the left: copies the reply's markdown source.
        else -> Column {
            MarkdownBubble(m.text ?: "", alpha)
            if (!m.text.isNullOrBlank()) CopyButton(codexDirectives(m.text), Modifier.padding(top = 2.dp))
        }
    }
}

// Code blocks with a copy button. The library's MarkdownCodeFence/MarkdownCodeBlock pull the code
// out of the node (fence markers and indent stripped) and hand it to the block lambda.
private val codeComponents = markdownComponents(
    codeFence = { m -> MarkdownCodeFence(m.content, m.node, m.typography.code) { code, _, style -> MarkdownCodeBox(code, style) } },
    codeBlock = { m -> MarkdownCodeBlock(m.content, m.node, m.typography.code) { code, _, style -> MarkdownCodeBox(code, style) } },
    table = { m -> MdTable(m.content, m.node, m.typography.table) },
)

/**
 * A markdown table: each column as wide as its longest cell, up to about 36 characters (a longer cell
 * wraps; no cell is cut with "…"), scrolling sideways when wider than the chat. The library's table gave
 * every column the same 160 dp, so one long column was squeezed into tall, narrow rows.
 */
@Composable
private fun MdTable(content: String, node: ASTNode, style: TextStyle) {
    val rows = remember(node) {
        node.children.filter { it.type == GFMElementTypes.HEADER || it.type == GFMElementTypes.ROW }
            .map { r -> r.children.filter { it.type == GFMTokenTypes.CELL } }
    }
    if (rows.any { it.size > TABLE_COLUMNS_MAX }) return MarkdownCodeBox(node.getTextInNode(content).toString(), LocalMarkdownTypography.current.code)
    val header = remember(style) { style.copy(fontWeight = FontWeight.Bold) }
    val settings = annotatorSettings()
    val measurer = rememberTextMeasurer()
    val density = LocalDensity.current
    // Each cell measured as drawn (bold header): an average-character estimate let a short cell of
    // digits or capitals overflow by a glyph and break mid-word ("Languag/e").
    val widths = remember(rows, content, style, density) {
        val charPx = with(density) { (if (style.fontSize.isSp) style.fontSize else 14.sp).toPx() } * 0.55f
        tableColumnWidths(rows.mapIndexed { i, r -> r.map { cell ->
            val s = if (i == 0) header else style
            // The same string MarkdownTableBasicText draws.
            val text = buildAnnotatedString { pushStyle(s.toSpanStyle()); buildMarkdownAnnotatedString(content, cell, settings); pop() }
            measurer.measure(text, s).size.width
        } }, min = (charPx * 3).toInt(), max = (charPx * 36).toInt())
    }
    Column(Modifier.clip(RoundedCornerShape(8.dp)).background(LocalMarkdownColors.current.tableBackground)
        .horizontalScroll(rememberScrollState()).width(IntrinsicSize.Max).padding(vertical = 4.dp)) {
        rows.forEachIndexed { i, cells ->
            if (i == 1) HorizontalDivider(color = Tone.Line)
            Row {
                cells.forEachIndexed { c, cell ->
                    // Width inside the padding, so the measured pixels reach the text unrounded.
                    Box(Modifier.padding(horizontal = 12.dp, vertical = 6.dp).width(with(density) { widths[c].toDp() })) {
                        MarkdownTableBasicText(content, cell, if (i == 0) header else style,
                            maxLines = Int.MAX_VALUE, overflow = TextOverflow.Clip)
                    }
                }
            }
        }
    }
}

/**
 * A markdown link to anything but a web page or a file (mailto:, a custom scheme) as plain text: the app
 * opens only those two (MainActivity's uriHandler; a file link opens the file from the server), so a
 * styled one did nothing when tapped.
 */
private val plainNonWebLinks: AnnotatedString.Builder.(String, ASTNode) -> Boolean = { content, child ->
    val dest = if (child.type != MarkdownElementTypes.INLINE_LINK) null
        else child.children.firstOrNull { it.type == MarkdownElementTypes.LINK_DESTINATION }?.getTextInNode(content)?.toString()
    if (dest == null || isWebUrl(dest) || isFileLink(dest)) false
    else {
        val text = child.children.firstOrNull { it.type == MarkdownElementTypes.LINK_TEXT }?.getTextInNode(content)?.toString()
        append(text?.removeSurrounding("[", "]") ?: dest)
        true
    }
}
private val lineBreakAnnotator = markdownAnnotator(config = markdownAnnotatorConfig(eolAsNewLine = true), annotate = plainNonWebLinks)

@Composable
private fun MarkdownBubble(text: String, alpha: Float) {
    // Replies sit on the page itself, no bubble: they're the main reading text.
    val fg = Tone.Text.copy(alpha = alpha)
    val t = MaterialTheme.typography
    // LaTeX math as Unicode text, as the agent's own screen shows it; Codex's file citations as links.
    fun convert() = mathToUnicode(linkFileRefs(codexCitations(codexDirectives(text))))
    val short = text.length < MARKDOWN_ASYNC
    val content = if (short) remember(text) { convert() } else {
        val done by produceState<String?>(null, text) { value = withContext(Dispatchers.Default) { convert() } }
        done ?: return Text("Formatting a long text…", style = t.labelMedium, color = Tone.Muted)
    }
    Box(Modifier.fillMaxWidth().padding(horizontal = 2.dp)) {
        SelectionContainer {
            Markdown(
                // Parsed before the first draw: parsed in the background, a reply is blank (and 0 high) until
                // then, so rows jumped while scrolling and a long screenshot caught it empty. Long text still is.
                markdownState = rememberMarkdownState(content, immediate = short),
                colors = markdownColor(text = fg),
                // Chat-sized headings; the library defaults to display sizes.
                typography = markdownTypography(
                    h1 = t.titleLarge, h2 = t.titleMedium, h3 = t.titleSmall,
                    h4 = t.titleSmall, h5 = t.titleSmall, h6 = t.titleSmall,
                    text = t.bodyMedium, paragraph = t.bodyMedium,
                    ordered = t.bodyMedium, bullet = t.bodyMedium, list = t.bodyMedium,
                    code = t.bodySmall.copy(fontFamily = PlexMono),
                ),
                components = codeComponents,
                // A single newline is a line break, not a space (markdown's soft break), as Claude Code,
                // Codex and agy show it: a one-item-per-line reply stays one item per line.
                annotator = lineBreakAnnotator,
                modifier = Modifier,
            )
        }
    }
}

/** ★ chip: pick a saved snippet into the composer (not sent), save the draft, long-press to delete. */
@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun SnippetChip(vm: Hub, draft: String, onPick: (String) -> Unit) {
    val snippets by vm.snippets.collectAsStateWithLifecycle()
    var open by remember { mutableStateOf(false) }
    Box {
        KeyChip("★") { open = true }
        if (!LocalLocked.current) DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            if (draft.isNotBlank()) DropdownMenuItem(
                text = { Text("Save draft as snippet", color = MaterialTheme.colorScheme.primary) },
                onClick = { vm.addSnippet(draft); open = false },
            )
            if (snippets.isEmpty()) DropdownMenuItem(text = { Text("No snippets yet") }, onClick = { open = false }, enabled = false)
            for (s in snippets) {
                Text(
                    s, maxLines = 2, overflow = TextOverflow.Ellipsis,
                    modifier = Modifier
                        .widthIn(min = 200.dp, max = 320.dp)
                        .combinedClickable(
                            onClick = { onPick(s); open = false },
                            onLongClick = { vm.removeSnippet(s) },
                        )
                        .padding(horizontal = 16.dp, vertical = 12.dp),
                )
            }
            Text("Long-press a snippet to delete it", style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(horizontal = 16.dp, vertical = 6.dp))
        }
    }
}

/**
 * A menu the pane is showing (Claude's permission dialog, a pi selector). A Claude option sends its
 * digit; a pi option has no number and sends its `keys` (arrows from the highlighted item, Enter).
 * [onPick] gets one of: an index into the options, an index into `apply`, or "Left" / "Right" for the effort.
 */
@Composable
private fun PromptCard(p: Prompt, onPick: (option: Int?, apply: Int?, effort: String?) -> Unit) {
    val picker = p.apply.isNotEmpty()
    // While the keyboard is up, one row (question + numbered buttons) so messages stay visible.
    if (!picker && WindowInsets.ime.getBottom(LocalDensity.current) > 0) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text(p.question.ifBlank { "Choose:" }, style = MaterialTheme.typography.labelLarge,
                maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
            p.options.forEachIndexed { i, o ->
                OutlinedButton(onClick = { onPick(i, null, null) }, contentPadding = PaddingValues(horizontal = 10.dp),
                    border = BorderStroke(1.dp, if (o.selected) Tone.NeedsYou else Tone.Line)) {
                    Text(shortLabel(p.options, i), fontFamily = PlexMono)
                }
            }
        }
        return
    }
    // Capped and scrollable, so a long menu never covers the whole thread. A new menu starts at its
    // top (its question); moving the highlight in the same one keeps the place.
    // A picker's rows are one line each, and fit without scrolling.
    val maxH = (LocalConfiguration.current.screenHeightDp * if (picker) 0.45f else 0.33f).dp
    val scroll = remember(p.question, p.options.map { it.label }) { ScrollState(0) }
    Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp).clip(RoundedCornerShape(14.dp)).background(Tone.Raised)
        .border(1.dp, Tone.NeedsYou.copy(alpha = 0.5f), RoundedCornerShape(14.dp))) {
    Column(
        Modifier.fillMaxWidth().heightIn(max = maxH).verticalScroll(scroll).padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        if (p.question.isNotBlank()) Text(p.question, style = MaterialTheme.typography.titleSmall, color = Tone.Text)
        // Whole: a confirmation's detail ends with what it does ("The code will be restored…", a ⚠ warning); the card scrolls.
        if (p.detail.isNotBlank() && !picker) Text(p.detail, style = monoSmall, color = Tone.Muted)
        // The highlighted option's preview; it changes as ↑/↓ move the highlight on the pane.
        p.preview?.takeIf { it.isNotBlank() }?.let {
            if (p.previewMarkdown) {
                // The whole preview from the AskUserQuestion call, as markdown: tables, code, emphasis.
                Box(Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).background(Tone.Ink).padding(8.dp)) {
                    MarkdownBubble(it, 1f)
                }
            } else Box(Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).background(Tone.Ink).horizontalScroll(rememberScrollState()).padding(8.dp)) {
                Text(it, style = monoSmall, color = Tone.Text, softWrap = false)
            }
        }
        Spacer(Modifier.size(2.dp))
        p.options.forEachIndexed { i, o ->
            // The highlighted option (Claude's ❯, pi's →) is what Enter would pick.
            Row(
                Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp))
                    .background(if (o.selected) Tone.NeedsYou.copy(alpha = 0.12f) else Tone.Panel)
                    .clickable(enabled = !(picker && o.selected)) { onPick(i, null, null) }.padding(horizontal = 12.dp, vertical = if (picker) 7.dp else 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                if (o.key.isNotEmpty() && !picker) {
                    Text(o.key, fontFamily = PlexMono, fontWeight = FontWeight.Medium, fontSize = 13.sp, color = Tone.NeedsYou)
                    Spacer(Modifier.size(10.dp))
                }
                Column {
                    Text(o.label, style = MaterialTheme.typography.bodyMedium, color = Tone.Text, maxLines = if (picker) 1 else 2, overflow = TextOverflow.Ellipsis)
                    o.description?.takeIf { it.isNotBlank() }?.let {
                        Text(it, style = MaterialTheme.typography.bodySmall, color = Tone.Muted, maxLines = 3, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
        }
    }
    // Claude's /model: tapping a model only highlights it. Its effort and what ends the menu stay in view
    // below the list.
    if (picker) Column(Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, bottom = 10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        p.effort?.let { level ->
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text("Effort", style = MaterialTheme.typography.bodyMedium, color = Tone.Muted, modifier = Modifier.weight(1f))
                for ((sign, name, key) in listOf(Triple("−", "Less effort", "Left"), Triple("+", "More effort", "Right"))) {
                    if (key == "Right") Text(level, style = MaterialTheme.typography.titleSmall, color = Tone.Text,
                        textAlign = TextAlign.Center, modifier = Modifier.widthIn(min = 76.dp))
                    OutlinedButton(onClick = { onPick(null, null, key) },
                        contentPadding = PaddingValues(0.dp), border = BorderStroke(1.dp, Tone.Line),
                        modifier = Modifier.size(width = 56.dp, height = 40.dp).semantics { contentDescription = name }) { Text(sign, fontSize = 18.sp) }
                }
            }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            p.apply.forEachIndexed { i, o -> OutlinedButton(onClick = { onPick(null, i, null) }, modifier = Modifier.weight(1f), contentPadding = PaddingValues(horizontal = 8.dp),
                border = BorderStroke(1.dp, if (o.selected) Tone.NeedsYou else Tone.Line)) { Text(o.label, maxLines = 1) } }
        }
    }
    }
}

/** A fresh agent's session, from its screen: name and version, then model, folder, status rows. */
@Composable
private fun IntroCard(i: Intro) {
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(Tone.Panel).padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Row(verticalAlignment = Alignment.Bottom) {
            Text(i.agent, style = MaterialTheme.typography.titleMedium, color = Tone.Text)
            i.version?.let { Text("  v$it", style = MaterialTheme.typography.labelMedium, color = Tone.Muted) }
        }
        i.details.forEach { Text(it, style = MaterialTheme.typography.bodyMedium, color = Tone.Text) }
        if (i.status.isNotEmpty()) {
            HorizontalDivider(color = Tone.Line)
            i.status.forEach { Text(it, style = monoSmall, color = Tone.Muted, maxLines = 2, overflow = TextOverflow.Ellipsis) }
        }
    }
}

/** Files queued for the next message: thumbnails with ✕ to remove; a spinner while uploading; tap a failed one to retry. */
@Composable
private fun AttachmentTray(items: List<Hub.Attachment>, onRemove: (Long) -> Unit, onRetry: (Long) -> Unit) {
    LazyRow(contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        items(items, key = { it.key }) { a ->
            Box(Modifier.size(64.dp)) {
                val shape = RoundedCornerShape(10.dp)
                Box(Modifier.matchParentSize().clip(shape).background(Tone.Panel)
                    .border(1.dp, if (a.error != null) Tone.NeedsYou else Tone.Line, shape)
                    .clickable(enabled = a.error != null) { onRetry(a.key) }, contentAlignment = Alignment.Center) {
                    a.thumb?.let { Image(it, contentDescription = "Queued image", contentScale = ContentScale.Crop, modifier = Modifier.matchParentSize()) }
                    // Below the ✕, and broken after . _ - (zero-width spaces) rather than inside a word.
                    if (!a.image) Text(a.name.replace(Regex("([._-])"), "$1\u200B"), style = MaterialTheme.typography.labelSmall,
                        color = Tone.Text, maxLines = 2, overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.align(Alignment.BottomStart).padding(start = 5.dp, end = 4.dp, bottom = 4.dp))
                    when {
                        a.error != null -> Text("failed\ntap to retry", style = MaterialTheme.typography.labelSmall, color = Tone.NeedsYou,
                            textAlign = TextAlign.Center)
                        a.path == null -> CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp, color = Tone.Text)
                    }
                }
                Box(Modifier.align(Alignment.TopEnd).padding(2.dp).size(22.dp).clip(CircleShape)
                    .background(Color.Black.copy(alpha = 0.65f)).clickable { onRemove(a.key) }, contentAlignment = Alignment.Center) {
                    Text("✕", fontSize = 12.sp, color = Color.White)
                }
            }
        }
    }
}

/**
 * True while the app lock is up (provided by MainActivity). The screens stay composed behind the
 * lock, hidden with alpha 0, but a Dialog, AlertDialog or DropdownMenu opens in a window of its own
 * that the alpha can't reach and that would draw over the lock screen. So every one of them is left
 * out of composition while this is true (`if (!LocalLocked.current) …`); its open/closed state is
 * kept, and it comes back after the unlock. A new dialog or menu must do the same.
 */
val LocalLocked = compositionLocalOf { false }

/** Fetches a prompt's pasted image by id (Hub.image); provided by the thread screen. */
private val LocalImageLoader = staticCompositionLocalOf<suspend (String) -> ImageBitmap?> { { null } }

/** A pasted image in a user message: a thumbnail; tap for full screen (pinch to zoom there). */
@Composable
private fun PromptImage(id: String) {
    val load = LocalImageLoader.current
    var img by remember(id) { mutableStateOf<ImageBitmap?>(null) }
    var failed by remember(id) { mutableStateOf(false) }
    var attempt by remember(id) { mutableIntStateOf(0) }
    var full by remember { mutableStateOf(false) }
    LaunchedEffect(id, attempt) { failed = false; img = load(id); failed = img == null }
    val shape = RoundedCornerShape(14.dp)
    val bmp = img
    if (bmp == null) {
        // A failed load (offline, a timeout) is tried again on a tap.
        Box(Modifier.size(120.dp, 90.dp).clip(shape).background(Tone.Mine.copy(alpha = 0.5f))
            .clickable(enabled = failed) { attempt++ }, contentAlignment = Alignment.Center) {
            if (failed) Text("image · tap to retry", style = MaterialTheme.typography.labelSmall, color = Tone.Muted)
            else CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp, color = Tone.Muted)
        }
        return
    }
    Image(bmp, contentDescription = "Pasted image", contentScale = ContentScale.Crop,
        modifier = Modifier.heightIn(max = 220.dp).widthIn(max = 260.dp)
            .aspectRatio(bmp.width.toFloat() / bmp.height.coerceAtLeast(1)).clip(shape).clickable { full = true })
    if (full && !LocalLocked.current) FullImage(bmp, "Pasted image") { full = false }
}

/** An image full screen, pinch to zoom; a tap or Back closes it. */
@Composable
private fun FullImage(bmp: ImageBitmap, description: String, onClose: () -> Unit) {
    Dialog(onDismissRequest = onClose, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        var scale by remember { mutableStateOf(1f) }
        var offset by remember { mutableStateOf(Offset.Zero) }
        Box(Modifier.fillMaxSize().background(Color.Black)
            .pointerInput(Unit) {
                detectTransformGestures { _, pan, zoom, _ ->
                    scale = (scale * zoom).coerceIn(1f, 6f)
                    offset = if (scale == 1f) Offset.Zero else offset + pan
                }
            }
            .clickable(onClick = onClose), contentAlignment = Alignment.Center) {
            Image(bmp, contentDescription = description, contentScale = ContentScale.Fit,
                modifier = Modifier.fillMaxSize().graphicsLayer(scaleX = scale, scaleY = scale,
                    translationX = offset.x, translationY = offset.y))
        }
    }
}

/**
 * A file opened from a link (Hub.openFileLink), full screen over the thread: markdown rendered (its
 * links open relative to its folder), text in monospace scrolled to its line, an image as [FullImage].
 * Long-press the path to copy it. Back closes it, back to the thread as it was.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun FileViewer(f: FileShown, onClose: () -> Unit, onLink: (target: String, base: String) -> Unit, onDownload: (String) -> Unit) {
    f.image?.let { return FullImage(it, f.path.substringAfterLast('/'), onClose) }
    Dialog(onDismissRequest = onClose, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        val ctx = LocalContext.current
        Column(Modifier.fillMaxSize().background(Tone.Ink)) {
            Row(Modifier.fillMaxWidth().padding(end = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                IconButton(onClick = onClose) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back", tint = Tone.Text) }
                Column(Modifier.weight(1f).combinedClickable(onClick = {}, onLongClick = {
                    val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                    cm.setPrimaryClip(ClipData.newPlainText("path", f.path))
                    // Android 13+ shows its own clipboard confirmation.
                    if (android.os.Build.VERSION.SDK_INT < 33) Toast.makeText(ctx, "Path copied", Toast.LENGTH_SHORT).show()
                })) {
                    Text(f.path.substringAfterLast('/'), style = MaterialTheme.typography.titleMedium, color = Tone.Text,
                        maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(f.path, style = monoSmall, color = Tone.Muted, maxLines = 1, overflow = TextOverflow.StartEllipsis)
                }
                f.text?.let { CopyButton(it) }
                if (f.kind.isNotEmpty()) TextButton(onClick = { onDownload(f.path) }) { Text("Download") }
            }
            val text = f.text
            when {
                text == null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    CircularProgressIndicator(Modifier.size(24.dp), strokeWidth = 2.dp, color = Tone.Muted)
                }
                // A web page (a Codex visualization): rendered, scripts on, no access to the phone's files.
                isHtmlPath(f.path) -> {
                    val browser = LocalUriHandler.current
                    val host = "f${f.path.hashCode().toUInt()}.tmuxdroid.invalid"  // an origin per file, so pages don't share storage or cookies
                    var stopped by remember { mutableStateOf(false) }
                    if (stopped) Text("This page crashed or ran out of memory. Download it to open it elsewhere.",
                        style = MaterialTheme.typography.bodyMedium, color = Tone.Muted, modifier = Modifier.padding(16.dp))
                    else androidx.compose.ui.viewinterop.AndroidView(modifier = Modifier.fillMaxSize(), onRelease = { it.destroy() }, factory = { c ->
                        android.webkit.WebView(c).apply {
                            settings.javaScriptEnabled = true
                            settings.allowFileAccess = false
                            settings.allowContentAccess = false
                            webViewClient = object : android.webkit.WebViewClient() {
                                // A tapped web link goes to the browser; a page can't send you there by itself.
                                override fun shouldOverrideUrlLoading(view: android.webkit.WebView, request: android.webkit.WebResourceRequest): Boolean {
                                    val url = request.url.toString()
                                    if (!request.isForMainFrame || !isWebUrl(url) || request.url.host == host) return false
                                    if (request.hasGesture()) browser.openUri(url)
                                    return true
                                }
                                // Unhandled, a page that uses up its renderer's memory takes the app down with it.
                                override fun onRenderProcessGone(view: android.webkit.WebView, detail: android.webkit.RenderProcessGoneDetail): Boolean {
                                    stopped = true
                                    return true
                                }
                            }
                            loadDataWithBaseURL("https://$host/", text, "text/html", "utf-8", null)
                        }
                    })
                }
                // Markdown is converted and laid out whole on the main thread: a big file reads as text
                f.kind == "markdown" && text.length <= MARKDOWN_VIEW_MAX -> {
                    val outer = LocalUriHandler.current
                    val dir = f.path.substringBeforeLast('/', "").ifEmpty { "/" }
                    val links = remember(outer, dir) { object : UriHandler {
                        override fun openUri(uri: String) = if (isFileLink(uri)) onLink(uri, dir) else outer.openUri(uri)
                    } }
                    CompositionLocalProvider(LocalUriHandler provides links) {
                        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(12.dp)) { MarkdownBubble(text, 1f) }
                    }
                }
                else -> {
                    val lines = remember(text) { text.lines() }
                    // The linked line a few rows down from the top, highlighted.
                    val list = rememberLazyListState(initialFirstVisibleItemIndex = ((f.line ?: 1) - 4).coerceIn(0, lines.lastIndex))
                    SelectionContainer {
                        LazyColumn(Modifier.fillMaxSize(), state = list, contentPadding = PaddingValues(8.dp)) {
                            itemsIndexed(lines) { i, l ->
                                Text(l, style = monoSmall, color = Tone.Text, modifier = Modifier.fillMaxWidth()
                                    .background(if (i + 1 == f.line) Tone.NeedsYou.copy(alpha = 0.2f) else Color.Transparent))
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun Bubble(text: String, bg: Color, fg: Color, alpha: Float, images: List<String> = emptyList()) {
    // Pasted images (thumbnails) sit in the bubble, above its text.
    Column(Modifier.background(bg.copy(alpha = alpha), RoundedCornerShape(18.dp, 18.dp, 4.dp, 18.dp))
        .padding(horizontal = 14.dp, vertical = 9.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        for (id in images) PromptImage(id)
        if (text.isNotBlank() || images.isEmpty()) SelectionContainer {
            Text(
                remember(text) { linkify(AnnotatedString(text)) },
                color = fg.copy(alpha = alpha),
                style = MaterialTheme.typography.bodyMedium,
            )
        }
    }
}

@Composable
private fun Collapsible(title: String, body: String, alpha: Float) {
    var open by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).clickable { open = !open }.padding(horizontal = 2.dp, vertical = 2.dp)) {
        Text((if (open) "▾ " else "▸ ") + title, style = MaterialTheme.typography.labelMedium.copy(fontStyle = FontStyle.Italic),
            color = Tone.Muted.copy(alpha = alpha))
        if (open) SelectionContainer {
            Text(body, style = MaterialTheme.typography.bodySmall.copy(fontStyle = FontStyle.Italic), color = Tone.Muted,
                modifier = Modifier.padding(start = 14.dp, top = 4.dp))
        }
    }
}

@Composable
private fun ToolCard(t: ToolInfo, alpha: Float) {
    var open by remember { mutableStateOf(false) }
    val (mark, markColor) = when {
        t.output == null -> null to Tone.Working  // still running
        t.error -> Icons.Default.Close to Tone.Danger
        else -> Icons.Default.Check to Tone.Ready
    }
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).background(Tone.Panel.copy(alpha = alpha))
            .clickable { open = !open }.padding(horizontal = 10.dp, vertical = 7.dp)
    ) {
        Row(verticalAlignment = Alignment.Top) {
            Box(Modifier.size(18.dp), contentAlignment = Alignment.Center) {
                if (mark != null) Icon(mark, contentDescription = null, tint = markColor, modifier = Modifier.size(16.dp))
                else CircularProgressIndicator(Modifier.size(11.dp), color = markColor, strokeWidth = 1.5.dp)
            }
            Spacer(Modifier.size(6.dp))
            Text(t.name, style = MaterialTheme.typography.labelLarge, color = Tone.Text.copy(alpha = alpha))
            Spacer(Modifier.size(8.dp))
            // A path is cut from the start, so the file name shows.
            Text(t.summary ?: "", style = monoSmall, color = Tone.Muted, maxLines = if (open) Int.MAX_VALUE else 1,
                overflow = if (!open && isPathSummary(t.name, t.summary)) TextOverflow.StartEllipsis else TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).padding(top = 1.dp))
        }
        if (open) SelectionContainer {
            Column(Modifier.padding(top = 6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                t.input?.takeIf { it.isNotBlank() }?.let { CodeBlock(it) }
                // The helper's cut already ends in "…": the note needs none of its own.
                t.output?.let { CodeBlock(it + if (t.truncated) "\n(truncated)" else "", copy = it) }
            }
        }
    }
}

/** Tool input/output. [copy] is what the copy button takes (the text without the truncation note). */
@Composable
private fun CodeBlock(text: String, copy: String = text) {
    Box(Modifier.fillMaxWidth()) {
        Text(text, fontFamily = PlexMono, fontSize = 11.sp, lineHeight = 15.sp, color = Tone.Text,
            modifier = Modifier.fillMaxWidth().background(Tone.Ink, RoundedCornerShape(6.dp)).padding(8.dp).padding(end = 28.dp))
        CopyButton(copy, Modifier.align(Alignment.TopEnd).padding(2.dp))
    }
}

/** A fenced or indented code block in a reply: the library's code box, plus a copy button. */
@Composable
private fun MarkdownCodeBox(code: String, style: TextStyle) {
    val colors = LocalMarkdownColors.current
    Box(Modifier.fillMaxWidth()) {
        MarkdownCodeBackground(
            color = colors.codeBackground,
            shape = RoundedCornerShape(LocalMarkdownDimens.current.codeBackgroundCornerSize),
            modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp),
        ) {
            // The first line starts below the copy button: the code scrolls sideways, so an end padding
            // couldn't keep the button off the visible end of the line.
            Text(code, style = style, color = colors.text,
                modifier = Modifier.horizontalScroll(rememberScrollState()).padding(top = 22.dp).padding(LocalMarkdownPadding.current.codeBlock))
        }
        CopyButton(code, Modifier.align(Alignment.TopEnd).padding(top = 10.dp, end = 2.dp))
    }
}

/** Copies [text] (trailing newlines trimmed); shows "Copied" for 1.5 s. */
@Composable
private fun CopyButton(text: String, modifier: Modifier = Modifier) {
    val ctx = LocalContext.current
    var copied by remember { mutableStateOf(false) }
    LaunchedEffect(copied) { if (copied) { delay(1500); copied = false } }
    DisableSelection {
        Row(
            modifier.height(26.dp).clip(RoundedCornerShape(6.dp)).background(Tone.Raised.copy(alpha = 0.9f))
                .clickable {
                    val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                    // runCatching: a whole viewed file (up to 2 MB) can be too big for the clipboard
                    copied = runCatching { cm.setPrimaryClip(ClipData.newPlainText("code", copyText(text))) }.isSuccess
                }
                .semantics { contentDescription = if (copied) "Copied" else "Copy" }
                .padding(horizontal = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            if (copied) {
                Icon(Icons.Default.Check, contentDescription = null, tint = Tone.Ready, modifier = Modifier.size(14.dp))
                Text("Copied", style = MaterialTheme.typography.labelSmall, color = Tone.Ready)
            } else CopyGlyph(Tone.Muted)
        }
    }
}

/** Two overlapping squares (material-icons-core has no ContentCopy). */
@Composable
private fun CopyGlyph(color: Color, size: androidx.compose.ui.unit.Dp = 14.dp) {
    Canvas(Modifier.size(size)) {
        val w = this.size.width
        val stroke = Stroke(width = w * 0.1f)
        val s = w * 0.62f
        val r = CornerRadius(w * 0.1f)
        drawRoundRect(color, topLeft = Offset(w - s - stroke.width / 2, stroke.width / 2), size = Size(s, s), cornerRadius = r, style = stroke)
        drawRoundRect(color, topLeft = Offset(stroke.width / 2, w - s - stroke.width / 2), size = Size(s, s), cornerRadius = r, style = stroke)
    }
}

/** A folder outline (material-icons-core has no Folder). */
@Composable
private fun FolderGlyph(color: Color, size: androidx.compose.ui.unit.Dp = 20.dp) {
    Canvas(Modifier.size(size)) {
        val w = this.size.width
        val sw = w * 0.08f
        val top = w * 0.2f
        val bottom = w * 0.82f
        val path = Path().apply {
            moveTo(sw, top)
            lineTo(w * 0.4f, top)
            lineTo(w * 0.5f, top + w * 0.12f)
            lineTo(w - sw, top + w * 0.12f)
            lineTo(w - sw, bottom)
            lineTo(sw, bottom)
            close()
        }
        drawPath(path, color, style = Stroke(width = sw, join = StrokeJoin.Round))
    }
}

/** Fn chip: a grid of F1–F12; tapping one sends it and closes the menu. */
@Composable
private fun FnChip(onKey: (String) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Box {
        KeyChip("Fn") { open = true }
        if (!LocalLocked.current) DropdownMenu(expanded = open, onDismissRequest = { open = false }, containerColor = Tone.Raised) {
            Column(Modifier.padding(horizontal = 10.dp, vertical = 4.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                for (row in (1..12).chunked(4)) {
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        for (n in row) {
                            Box(
                                Modifier.size(width = 52.dp, height = 40.dp).clip(RoundedCornerShape(8.dp)).background(Tone.Panel)
                                    .clickable { onKey("F$n"); open = false },
                                contentAlignment = Alignment.Center,
                            ) { Text("F$n", fontFamily = PlexMono, fontWeight = FontWeight.Medium, fontSize = 13.sp, color = Tone.Text) }
                        }
                    }
                }
            }
        }
    }
}

/** A key the composer can't type (Esc, arrows…): sent to the pane at once. */
@Composable
private fun KeyChip(label: String, selected: Boolean = false, onClick: () -> Unit) {
    Box(
        Modifier.height(34.dp).widthIn(min = 40.dp).clip(RoundedCornerShape(8.dp))
            .background(if (selected) Tone.Working else Tone.Panel)
            .clickable(onClick = onClick).padding(horizontal = 11.dp),
        contentAlignment = Alignment.Center,
    ) {
        val fg = if (selected) Tone.Ink else Tone.Text
        // Plex has no ⏎; the system's fallback drew it thin and faint next to the other chips.
        if (label == "⏎") Icon(ReturnKey, contentDescription = "Enter", tint = fg, modifier = Modifier.size(18.dp))
        else Text(label, fontFamily = PlexMono, fontWeight = FontWeight.Medium, fontSize = 13.sp, color = fg)
    }
}

/** Material's "keyboard return" arrow, for the ⏎ chip. */
private val ReturnKey: ImageVector by lazy {
    ImageVector.Builder("ReturnKey", 24.dp, 24.dp, 24f, 24f).addPath(
        addPathNodes("M19,7v4H5.83l3.58,-3.59L8,6l-6,6 6,6 1.41,-1.41L5.83,13H21V7z"),
        fill = SolidColor(Color.White),
    ).build()
}

/** Material's "attach file" paperclip (the icon set the app ships has no paperclip). */
private val Paperclip: ImageVector by lazy {
    ImageVector.Builder("Paperclip", 24.dp, 24.dp, 24f, 24f).addPath(
        addPathNodes("M16.5,6v11.5c0,2.21 -1.79,4 -4,4s-4,-1.79 -4,-4V5c0,-1.38 1.12,-2.5 2.5,-2.5s2.5,1.12 2.5,2.5v10.5" +
            "c0,0.55 -0.45,1 -1,1s-1,-0.45 -1,-1V6H10v9.5c0,1.38 1.12,2.5 2.5,2.5s2.5,-1.12 2.5,-2.5V5c0,-2.21 -1.79,-4 -4,-4" +
            "S7,2.79 7,5v12.5c0,3.04 2.46,5.5 5.5,5.5s5.5,-2.46 5.5,-5.5V6h-1.5z"),
        fill = SolidColor(Color.White),
    ).build()
}

/**
 * The key row editor: the shown buttons in order (move with ↑ ↓, hide with ✕), the hidden ones (tap to
 * add at the end; your own can be deleted), a form for your own buttons, and a reset to the default row.
 */
@Composable
private fun KeyRowEditor(vm: Hub, row: List<String>, custom: List<KeyButton>, onDone: () -> Unit) {
    if (LocalLocked.current) return
    val catalog = remember(custom) { keyCatalog(custom) }
    var label by rememberSaveable { mutableStateOf("") }
    var keys by rememberSaveable { mutableStateOf("") }
    var asText by rememberSaveable { mutableStateOf(false) }
    var toggle by rememberSaveable { mutableStateOf(false) }
    Dialog(onDismissRequest = onDone, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        ResizeForKeyboard()
        Column(Modifier.fillMaxSize().background(Tone.Ink).padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Key row", style = MaterialTheme.typography.titleLarge, color = Tone.Text, modifier = Modifier.weight(1f))
                TextButton(onClick = { vm.setKeyRow(DEFAULT_KEY_ROW) }) { Text("Reset") }
                TextButton(onClick = onDone) { Text("Done") }
            }
            LazyColumn(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                item { Text("Shown, in order", style = MaterialTheme.typography.labelLarge, color = Tone.Muted, modifier = Modifier.padding(vertical = 6.dp)) }
                itemsIndexed(row, key = { _, id -> "row:$id" }) { i, id ->
                    Row(Modifier.fillMaxWidth().background(Tone.Panel, RoundedCornerShape(8.dp)).padding(horizontal = 10.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Text(catalog[id]?.label ?: id, color = Tone.Text, fontFamily = PlexMono, modifier = Modifier.weight(1f))
                        TextButton(enabled = i > 0, onClick = { vm.setKeyRow(moveItem(row, i, -1)) }) { Text("↑") }
                        TextButton(enabled = i < row.lastIndex, onClick = { vm.setKeyRow(moveItem(row, i, 1)) }) { Text("↓") }
                        TextButton(onClick = { vm.setKeyRow(row - id) }) { Text("✕") }
                    }
                }
                val hidden = catalog.values.filter { it.id !in row }
                if (hidden.isNotEmpty()) item {
                    Text("Hidden (tap to add)", style = MaterialTheme.typography.labelLarge, color = Tone.Muted, modifier = Modifier.padding(top = 14.dp, bottom = 6.dp))
                }
                items(hidden, key = { "hidden:${it.id}" }) { b ->
                    Row(Modifier.fillMaxWidth().clickable { vm.setKeyRow(row + b.id) }.padding(horizontal = 10.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Text(b.label, color = Tone.Text, fontFamily = PlexMono, modifier = Modifier.weight(1f))
                        // Half the row at most, cut with "…": a long value squeezed the label and pushed Delete off.
                        Text(b.text?.let { "types \"$it\"" } ?: (b.keys.joinToString(" ") + if (b.latch) " · toggle" else ""), style = monoSmall, color = Tone.Muted,
                            maxLines = 1, overflow = TextOverflow.Ellipsis, textAlign = TextAlign.End, modifier = Modifier.weight(1f))
                        if (b.id.startsWith("c:")) TextButton(onClick = { vm.removeCustomKey(b.id) }) { Text("Delete", color = Tone.Danger) }
                    }
                }
                item(key = "form") {
                    Column(Modifier.padding(top = 14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text("Your own button", style = MaterialTheme.typography.labelLarge, color = Tone.Muted)
                        OutlinedTextField(label, { label = it }, singleLine = true, label = { Text("Label") }, modifier = Modifier.fillMaxWidth())
                        // Keyed on asText: the field saves its scroller (sideways when single-line, else
                        // vertical), and one restored with the other orientation threw "Mismatching scroller
                        // orientation" (the list disposes and restores its items' saved state).
                        key(asText) {
                        OutlinedTextField(keys, { keys = it }, singleLine = !asText, modifier = Modifier.fillMaxWidth(),
                            label = { Text(if (asText) "Text to type (no Enter)" else "tmux keys, space-separated (e.g. C-a d, Escape :w Enter)") })
                        }
                        // Send now (default) or Toggle: a toggle stays on until the next key. "C-", "M-", "S-" toggles
                        // combine with that key (C-M-x); any other keys (a tmux prefix like C-b) go just before it.
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Switch(checked = toggle, onCheckedChange = { toggle = it; if (it) asText = false })
                            Text("  Toggle (on until the next key)", color = Tone.Text, modifier = Modifier.weight(1f))
                        }
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Switch(checked = asText, enabled = !toggle, onCheckedChange = { asText = it })
                            Text("  Type it as text", color = Tone.Text, modifier = Modifier.weight(1f))
                            TextButton(enabled = label.isNotBlank() && keys.isNotBlank(), onClick = {
                                if (asText) vm.addCustomKey(label, emptyList(), keys) else vm.addCustomKey(label, parseKeyNames(keys), null, toggle)
                                label = ""; keys = ""; toggle = false
                            }) { Text("Add") }
                        }
                        if (!toggle && !asText && isModifierSpec(parseKeyNames(keys)))
                            Text("A modifier like ${keys.trim()} needs Toggle: on its own tmux would type it as text.",
                                style = MaterialTheme.typography.bodySmall, color = Tone.NeedsYou)
                    }
                }
            }
        }
    }
}

/** A key-row chip with an icon instead of a label. */
@Composable
private fun IconChip(icon: ImageVector, description: String, onClick: () -> Unit) {
    Box(
        Modifier.height(34.dp).widthIn(min = 40.dp).clip(RoundedCornerShape(8.dp)).background(Tone.Panel)
            .clickable(onClick = onClick).padding(horizontal = 11.dp),
        contentAlignment = Alignment.Center,
    ) { Icon(icon, contentDescription = description, tint = Tone.Text, modifier = Modifier.size(18.dp)) }
}

/**
 * Pick the tmux session [server]'s inbox shows: its sessions (windows, attached), or a new one. "Don't ask
 * again" shows every session's panes from now on; a tap outside, until the next connection asks again.
 */
@Composable
private fun SessionPicker(vm: Hub, server: String) {
    if (LocalLocked.current) return
    var sessions by remember(server) { mutableStateOf<List<TmuxSession>?>(null) }
    var error by remember(server) { mutableStateOf<String?>(null) }
    var newName by remember(server) { mutableStateOf("") }
    var busy by remember(server) { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(server) {
        runCatching { vm.listSessions(server) }.onSuccess { sessions = it }.onFailure { error = it.message ?: "couldn't list sessions" }
    }
    fun act(block: suspend () -> Unit) {
        busy = true
        scope.launch { runCatching { block() }.onFailure { error = it.message ?: "failed" }; busy = false }
    }
    AlertDialog(
        onDismissRequest = { vm.skipSessionPick(server) },
        title = { Text("tmux session on $server") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("Which session should the inbox show?", style = MaterialTheme.typography.bodyMedium, color = Tone.Muted)
                val list = sessions
                when {
                    list == null && error == null -> LinearProgressIndicator(Modifier.fillMaxWidth(), color = Tone.Working, trackColor = Tone.Line)
                    list != null && list.isEmpty() -> Text("No sessions yet: create one below.", color = Tone.Text)
                }
                list?.forEach { t ->
                    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).background(Tone.Panel)
                        .clickable(enabled = !busy) { act { vm.chooseSession(server, t.name) } }.padding(12.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Text(t.name, color = Tone.Text, fontFamily = PlexMono, modifier = Modifier.weight(1f))
                        Text("${t.windows} window${if (t.windows == 1) "" else "s"}" + if (t.attached > 0) " · attached" else "",
                            style = MaterialTheme.typography.labelSmall, color = Tone.Muted)
                    }
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    OutlinedTextField(newName, { newName = it }, singleLine = true, label = { Text("New session") },
                        modifier = Modifier.weight(1f))
                    TextButton(enabled = !busy && newName.isNotBlank() && newName.none { it in ".:" },
                        onClick = { act { vm.createSession(server, newName) } }) { Text("Create") }
                }
                error?.let { Text(it, color = Tone.Danger, style = MaterialTheme.typography.bodySmall) }
            }
        },
        confirmButton = {},
        dismissButton = {
            val auto = remember(server) { vm.askedByApp(server) }
            TextButton(onClick = { vm.skipSessionPick(server, forGood = auto) }) { Text(if (auto) "Don't ask again" else "Cancel") }
        },
    )
}

/**
 * Call inside a dialog with text fields: the keyboard resizes the dialog's window instead of panning it.
 * Panned, a tall dialog slid under the keyboard (New window: Create and Cancel hidden) or under the
 * status bar (the key row editor); resized, it fits above the keyboard and its content scrolls.
 */
@Composable
private fun ResizeForKeyboard() {
    val window = (LocalView.current.parent as? DialogWindowProvider)?.window
    SideEffect { window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE) }
}

/** A one-line notice above the composer (connection lost, an agent error; amber for warnings). */
@Composable
private fun Banner(text: String, modifier: Modifier = Modifier, color: Color = Tone.Danger) {
    Text(text, style = MaterialTheme.typography.labelMedium, color = color, maxLines = 2, overflow = TextOverflow.Ellipsis,
        modifier = modifier.fillMaxWidth().background(color.copy(alpha = 0.08f)).padding(horizontal = 16.dp, vertical = 6.dp))
}

@Composable
private fun TextInputDialog(title: String, initial: String, confirm: String, onDismiss: () -> Unit, onConfirm: (String) -> Unit) {
    // Start with the old value selected, so typing replaces it.
    var text by remember { mutableStateOf(TextFieldValue(initial, TextRange(0, initial.length))) }
    val focus = remember { FocusRequester() }
    LaunchedEffect(Unit) { focus.requestFocus() }
    if (LocalLocked.current) return
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = { OutlinedTextField(text, { text = it }, singleLine = true, modifier = Modifier.focusRequester(focus)) },
        confirmButton = { TextButton(onClick = { onConfirm(text.text.trim()) }, enabled = text.text.isNotBlank()) { Text(confirm) } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
private fun NewWindowDialog(vm: Hub, onDismiss: () -> Unit, onCreated: (PaneRef) -> Unit) {
    val servers by vm.servers.collectAsStateWithLifecycle()
    val live = servers.values.filter { it.status is ConnStatus.Connected }.map { it.config.name }
    var server by remember { mutableStateOf(live.firstOrNull()) }
    var cwd by remember { mutableStateOf("~") }
    var cmd by remember { mutableStateOf("") }
    var name by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    if (LocalLocked.current) return
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("New window") },
        text = {
            ResizeForKeyboard()
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    for (s in live) FilterChip(selected = server == s, onClick = { server = s }, label = { Text(s) })
                }
                if (live.isEmpty()) Text("No server connected", color = Tone.Danger)
                DirectoryField(vm, server, cwd) { cwd = it; error = null }
                // Under the field it is usually about (no such folder), not under the keyboard; gone once
                // a field changes.
                error?.let { Text(it, color = Tone.Danger, style = MaterialTheme.typography.bodySmall) }
                OutlinedTextField(cmd, { cmd = it; error = null }, label = { Text("Command (optional)") }, placeholder = { Text("e.g. claude") }, singleLine = true)
                OutlinedTextField(name, { name = it; error = null }, label = { Text("Window name (optional)") }, singleLine = true)
            }
        },
        confirmButton = {
            TextButton(enabled = server != null, onClick = {
                val srv = server ?: return@TextButton
                scope.launch {
                    runCatching { vm.newWindow(srv, cwd.trim(), cmd.trim(), name.trim()) }
                        .onSuccess(onCreated).onFailure { error = it.message }
                }
            }) { Text("Create") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
private fun SplitPaneDialog(vm: Hub, ref: PaneRef, paneCwd: String?, onDismiss: () -> Unit, onCreated: (PaneRef) -> Unit) {
    var direction by remember { mutableStateOf("right") }
    var cwd by remember { mutableStateOf(paneCwd ?: "") }
    var cmd by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    if (LocalLocked.current) return
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Split pane") },
        text = {
            ResizeForKeyboard()
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    FilterChip(selected = direction == "right", onClick = { direction = "right" }, label = { Text("Right") })
                    FilterChip(selected = direction == "below", onClick = { direction = "below" }, label = { Text("Below") })
                }
                DirectoryField(vm, ref.server, cwd) { cwd = it; error = null }
                error?.let { Text(it, color = Tone.Danger, style = MaterialTheme.typography.bodySmall) }
                OutlinedTextField(cmd, { cmd = it; error = null }, label = { Text("Command (optional)") }, placeholder = { Text("e.g. claude") }, singleLine = true)
            }
        },
        confirmButton = {
            TextButton(enabled = !busy, onClick = {
                busy = true
                scope.launch {
                    runCatching { vm.splitPane(ref, direction, cwd.trim().ifEmpty { null }, cmd.trim()) }
                        .onSuccess(onCreated).onFailure { error = it.message ?: "split failed" }
                    busy = false
                }
            }) { Text("Split") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

/** The Directory field: typed by hand, or filled from the server's folder picker (the folder icon). */
@Composable
private fun DirectoryField(vm: Hub, server: String?, value: String, onChange: (String) -> Unit) {
    var picking by remember { mutableStateOf(false) }
    OutlinedTextField(
        value, onChange, label = { Text("Directory") }, singleLine = true, textStyle = monoSmall.copy(fontSize = 14.sp, color = Tone.Text),
        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Next),
        trailingIcon = {
            // Not keyboard-focusable: Tab and Next go on to the next field (a Space on the icon opened the picker).
            IconButton(onClick = { picking = true }, enabled = server != null,
                modifier = Modifier.focusProperties { canFocus = false }.semantics { contentDescription = "Browse folders" }) {
                FolderGlyph(if (server != null) Tone.Working else Tone.Muted)
            }
        },
    )
    if (picking && server != null) FolderPicker(vm, server, pickerStart(value),
        onDismiss = { picking = false }, onPick = { onChange(it); picking = false })
}

/** Browses folders on [server] with `list-dirs`. An error keeps the previous listing. */
@Composable
private fun FolderPicker(vm: Hub, server: String, start: String, onDismiss: () -> Unit, onPick: (String) -> Unit) {
    var listing by remember { mutableStateOf<DirListing?>(null) }
    var listingHidden by remember { mutableStateOf(false) }
    var hidden by remember { mutableStateOf(false) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var job by remember { mutableStateOf<Job?>(null) }
    var newName by remember { mutableStateOf<String?>(null) }  // non-null while the New folder field is open
    var creating by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    fun load(path: String, showHidden: Boolean) {
        job?.cancel()
        loading = true
        job = scope.launch {
            val r = runCatching { vm.listDirs(server, path, showHidden) }
            if (!isActive) return@launch  // superseded by a newer load
            r.onSuccess { listing = it; listingHidden = showHidden; error = null }
                .onFailure { error = it.message ?: "list-dirs failed"; hidden = listingHidden }
            loading = false
        }
    }
    LaunchedEffect(Unit) { load(start, hidden) }
    if (LocalLocked.current) return
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Choose folder") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                // Cut from the start: the end is the folder you are in.
                Text(listing?.path ?: start, style = monoSmall, color = Tone.Muted, maxLines = 1, overflow = TextOverflow.StartEllipsis)
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Hidden folders", style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
                    Switch(checked = hidden, onCheckedChange = { on ->
                        hidden = on
                        load(listing?.path ?: start, on)
                    })
                }
                Box(Modifier.fillMaxWidth().height(2.dp)) {
                    if (loading) LinearProgressIndicator(Modifier.fillMaxWidth(), color = Tone.Working, trackColor = Tone.Line)
                }
                error?.let { Text(it, color = Tone.Danger, style = MaterialTheme.typography.bodySmall) }
                val l = listing
                LazyColumn(Modifier.fillMaxWidth().heightIn(max = 320.dp)) {
                    if (l == null) {
                        // The start path failed: offer the home directory instead.
                        if (error != null) item { FolderRow("~  (home)") { load("~", hidden) } }
                    } else {
                        if (!l.atRoot) item { FolderRow("↑  Up") { load(l.parent, hidden) } }
                        item {
                            val name = newName
                            if (name == null) FolderRow("+  New folder") { newName = "" }
                            else Column(Modifier.padding(vertical = 4.dp)) {
                                // Creates the folder here and opens it; "Choose this folder" then picks it.
                                val problem = folderNameError(name)
                                val focus = remember { FocusRequester() }
                                LaunchedEffect(Unit) { focus.requestFocus() }  // ready to type, keyboard up
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    OutlinedTextField(
                                        value = name, onValueChange = { newName = it }, singleLine = true,
                                        placeholder = { Text("New folder name") }, modifier = Modifier.weight(1f).focusRequester(focus),
                                    )
                                    TextButton(enabled = problem == null && !creating, onClick = {
                                        creating = true
                                        scope.launch {
                                            runCatching { vm.makeDir(server, l.path, name.trim()) }
                                                .onSuccess { newName = null; error = null; load(it, hidden) }
                                                .onFailure { error = it.message ?: "make-dir failed" }
                                            creating = false
                                        }
                                    }) { Text("Create") }
                                }
                                if (problem != null && name.isNotEmpty()) Text(problem, style = MaterialTheme.typography.bodySmall, color = Tone.NeedsYou)
                                TextButton(onClick = { newName = null }) { Text("Cancel new folder") }
                            }
                        }
                        items(l.dirs) { d -> FolderRow("$d/") { load(childPath(l.path, d), hidden) } }
                        if (l.dirs.isEmpty() && !loading) item {
                            Text("No subfolders", style = MaterialTheme.typography.bodySmall, color = Tone.Muted, modifier = Modifier.padding(vertical = 8.dp))
                        }
                    }
                }
                if (l?.truncated == true) Text("Showing the first ${l.dirs.size} folders", style = MaterialTheme.typography.bodySmall, color = Tone.NeedsYou)
            }
        },
        confirmButton = {
            TextButton(enabled = listing != null && !loading, onClick = { listing?.let { onPick(it.path) } }) { Text("Choose this folder") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
private fun FolderRow(label: String, onClick: () -> Unit) {
    Text(label, fontFamily = PlexMono, fontSize = 14.sp, color = Tone.Text, maxLines = 1, overflow = TextOverflow.Ellipsis,
        modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(6.dp)).clickable(onClick = onClick).padding(horizontal = 6.dp, vertical = 10.dp))
}

// ---------------- servers / settings ----------------

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(vm: Hub, onBack: () -> Unit) {
    val servers by vm.servers.collectAsStateWithLifecycle()
    val pub by vm.publicKey.collectAsStateWithLifecycle()
    val watching by vm.watching.collectAsStateWithLifecycle()
    val unreadable by vm.unreadable.collectAsStateWithLifecycle()
    val ctx = LocalContext.current
    val notifyPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) vm.setWatching(true)
    }
    val power = ctx.getSystemService(PowerManager::class.java)
    var unrestricted by remember { mutableStateOf(power.isIgnoringBatteryOptimizations(ctx.packageName)) }
    val requireUnlock by vm.lock.required.collectAsStateWithLifecycle()
    var lockAvailable by remember { mutableStateOf(vm.lock.available()) }
    LifecycleResumeEffect(Unit) {
        unrestricted = power.isIgnoringBatteryOptimizations(ctx.packageName)
        lockAvailable = vm.lock.available()
        onPauseOrDispose { }
    }
    Scaffold(
        containerColor = Tone.Ink,
        topBar = {
            TopAppBar(
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") } },
                title = { Text("Servers", style = MaterialTheme.typography.titleLarge) },
                colors = TopAppBarDefaults.topAppBarColors(containerColor = Tone.Ink),
            )
        },
    ) { pad ->
        LazyColumn(Modifier.padding(pad).fillMaxSize(), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (unreadable.isNotEmpty()) item {
                // SecureStore moved the file aside (<name>.enc.bad) and started without it.
                val what = unreadable.map { if (it == "hostkeys") "host-key pins" else if (it == "servers") "server list" else it }
                Text("The saved ${what.joinToString(" and ")} couldn't be decrypted (damaged, or its key is gone), so the app started without " +
                    (if (what.size == 1) "it" else "them") + "." +
                    (if ("hostkeys" in unreadable) " Servers are refused until you tap Forget host key on their card: check the fingerprint pinned after that." else ""),
                    style = MaterialTheme.typography.bodySmall, color = Tone.Danger,
                    modifier = Modifier.fillMaxWidth().background(Tone.Danger.copy(alpha = 0.08f), RoundedCornerShape(10.dp)).padding(12.dp))
            }
            item { SectionTitle("Your servers") }
            items(servers.values.toList(), key = { it.config.name }) { s -> ServerCard(vm, s, servers.keys) }
            item { AddServerCard(vm, servers.keys) }
            item { SectionTitle("This phone's key") }
            item {
                Panel {
                    Text("Add it to ~/.ssh/authorized_keys on each server.", style = MaterialTheme.typography.bodySmall, color = Tone.Muted)
                    SelectionContainer {
                        Text(pub ?: "…", fontFamily = PlexMono, fontSize = 11.sp, lineHeight = 15.sp, color = Tone.Text,
                            modifier = Modifier.fillMaxWidth().background(Tone.Ink, RoundedCornerShape(8.dp)).padding(10.dp))
                    }
                    TextButton(onClick = {
                        val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                        cm.setPrimaryClip(ClipData.newPlainText("ssh key", pub ?: ""))
                    }, contentPadding = PaddingValues(horizontal = 0.dp)) { Text("Copy key") }
                }
            }
            item { SectionTitle("Notifications") }
            item {
                Panel {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text("Background notifications", style = MaterialTheme.typography.titleSmall)
                                Text("Stay connected while the app is closed, and notify when an agent needs you or finishes.",
                                    style = MaterialTheme.typography.bodySmall, color = Tone.Muted)
                            }
                            Switch(checked = watching, onCheckedChange = { on ->
                                val granted = ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) ==
                                    PackageManager.PERMISSION_GRANTED
                                if (on && !granted) notifyPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
                                else vm.setWatching(on)
                            })
                        }
                        Text(
                            if (unrestricted) "Battery use is unrestricted, so the connection survives sleep."
                            else "Battery use is optimized. Android may cut the connection while the phone sleeps.",
                            style = MaterialTheme.typography.bodySmall, color = if (unrestricted) Tone.Ready else Tone.NeedsYou,
                        )
                        if (!unrestricted) TextButton(onClick = {
                            ctx.startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                                Uri.parse("package:${ctx.packageName}")))
                        }, contentPadding = PaddingValues(horizontal = 0.dp)) { Text("Allow unrestricted battery") }
                }
            }
            item { SectionTitle("App lock") }
            item {
                Panel {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text("Require unlock", style = MaterialTheme.typography.titleSmall)
                            Text("Ask for your fingerprint, face or screen lock when the app opens, and after 5 minutes away. Notifications keep working while it's locked.",
                                style = MaterialTheme.typography.bodySmall, color = Tone.Muted)
                        }
                        Switch(checked = requireUnlock, onCheckedChange = { vm.lock.setRequired(it) })
                    }
                    if (requireUnlock && !lockAvailable) Text("This phone has no screen lock, so the app can't lock. Set one in Android's settings.",
                        style = MaterialTheme.typography.bodySmall, color = Tone.NeedsYou)
                }
            }
        }
    }
}

@Composable
private fun ServerFields(
    name: String, onName: (String) -> Unit,
    host: String, onHost: (String) -> Unit,
    user: String, onUser: (String) -> Unit,
    port: String, onPort: (String) -> Unit,
) {
    OutlinedTextField(name, onName, label = { Text("Name") }, singleLine = true, modifier = Modifier.fillMaxWidth())
    OutlinedTextField(host, onHost, label = { Text("Host or IP") }, singleLine = true, modifier = Modifier.fillMaxWidth(),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, autoCorrectEnabled = false))
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        OutlinedTextField(user, onUser, label = { Text("User") }, singleLine = true, modifier = Modifier.weight(1f),
            keyboardOptions = KeyboardOptions(autoCorrectEnabled = false, capitalization = KeyboardCapitalization.None))
        OutlinedTextField(port, onPort, label = { Text("Port") }, singleLine = true, modifier = Modifier.weight(0.6f),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number))
    }
}

@Composable
private fun SectionTitle(text: String) {
    Text(text, style = MaterialTheme.typography.titleSmall, color = Tone.Muted, modifier = Modifier.padding(top = 14.dp, bottom = 2.dp, start = 2.dp))
}

@Composable
private fun Panel(content: @Composable ColumnScope.() -> Unit) {
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(Tone.Panel).padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
        content = content,
    )
}

@Composable
private fun ServerCard(vm: Hub, s: ServerState, names: Set<String>) {
    var editing by remember { mutableStateOf(false) }
    var name by remember(s.config) { mutableStateOf(s.config.name) }
    var host by remember(s.config) { mutableStateOf(s.config.host) }
    var port by remember(s.config) { mutableStateOf(s.config.port.toString()) }
    var user by remember(s.config) { mutableStateOf(s.config.user) }
    var fp by remember(s.config) { mutableStateOf(vm.hostKeys.pinned(s.config.host, s.config.port)) }
    var confirmDelete by remember { mutableStateOf(false) }
    val error = serverFormError(name, host, user, port, names - s.config.name)
    val changed = name.trim() != s.config.name || host.trim() != s.config.host || user.trim() != s.config.user ||
        port.trim() != s.config.port.toString()
    val dot = when (s.status) {
        is ConnStatus.Connected -> if (s.status.outdated()) Tone.NeedsYou else Tone.Ready
        ConnStatus.Connecting -> Tone.Working
        is ConnStatus.Failed -> Tone.Danger
        ConnStatus.Idle -> Tone.Muted
    }
    Panel {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(8.dp).background(dot, CircleShape))
            Spacer(Modifier.size(10.dp))
            Column(Modifier.weight(1f)) {
                Text(s.config.name, style = MaterialTheme.typography.titleMedium, color = Tone.Text)
                Text("${s.config.user}@${s.config.host}:${s.config.port}", style = monoSmall, color = Tone.Muted,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            Switch(checked = s.config.enabled, onCheckedChange = { vm.updateServer(s.config.name, s.config.copy(enabled = it)) })
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(statusText(s.status), style = MaterialTheme.typography.bodySmall,
                color = when {
                    s.status is ConnStatus.Failed -> Tone.Danger
                    s.status.outdated() -> Tone.NeedsYou
                    else -> Tone.Muted
                }, maxLines = 2,
                overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
            TextButton(onClick = { editing = !editing }) { Text(if (editing) "Done" else "Edit") }
        }
        if (editing) {
            ServerFields(name, { name = it }, host, { host = it }, user, { user = it }, port, { port = it })
            if (changed && error != null) Text(error, color = Tone.Danger, style = MaterialTheme.typography.bodySmall)
            Text("Host key ${fp ?: "not pinned yet"}", style = monoSmall, color = Tone.Muted)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Button(enabled = changed && error == null, onClick = {
                    vm.updateServer(s.config.name, s.config.copy(name = name.trim(), host = host.trim(), user = user.trim(), port = port.trim().toInt()))
                    editing = false
                }) { Text("Save") }
                if (fp != null) TextButton(onClick = {
                    vm.hostKeys.forget(s.config.host, s.config.port)
                    fp = null
                    // A mismatch stopped the retries: connect again now, pinning the key it sees.
                    vm.reconnect(s.config.name)
                }) { Text("Forget host key") }
                Spacer(Modifier.weight(1f))
                TextButton(onClick = { confirmDelete = true }) { Text("Delete", color = Tone.Danger) }
            }
        }
    }
    if (confirmDelete && !LocalLocked.current) AlertDialog(
        onDismissRequest = { confirmDelete = false },
        title = { Text("Delete ${s.config.name}?") },
        text = { Text("The app forgets this server. Nothing on the server changes.") },
        confirmButton = { TextButton(onClick = { confirmDelete = false; vm.removeServer(s.config.name) }) { Text("Delete", color = Tone.Danger) } },
        dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("Cancel") } },
    )
}

@Composable
private fun AddServerCard(vm: Hub, names: Set<String>) {
    var open by remember { mutableStateOf(names.isEmpty()) }
    var name by remember { mutableStateOf("") }
    var host by remember { mutableStateOf("") }
    var user by remember { mutableStateOf("") }
    var port by remember { mutableStateOf("22") }
    var tried by remember { mutableStateOf(false) }
    if (!open) {
        OutlinedButton(onClick = { open = true }, modifier = Modifier.fillMaxWidth().height(48.dp),
            border = BorderStroke(1.dp, Tone.Line)) {
            Icon(Icons.Default.Add, contentDescription = null, modifier = Modifier.size(18.dp))
            Spacer(Modifier.size(8.dp))
            Text("Add server")
        }
        return
    }
    val error = serverFormError(name, host, user, port, names)
    Panel {
        run {
            Text("New server", style = MaterialTheme.typography.titleMedium)
            Text("The server needs tmux, python3 and the helper at ~/.local/bin/tdroid-agent, and this phone's key in authorized_keys.",
                style = MaterialTheme.typography.bodySmall, color = Tone.Muted)
            ServerFields(name, { name = it }, host, { host = it }, user, { user = it }, port, { port = it })
            if (tried && error != null) Text(error, color = Tone.Danger, style = MaterialTheme.typography.bodySmall)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Button(onClick = {
                    tried = true
                    if (error == null && vm.addServer(ServerConfig(name.trim(), host.trim(), port.trim().toInt(), user.trim()))) {
                        name = ""; host = ""; user = ""; port = "22"; tried = false; open = false
                    }
                }) { Text("Add") }
                if (names.isNotEmpty()) TextButton(onClick = { open = false; tried = false }) { Text("Cancel") }
            }
        }
    }
}
