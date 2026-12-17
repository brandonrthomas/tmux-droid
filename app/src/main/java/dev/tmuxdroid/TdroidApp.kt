package dev.tmuxdroid

import android.app.Application

class TdroidApp : Application() {
    lateinit var hub: Hub
        private set

    override fun onCreate() {
        super.onCreate()
        installBouncyCastle()
        hub = Hub(this)
        // Don't start WatchService here: Android 12+ refuses startForegroundService() from
        // Application.onCreate (the app isn't "foreground" yet) and the throw kills the app.
        // MainActivity.onStart and BootReceiver start it; START_STICKY covers process restarts.
    }

    /** Any level, the UI going to the background (TRIM_MEMORY_UI_HIDDEN) included: drop decoded images. */
    override fun onTrimMemory(level: Int) {
        super.onTrimMemory(level)
        if (::hub.isInitialized) hub.trimMemory()
    }
}
