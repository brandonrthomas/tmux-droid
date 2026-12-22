package dev.tmuxdroid

import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.biometric.BiometricPrompt
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.UriHandler
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.fragment.app.FragmentActivity
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavBackStackEntry
import androidx.navigation.NavController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController

/** A FragmentActivity because BiometricPrompt needs one. */
class MainActivity : FragmentActivity() {
    private val hub get() = (application as TdroidApp).hub

    private lateinit var prompt: BiometricPrompt
    private var prompting = false
    /** Show the prompt by itself once per lock; after a cancel the user taps Unlock. */
    private var autoPrompt = false
    private val lockError = MutableStateFlow<String?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        // BiometricPrompt must be created in onCreate.
        prompt = BiometricPrompt(this, mainExecutor, object : BiometricPrompt.AuthenticationCallback() {
            override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                prompting = false
                lockError.value = null
                hub.lock.unlocked()
            }

            override fun onAuthenticationError(errorCode: Int, errString: CharSequence) {
                prompting = false
                val cancelled = errorCode == BiometricPrompt.ERROR_USER_CANCELED ||
                    errorCode == BiometricPrompt.ERROR_NEGATIVE_BUTTON || errorCode == BiometricPrompt.ERROR_CANCELED
                lockError.value = if (cancelled) null else errString.toString()
                // The screen lock was removed since start: same rule as at start, nothing to check against.
                if (!hub.lock.available()) hub.lock.unlocked()
            }
            // onAuthenticationFailed (a finger that didn't match): the system prompt stays up.
        })
        // On a recreation (rotation, theme change) the launch intent is the old one: it was handled.
        if (savedInstanceState == null) handleIntent(intent)
        setContent {
            TdroidTheme {
                val nav = rememberNavController()
                val pending by hub.pendingNav.collectAsStateWithLifecycle()
                val locked by hub.lock.locked.collectAsStateWithLifecycle()
                val lockRequired by hub.lock.required.collectAsStateWithLifecycle()
                // With the lock on, the recent-apps thumbnail must not show the last screen.
                LaunchedEffect(lockRequired) {
                    if (Build.VERSION.SDK_INT >= 33) setRecentsScreenshotEnabled(!lockRequired)
                }
                val error by lockError.collectAsStateWithLifecycle()
                // Nothing is composed before the first unlock. After that the screens stay composed
                // (drafts, scroll, back stack survive) but are hidden while locked; their dialogs and
                // menus, which open in windows of their own, leave composition (LocalLocked).
                var opened by rememberSaveable { mutableStateOf(false) }
                LaunchedEffect(locked) { if (!locked) opened = true }
                val focus = LocalFocusManager.current
                LaunchedEffect(locked) { if (locked) focus.clearFocus(force = true) }  // drops the keyboard too
                LaunchedEffect(pending, locked) {
                    if (locked) return@LaunchedEffect  // a notification tap waits for the unlock
                    val ref = pending ?: return@LaunchedEffect
                    // On a cold start this runs before NavHost has put "inbox" on the back stack,
                    // and a navigate() then gets lost; wait for the stack to exist first.
                    snapshotFlow { nav.currentBackStackEntry }.first { it != null }
                    hub.pendingNav.value = null
                    // Already on screen: a second entry for the same pane would find it open, and the first
                    // one's disposal would then close it, leaving a thread that sends but never updates.
                    if (hub.open.value == ref) return@LaunchedEffect
                    nav.navigate(threadRoute(ref)) { popUpTo("inbox") }
                }
                Box(Modifier.fillMaxSize().background(Tone.Ink)) {
                    if (opened || !locked) {
                        Box(if (locked) Modifier.fillMaxSize().alpha(0f).clearAndSetSemantics { } else Modifier.fillMaxSize()) {
                            CompositionLocalProvider(LocalLocked provides locked, LocalUriHandler provides uriHandler) {
                            NavHost(nav, startDestination = "inbox") {
                                composable("inbox") {
                                    InboxScreen(
                                        hub,
                                        onOpen = { ref -> nav.navigate(threadRoute(ref)) },
                                        onSettings = { nav.navigate("settings") },
                                    )
                                }
                                composable("thread/{server}/{pane}") { entry ->
                                    val ref = PaneRef(
                                        entry.arguments?.getString("server") ?: "",
                                        entry.arguments?.getString("pane") ?: "",
                                    )
                                    ThreadScreen(hub, ref, onBack = { popFrom(nav, entry) }, onOpen = { nav.navigate(threadRoute(it)) })
                                }
                                composable("settings") { entry -> SettingsScreen(hub, onBack = { popFrom(nav, entry) }) }
                            }
                            }
                        }
                    }
                    if (locked) {
                        // Composed fresh on each lock, so it is the newest back callback and wins over
                        // the hidden screens' own.
                        BackHandler { finish() }
                        LockScreen(error, onUnlock = ::authenticate)
                    }
                }
            }
        }
    }

    /**
     * Opens a tapped link. Compose's default handler only catches a missing browser; anything else a
     * link could throw (a file: URI's FileUriExposedException, a SecurityException) would end the app.
     * Only http(s) links go to the browser (isWebUrl); this checks again and swallows any failure. A
     * file link opens the file from the open thread's server (Hub.openFileLink).
     */
    private val uriHandler = object : UriHandler {
        override fun openUri(uri: String) {
            if (isFileLink(uri)) return hub.openFileLink(uri)
            if (!isWebUrl(uri)) return
            runCatching {
                startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(uri)).addCategory(Intent.CATEGORY_BROWSABLE))
            }.onFailure { hub.reportError("Can't open the link (${it.javaClass.simpleName})") }
        }
    }

    private fun authenticate() {
        if (prompting) return
        prompting = true
        lockError.value = null
        val info = BiometricPrompt.PromptInfo.Builder()
            .setTitle("Unlock tmux-droid")
            .setAllowedAuthenticators(AppLock.AUTHENTICATORS)
            .build()
        runCatching { prompt.authenticate(info) }.onFailure {
            prompting = false
            lockError.value = it.message ?: "Can't show the unlock prompt"
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIntent(intent)
    }

    /** A notification tap carries the pane to open. */
    private fun handleIntent(intent: Intent?) {
        val server = intent?.getStringExtra(EXTRA_SERVER) ?: return
        val pane = intent.getStringExtra(EXTRA_PANE) ?: return
        hub.pendingNav.value = PaneRef(server, pane)
    }

    override fun onStart() {
        super.onStart()
        hub.lock.onForeground()
        if (hub.lock.locked.value && !prompting) autoPrompt = true
        hub.restoreWatching()
        hub.activityStarted()
    }

    override fun onResume() {
        super.onResume()
        if (autoPrompt && hub.lock.locked.value) {
            autoPrompt = false
            authenticate()
        }
    }

    override fun onStop() {
        super.onStop()
        hub.lock.onBackground()
        hub.activityStopped()
    }

    private fun threadRoute(ref: PaneRef) = "thread/${Uri.encode(ref.server)}/${Uri.encode(ref.pane)}"

    /**
     * Back from [entry]'s screen, only while it is the top one. A second Back tap on a screen still
     * fading out (or a kill-pane reply landing after Back) popped the inbox too: an empty back stack
     * draws nothing, and the activity, only moved to the back by the next Back, came back blank.
     */
    private fun popFrom(nav: NavController, entry: NavBackStackEntry) {
        if (nav.currentBackStackEntry == entry) nav.popBackStack()
    }
}

@Composable
private fun LockScreen(error: String?, onUnlock: () -> Unit) {
    Column(
        Modifier.fillMaxSize().background(Tone.Ink)
            // Swallow every touch, so none reaches the hidden screens underneath.
            .pointerInput(Unit) { awaitPointerEventScope { while (true) awaitPointerEvent().changes.forEach { it.consume() } } }
            .systemBarsPadding().padding(32.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp, Alignment.CenterVertically),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Icon(Icons.Default.Lock, contentDescription = null, tint = Tone.Muted, modifier = Modifier.size(40.dp))
        Text("tmux-droid is locked", style = MaterialTheme.typography.titleMedium, color = Tone.Text)
        if (error != null) {
            Text(error, style = MaterialTheme.typography.bodySmall, color = Tone.Danger, textAlign = TextAlign.Center)
        }
        Button(onClick = onUnlock) { Text("Unlock") }
    }
}
