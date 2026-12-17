package dev.tmuxdroid

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * Restarts [WatchService] after a reboot or an app update when background notifications are on,
 * so alerts work before the app is opened. Both broadcasts may start a foreground service on Android 12+.
 */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED && intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        val hub = (context.applicationContext as TdroidApp).hub
        if (!hub.watching.value) return
        runCatching { context.startForegroundService(Intent(context, WatchService::class.java)) }
    }
}
