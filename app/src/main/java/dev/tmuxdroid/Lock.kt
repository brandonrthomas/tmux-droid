package dev.tmuxdroid

import android.content.Context
import android.content.SharedPreferences
import android.os.SystemClock
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricManager.Authenticators.BIOMETRIC_STRONG
import androidx.biometric.BiometricManager.Authenticators.DEVICE_CREDENTIAL
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/**
 * The app lock: UI only. The activity shows a locked screen and BiometricPrompt on a cold start and
 * when it comes back after more than [GRACE_MS] away. Connections and notifications carry on while locked.
 * The time lives in memory, so a new process always starts locked.
 */
class AppLock(context: Context, private val prefs: SharedPreferences) {
    private val app = context.applicationContext
    private val _required = MutableStateFlow(prefs.getBoolean(PREF, true))
    /** The "Require unlock" switch (default on). */
    val required: StateFlow<Boolean> = _required
    private val _locked = MutableStateFlow(_required.value && available())
    val locked: StateFlow<Boolean> = _locked

    /** elapsedRealtime when the UI was last seen unlocked (unlocked, or left while unlocked); 0 = never. */
    private var lastUnlocked = 0L

    /** False when the phone has no screen lock or biometric to check against; the app then can't lock. */
    fun available(): Boolean =
        BiometricManager.from(app).canAuthenticate(AUTHENTICATORS) == BiometricManager.BIOMETRIC_SUCCESS

    /** Activity onStart. */
    fun onForeground() {
        if (!_required.value || !available()) {
            _locked.value = false
            return
        }
        if (lastUnlocked == 0L || SystemClock.elapsedRealtime() - lastUnlocked > GRACE_MS) _locked.value = true
    }

    /** Activity onStop. The grace period counts from leaving, not from the last prompt. */
    fun onBackground() {
        if (!_locked.value) lastUnlocked = SystemClock.elapsedRealtime()
    }

    fun unlocked() {
        lastUnlocked = SystemClock.elapsedRealtime()
        _locked.value = false
    }

    fun setRequired(on: Boolean) {
        prefs.edit().putBoolean(PREF, on).apply()
        _required.value = on
        // Turning it on happens on an unlocked screen: start the grace period now.
        if (on) lastUnlocked = SystemClock.elapsedRealtime() else _locked.value = false
    }

    companion object {
        const val AUTHENTICATORS = BIOMETRIC_STRONG or DEVICE_CREDENTIAL
        const val GRACE_MS = 5 * 60_000L  // was 60 s until 2026-11-10
        private const val PREF = "requireUnlock"
    }
}
