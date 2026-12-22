package io.github.max1340.fb2repair

import android.annotation.SuppressLint
import android.app.Notification
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.os.PowerManager
import android.util.Log
import androidx.core.app.NotificationChannelCompat
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import io.github.max1340.fb2repair.data.LibraryState
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

/** Держит приложение живым, пока чинятся книги: экран погашен или открыто другое приложение. */
class RepairService : Service() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val library get() = (application as App).library
    private var watch: Job? = null
    private var lock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == STOP) library.stopRepair()
        ServiceCompat.startForeground(
            this, PROGRESS_ID, progress(shown(library.state.value)), ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC,
        )
        if (watch == null) {
            lock = getSystemService(PowerManager::class.java)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "fb2repair:repair").apply { acquire(LIMIT_MS) }
            watch = scope.launch {
                library.state.map { if (it.running) shown(it) else null }.distinctUntilChanged().collect {
                    if (it == null) {
                        delay(3000)  // процессор не должен уснуть раньше, чем придёт итог запуска
                        if (!library.state.value.running) finish()
                    } else {
                        post(PROGRESS_ID, progress(it))
                        delay(1000)  // чаще система всё равно не показывает
                    }
                }
            }
        }
        return START_NOT_STICKY
    }

    /** Android даёт фоновой работе такого типа 6 часов в сутки. Сделанное сохранено, книга продолжится с того же места. */
    override fun onTimeout(startId: Int, fgsType: Int) {
        library.stopRepair()
        post(RESULT_ID, result(getString(R.string.notice_timeout_title), getString(R.string.notice_timeout_text)))
        finish()
    }

    override fun onDestroy() {
        scope.cancel()
        lock?.let { if (it.isHeld) it.release() }
        super.onDestroy()
    }

    private fun finish() {
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private data class Shown(val title: String, val percent: Int)

    private fun shown(s: LibraryState): Shown {
        val active = s.queue.filter { it.status == "running" }
        return Shown(active.singleOrNull()?.title ?: getString(R.string.notice_running), s.progress.percent)
    }

    private fun progress(s: Shown): Notification = NotificationCompat.Builder(this, PROGRESS)
        .setSmallIcon(R.drawable.ic_notice)
        .setContentTitle(s.title)
        .setContentText(getString(R.string.percent, s.percent))
        .setProgress(100, s.percent, false)
        .setOngoing(true)
        .setOnlyAlertOnce(true)
        .setCategory(NotificationCompat.CATEGORY_PROGRESS)
        .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
        .setContentIntent(openApp(this))
        .addAction(
            0, getString(R.string.queue_stop),
            PendingIntent.getService(
                this, 1, Intent(this, RepairService::class.java).setAction(STOP), PendingIntent.FLAG_IMMUTABLE,
            ),
        )
        .build()

    private fun post(id: Int, notification: Notification) = post(this, id, notification)

    private fun result(title: String, text: String) = result(this, title, text)

    companion object {
        private const val TAG = "RepairService"
        private const val STOP = "stop"
        private const val PROGRESS = "progress"
        private const val RESULTS = "results"
        private const val PROGRESS_ID = 1
        private const val RESULT_ID = 2
        private const val LIMIT_MS = 6 * 60 * 60 * 1000L

        fun createChannels(context: Context) = NotificationManagerCompat.from(context).createNotificationChannelsCompat(
            listOf(
                NotificationChannelCompat.Builder(PROGRESS, NotificationManagerCompat.IMPORTANCE_LOW)
                    .setName(context.getString(R.string.channel_progress)).setShowBadge(false).build(),
                NotificationChannelCompat.Builder(RESULTS, NotificationManagerCompat.IMPORTANCE_DEFAULT)
                    .setName(context.getString(R.string.channel_results)).build(),
            )
        )

        fun start(context: Context) {
            try {
                ContextCompat.startForegroundService(context, Intent(context, RepairService::class.java))
            } catch (e: IllegalStateException) {
                // Повтор после сброса лимита может начаться, когда приложение свёрнуто: из фона службу запустить нельзя.
                Log.w(TAG, "start refused", e)
            }
        }

        fun showResult(context: Context, title: String, text: String) = post(context, RESULT_ID, result(context, title, text))

        fun clearResult(context: Context) = NotificationManagerCompat.from(context).cancel(RESULT_ID)

        private fun result(context: Context, title: String, text: String): Notification =
            NotificationCompat.Builder(context, RESULTS)
                .setSmallIcon(R.drawable.ic_notice)
                .setContentTitle(title)
                .setContentText(text)
                .setStyle(NotificationCompat.BigTextStyle().bigText(text))
                .setAutoCancel(true)
                .setContentIntent(openApp(context))
                .build()

        // Без разрешения система просто не показывает уведомление, работа от этого не зависит.
        @SuppressLint("MissingPermission")
        private fun post(context: Context, id: Int, notification: Notification) {
            val manager = NotificationManagerCompat.from(context)
            if (manager.areNotificationsEnabled()) manager.notify(id, notification)
        }

        private fun openApp(context: Context): PendingIntent = PendingIntent.getActivity(
            context, 0,
            Intent(context, MainActivity::class.java).setAction(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER),
            PendingIntent.FLAG_IMMUTABLE,
        )
    }
}
