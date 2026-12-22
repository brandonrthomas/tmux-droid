package dev.tmuxdroid

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent

const val EXTRA_SERVER = "dev.tmuxdroid.SERVER"
const val EXTRA_PANE = "dev.tmuxdroid.PANE"

/** Per-pane notifications ("X needs you" / "X finished"); one per pane, replaced on update. */
class Notifier(private val context: Context) {
    private val nm = context.getSystemService(NotificationManager::class.java)

    init {
        nm.createNotificationChannel(
            NotificationChannel(PANES, "Pane alerts", NotificationManager.IMPORTANCE_HIGH)
                .apply { description = "An agent pane (Claude, Codex, agy, pi) needs you or finished its turn" }
        )
        nm.createNotificationChannel(
            NotificationChannel(SERVICE, "Background connection", NotificationManager.IMPORTANCE_MIN)
                .apply { description = "Shown while tmux-droid watches your servers" }
        )
    }

    private fun id(ref: PaneRef) = "${ref.server}/${ref.pane}".hashCode()

    fun post(ref: PaneRef, title: String, text: String) {
        val open = Intent(context, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            .putExtra(EXTRA_SERVER, ref.server)
            .putExtra(EXTRA_PANE, ref.pane)
        val pi = PendingIntent.getActivity(
            context, id(ref), open, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val n = Notification.Builder(context, PANES)
            .setSmallIcon(android.R.drawable.stat_notify_chat)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setContentIntent(pi)
            .setAutoCancel(true)
            .setCategory(Notification.CATEGORY_MESSAGE)
            .build()
        nm.notify(id(ref), n)
    }

    fun cancel(ref: PaneRef) = nm.cancel(id(ref))

    fun cancelAll() = nm.activeNotifications
        .filter { it.notification.channelId == PANES }
        .forEach { nm.cancel(it.id) }

    fun serviceNotification(): Notification {
        val pi = PendingIntent.getActivity(
            context, 0, Intent(context, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE
        )
        return Notification.Builder(context, SERVICE)
            .setSmallIcon(android.R.drawable.stat_notify_sync_noanim)
            .setContentTitle("Watching tmux panes")
            .setContentText("You'll be notified when an agent pane needs you")
            .setContentIntent(pi)
            .setOngoing(true)
            .build()
    }

    companion object {
        const val PANES = "panes"
        const val SERVICE = "service"
        const val SERVICE_ID = 1
    }
}
