package com.musehermes.app

import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.SystemClock
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

/**
 * v1.3.3 — background reply notifications.
 *
 * No WorkManager AAR is vendored in manual_deps (and the manual build
 * cannot fetch one), so the periodic check is AlarmManager +
 * BroadcastReceiver: an inexact 15-minute alarm, battery-friendly,
 * rescheduled on boot. The check polls the bridge's /api/messages
 * (Bearer token, same as the WebView interceptor — the token never
 * leaves the bridge host), finds the latest assistant reply, and posts
 * ONE notification per genuinely new reply, only while the app is
 * backgrounded:
 * - MainActivity marks the latest reply "seen" on every onResume, so a
 *   reply the user already read never notifies.
 * - The receiver stores the last notified id, so the same reply is
 *   never notified twice — even across reboots (SharedPreferences).
 * - If the app is in the foreground (MainActivity.isInForeground),
 *   the check does nothing at all.
 * - On Android 13+ without the POST_NOTIFICATIONS grant, notify() is
 *   skipped silently — no crash, no spam, no re-ask.
 *
 * Latency note: the check runs at most every ~15 min, so a reply can
 * notify up to ~15 min after it arrives. That is the deliberate
 * battery/robustness trade-off of the periodic check (the in-app chat
 * still polls every 5 s while open).
 */
class MessageCheckReceiver : BroadcastReceiver() {

    data class LatestAssistant(val id: String, val text: String, val agent: String)

    override fun onReceive(context: Context, intent: Intent?) {
        try {
            when (intent?.action) {
                Intent.ACTION_BOOT_COMPLETED -> {
                    // Re-arm the periodic check after a reboot.
                    try { schedule(context.applicationContext) } catch (_: Throwable) { }
                }
                ACTION_CHECK -> {
                    Thread({
                        try { checkAndNotify(context.applicationContext) } catch (_: Throwable) { }
                    }, "msg-check").start()
                }
            }
        } catch (_: Throwable) { }
    }

    companion object {
        const val ACTION_CHECK = "com.musehermes.app.ACTION_CHECK_MESSAGES"
        private const val CHECK_INTERVAL_MS = 15L * 60 * 1000  // 15 min
        private const val CHANNEL_ID = "musehermes_replies"
        private const val NOTIFICATION_ID = 1001
        private const val PREFS = "musehermes"

        /** Idempotent: cancels any previous alarm, then sets the new one. */
        fun schedule(context: Context) {
            try {
                val am = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
                val pi = checkPendingIntent(context)
                try { am.cancel(pi) } catch (_: Throwable) { }
                am.setInexactRepeating(
                    AlarmManager.ELAPSED_REALTIME_WAKEUP,
                    SystemClock.elapsedRealtime() + CHECK_INTERVAL_MS,
                    CHECK_INTERVAL_MS,
                    pi
                )
            } catch (_: Throwable) { }
        }

        private fun checkPendingIntent(context: Context): PendingIntent {
            val intent = Intent(context, MessageCheckReceiver::class.java).apply {
                action = ACTION_CHECK
            }
            return PendingIntent.getBroadcast(
                context, 0, intent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )
        }

        /**
         * Fetch the latest assistant message from the bridge, or null
         * when there is none / the bridge is unreachable. Reads the
         * bridge URL from the same SharedPreferences MainActivity
         * writes (last_bridge_url) — never a baked URL. The Bearer
         * token goes only to that bridge host, over HTTPS, no
         * redirects followed.
         */
        fun fetchLatestAssistant(context: Context): LatestAssistant? {
            var conn: HttpURLConnection? = null
            try {
                val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                val base = prefs.getString("last_bridge_url", null)?.trim()?.trimEnd('/')
                    ?: return null
                if (!base.startsWith("https://")) return null
                val url = URL("$base/api/messages")
                conn = url.openConnection() as HttpURLConnection
                conn.requestMethod = "GET"
                conn.instanceFollowRedirects = false
                conn.connectTimeout = 10_000
                conn.readTimeout = 10_000
                conn.setRequestProperty("Authorization", "Bearer ${BuildConfig.BRIDGE_TOKEN}")
                conn.connect()
                if (conn.responseCode != 200) return null
                val body = conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
                val messages = JSONObject(body).optJSONArray("messages") ?: return null
                for (i in messages.length() - 1 downTo 0) {
                    val m = messages.optJSONObject(i) ?: continue
                    if (m.optString("role") != "assistant") continue
                    val id = m.optString("id", "")
                    if (id.isBlank()) continue
                    return LatestAssistant(
                        id = id,
                        text = m.optString("text", ""),
                        agent = m.optString("agent", "")
                    )
                }
                return null
            } catch (_: Throwable) {
                return null
            } finally {
                try { conn?.disconnect() } catch (_: Throwable) { }
            }
        }

        private fun checkAndNotify(context: Context) {
            try {
                // Foreground: the user is looking at the chat — never notify.
                if (MainActivity.isInForeground) return
                // Android 13+: no grant, no notification (and no crash).
                if (Build.VERSION.SDK_INT >= 33 &&
                    ContextCompat.checkSelfPermission(
                        context, android.Manifest.permission.POST_NOTIFICATIONS
                    ) != PackageManager.PERMISSION_GRANTED
                ) return
                val latest = fetchLatestAssistant(context) ?: return
                val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                val seen = prefs.getString("last_seen_assistant_id", null)
                val notified = prefs.getString("last_notified_assistant_id", null)
                // Seen in the app, or already notified: genuinely nothing new.
                if (latest.id == seen || latest.id == notified) return
                postNotification(context, latest)
                prefs.edit().putString("last_notified_assistant_id", latest.id).apply()
            } catch (_: Throwable) { }
        }

        private fun postNotification(context: Context, latest: LatestAssistant) {
            try {
                val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
                    ?: return
                if (Build.VERSION.SDK_INT >= 26) {
                    val channel = NotificationChannel(
                        CHANNEL_ID,
                        "ردود muse_Hermes",
                        NotificationManager.IMPORTANCE_DEFAULT
                    ).apply { description = "تنبيه عند وصول رد جديد من السيرفر" }
                    try { nm.createNotificationChannel(channel) } catch (_: Throwable) { }
                }
                val openIntent = Intent(context, MainActivity::class.java).apply {
                    flags = Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP
                }
                val pi = PendingIntent.getActivity(
                    context, 0, openIntent,
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
                )
                val snippet = latest.text.replace('\n', ' ').replace('\r', ' ')
                    .trim().take(120).ifBlank { "وصل رد جديد" }
                val title = latest.agent.trim().ifBlank { "muse_Hermes" }
                val notification = NotificationCompat.Builder(context, CHANNEL_ID)
                    .setSmallIcon(R.mipmap.ic_launcher)
                    .setContentTitle(title)
                    .setContentText(snippet)
                    .setStyle(NotificationCompat.BigTextStyle().bigText(latest.text.trim().take(500)))
                    .setContentIntent(pi)
                    .setAutoCancel(true)
                    .setPriority(NotificationCompat.PRIORITY_DEFAULT)
                    .build()
                nm.notify(NOTIFICATION_ID, notification)
            } catch (_: Throwable) { }
        }
    }
}
