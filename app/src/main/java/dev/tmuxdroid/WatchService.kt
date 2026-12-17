package dev.tmuxdroid

import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder

/**
 * Foreground service whose only job is keeping the process (and the Hub's SSH connections)
 * alive while no activity is visible. The Hub does the work; agents run in background mode.
 */
class WatchService : Service() {
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        try {
            startForeground(
                Notifier.SERVICE_ID,
                Notifier(this).serviceNotification(),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE,
            )
        } catch (e: Exception) {
            // e.g. a sticky restart while Android won't allow a foreground start: give up quietly;
            // the next app launch starts it again.
            stopSelf()
            return START_NOT_STICKY
        }
        // Started at boot or by a sticky restart there is no activity to connect: do it here.
        (application as TdroidApp).hub.startBackground()
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
