package com.musehermes.app

import android.Manifest
import android.app.DownloadManager
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.provider.Settings
import android.text.InputType
import androidx.appcompat.app.AlertDialog
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.media.MediaRecorder
import android.net.Uri
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.PowerManager
import android.view.Gravity
import android.view.HapticFeedbackConstants
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.webkit.CookieManager
import android.webkit.DownloadListener
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.PermissionRequest
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.ProgressBar
import android.widget.Switch
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.ActivityResultLauncher
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.splashscreen.SplashScreen.Companion.installSplashScreen
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricPrompt
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout
import com.google.android.material.bottomsheet.BottomSheetDialog
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URL
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import org.json.JSONObject

/**
 * Launch-crash hardening (root fix, 2026-11-29):
 * The 1.0.0 build crashed instantly on launch (UI never appeared) on the
 * user's Galaxy A56. No logcat was available, so every startup step that
 * could throw is now isolated: the UI is shown FIRST, each init step runs
 * in its own try/catch, permissions are requested lazily (never in
 * onCreate), the first page load is deferred until after the first frame,
 * and the token-injecting interceptor catches Throwable (a RuntimeException
 * on the WebView thread kills the process just like a main-thread one).
 * The three androidx.startup initializers (EmojiCompat / ProcessLifecycle /
 * ProfileInstaller) were also removed from the manifest: the app never uses
 * them, and they ran before any UI with no guard. Net rule: a failed load
 * or a broken step shows the retry screen — it NEVER crashes the launch.
 *
 * Serveo fixes (1.0.2): the interceptor sends Serveo's DOCUMENTED
 * bypass header (`serveo-skip-browser-warning: true`) and forwards the
 * browser headers normally — verified live: full browser headers + the
 * header return the real UI (55 KB), the same headers without it return
 * the 2.8 KB warning page. (An earlier build stripped the browser
 * headers instead; the documented header replaces that workaround, and
 * forwarding the headers normally avoids looking like a bot.) A JS
 * auto-submit in onPageFinished is the fallback if the warning ever
 * renders, and transient main-frame failures (serveo 502 windows)
 * auto-retry for up to 5 minutes before the manual retry screen appears.
 * Redirects are followed manually (same host only, max 5 hops) so the
 * Bearer token never leaks to another host, cookies round-trip through
 * CookieManager, and a dead renderer is handled (onRenderProcessGone)
 * instead of killing the whole app. On every launch the app also
 * verifies the server through the tunnel (healthz) and shows the live
 * state in the status strip before loading the page.
 *
 * v1.0.6 (Nemotron second-opinion fixes): the token seed is gated
 * on the dashboard marker (V1); bridgeUrl/bridgeHost are one atomic
 * snapshot (V2); the pointer fetch pins redirects to GitHub hosts
 * (V3) and sends Cache-Control: no-cache (V8); the serveo
 * auto-submit budget resets on every main-frame navigation (V7);
 * Set-Cookie values for other domains are never stored (V6);
 * checkHealthz never follows redirects (V8).
 */
class MainActivity : AppCompatActivity() {

    // Nullable on purpose: a missing view must never throw
    // UninitializedPropertyAccessException during startup.
    private var webView: WebView? = null
    private var swipeRefresh: SwipeRefreshLayout? = null
    // v1.0.8: the WebView page is fixed-height, so SwipeRefreshLayout cannot
    // tell when the inner chat/view is scrolled — it used to steal every
    // downward drag in the chat as pull-to-refresh (and reload the page).
    // The page reports its inner scroll state through this flag (see
    // reportScrollTop() in ui.html); refresh is allowed only at the top.
    @Volatile private var webAtTop = true
    private var errorView: LinearLayout? = null
    private var fileChooserCallback: ValueCallback<Array<Uri>>? = null
    private var cameraPhotoUri: Uri? = null
    private var pageLoadFailed = false
    private var mainFrameError = false
    private var autoRetryCount = 0
    private var serveoAutoSubmits = 0
    private var errorTitle: TextView? = null
    private var errorSubtitle: TextView? = null
    private var autoRetryRunnable: Runnable? = null
    // Launch-time server health check (v1.0.2): live server status strip.
    private var serverStatus: TextView? = null
    private var healthCheckThread: Thread? = null
    private var serverHealthy = false
    private var pageLoaded = false
    // v1.3.8: maximum CPU/GPU/RAM performance — a partial wake lock keeps
    // the CPU awake and a full-performance Wi-Fi lock keeps the radio at
    // max throughput while the app is active. Both are acquired in
    // onResume and released in onPause; every step is guarded so a
    // failure can never crash the app (launch-crash hardening).
    private var perfWakeLock: PowerManager.WakeLock? = null
    private var perfWifiLock: WifiManager.WifiLock? = null
    // v1.3.9: OpenClaw client — top linear loading indicator.
    private var loadingProgress: ProgressBar? = null
    // v1.3.9: server settings bottom sheet (BottomSheetDialog, dark
    // modern design, rounded top corners). Replaces the AlertDialog.
    private var settingsSheet: BottomSheetDialog? = null
    // v1.3.9: network monitor — hides error_view + auto-reconnects
    // when the internet returns.
    private var networkCallback: ConnectivityManager.NetworkCallback? = null
    // v1.3.9: biometric lock — true once the user authenticated this
    // launch (so onResume does not re-prompt).
    private var biometricAuthDone = false
    private var biometricPromptShown = false
    private var biometricPromptActive = false
    private var biometricEnrollOffered = false
    private var pausedAtMs = 0L
    // v1.3.13 two-factor gate: the server key for THIS session only.
    // Never persisted, never pre-filled — it must be entered fresh and
    // verified live at every opening, together with the fingerprint.
    private var sessionToken: String? = null
    private var keyGateActive = false
    // v1.3.9: live voice call — true while a mic-permission request
    // is pending for the call button (granted -> start the call).
    private var pendingCallStart = false
    private val callMicPermissionLauncher: ActivityResultLauncher<String> =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            if (!pendingCallStart) return@registerForActivityResult
            pendingCallStart = false
            if (granted) {
                try { startVoiceCall() } catch (_: Throwable) { }
            } else {
                try {
                    Toast.makeText(
                        this,
                        getString(R.string.call_error_mic),
                        Toast.LENGTH_LONG
                    ).show()
                } catch (_: Throwable) { }
            }
        }
    // Runtime bridge address (v1.0.5): resolved from the public GitHub
    // pointer at launch, never baked — the serveo tunnel URL rotates
    // every ~12 min. v1.0.6 (V2): the address is ONE @Volatile
    // snapshot (BridgeInfo) — the old bridgeUrl/bridgeHost pair could
    // be read mid-update (one new, one stale). Readers use the
    // bridgeUrl/bridgeHost getters below, which read the same snapshot;
    // the only writer is setBridgeInfo(), which persists to
    // SharedPreferences BEFORE the volatile write.
    private data class BridgeInfo(val url: String, val host: String)
    @Volatile private var bridgeInfo: BridgeInfo? = null
    private val bridgeUrl: String? get() = bridgeInfo?.url
    private val bridgeHost: String? get() = bridgeInfo?.host
    private val pointerUrl: String get() = BuildConfig.POINTER_URL

    // v1.3.3: companion is public on purpose — MessageCheckReceiver
    // reads isInForeground. The constants inside stay private.
    companion object {
        private const val MAX_AUTO_RETRIES = 60        // 60 x 5s = up to 5 min
        private const val AUTO_RETRY_DELAY_MS = 5000L
        private const val MAX_SERVEO_SUBMITS = 3
        private const val MAX_HTML_BYTES = 8 * 1024 * 1024  // 8 MiB HTML cap
        private const val HEALTH_UNCONDITIONAL_AFTER = 4    // ~20 s of failed health checks
        // v1.3.3: the fixed tunnel domain. The WebView may load ONLY the
        // bridge host (resolved from the pointer) or this domain — every
        // other URL opens in the system browser instead.
        private const val FIXED_SERVEO_HOST = "musehermes.serveousercontent.com"
        // v1.3.13: the server moved to the VPS direct URL (no tunnel).
        private const val FIXED_VPS_HOST = "77-216-195-91.nip.io"
        // v1.3.14: the Worker door is retired too (it forwarded to the old
        // serveo tunnel). Never reuse a cached Worker-door URL either.
        private const val FIXED_WORKER_HOST = "hermes-door.musehermes.workers.dev"
        // v1.3.3: foreground flag read by MessageCheckReceiver — a reply
        // notification fires only while the app is backgrounded. False
        // when the process is dead (fresh process), which is correct:
        // a dead process means the app is definitely backgrounded.
        @Volatile var isInForeground = false
    }

    // v1.3.3: the only hosts the WebView may ever load. The bridge host
    // comes from the pointer (it rotates); the fixed serveo domain is
    // the standing front door. Everything else opens externally.
    private fun isAllowedHost(host: String?): Boolean {
        if (host.isNullOrBlank()) return false
        if (bridgeHost?.equals(host, ignoreCase = true) == true) return true
        return FIXED_VPS_HOST.equals(host, ignoreCase = true) || FIXED_SERVEO_HOST.equals(host, ignoreCase = true)
    }

    // v1.3.3: true only when the page currently in the WebView is on an
    // allowed host. Guards every JS bridge, the camera option and the
    // mic/camera permission grants — none of them may serve a page that
    // is not ours. A null URL (nothing loaded yet) is NOT allowed.
    private fun pageIsAllowed(): Boolean {
        return try {
            val u = webView?.url ?: return false
            isAllowedHost(java.net.URL(u).host)
        } catch (_: Throwable) { false }
    }

    private val fileChooserLauncher: ActivityResultLauncher<Intent> =
        registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
            val callback = fileChooserCallback ?: return@registerForActivityResult
            fileChooserCallback = null
            val results: Array<Uri>? = when {
                // A cancelled chooser returns null — NEVER the (possibly
                // empty) camera file URI, or a cancel uploads an empty file.
                result.resultCode != RESULT_OK -> null
                result.data?.data != null -> arrayOf(result.data!!.data!!)
                result.data?.clipData != null -> {
                    val clip = result.data!!.clipData!!
                    Array(clip.itemCount) { i -> clip.getItemAt(i).uri }
                }
                // RESULT_OK with no picked URI means a successful camera
                // capture: only then return the camera file.
                else -> cameraPhotoUri?.let { arrayOf(it) }
            }
            try { callback.onReceiveValue(results) } catch (_: Throwable) { }
            cameraPhotoUri = null
        }

    // v1.2.0 (voice notes): in-page MediaRecorder needs the WebView audio
    // capture grant. One tap opens the system dialog; the pending
    // PermissionRequests are granted only after the user allows RECORD_AUDIO,
    // denied otherwise. Only RESOURCE_AUDIO_CAPTURE is ever granted here.
    // v1.2.1 FIX (mic asked again + silent recording): the WebView can
    // fire onPermissionRequest a second time while the system dialog is
    // still open (second hold, re-ask). The old code DENIED the first
    // pending request and launched the dialog a second time — Android drops
    // the duplicate launch, so the first getUserMedia rejected (recording
    // heard nothing) and the next hold re-prompted. Now pending requests
    // QUEUE: none is ever denied for a new arrival, the dialog launches
    // exactly once, and its result grants/denies every queued request.
    private val pendingMicRequests = mutableListOf<PermissionRequest>()
    private var micDialogShowing = false
    // v1.2.3: native recording (MediaRecorder over the MuseClawRecorder
    // JS bridge — see setupWebView). WebView getUserMedia fails on the
    // user's Galaxy A56 with NotReadableError "Could not start audio
    // source" even with the OS permission granted and no other app
    // holding the mic (no green mic dot) — the WebView audio source
    // itself cannot start on this device. The native MediaRecorder uses
    // the same permission and MIC source through Android's own audio
    // framework, bypassing the WebView audio stack entirely. JS races
    // both paths on one tap (first success wins, silent switch).
    private var nativeRecorder: MediaRecorder? = null
    private var nativeRecFile: File? = null
    private var pendingNativeRecStart = false
    private val micPermissionLauncher: ActivityResultLauncher<String> =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            micDialogShowing = false
            val reqs = pendingMicRequests.toList()
            pendingMicRequests.clear()
            if (granted) {
                for (req in reqs) {
                    try { req.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE)) } catch (_: Throwable) { }
                }
            } else {
                for (req in reqs) {
                    try { req.deny() } catch (_: Throwable) { }
                }
                Toast.makeText(
                    this,
                    "للتسجيل الصوتي: اسمح بالميكروفون من إعدادات التطبيق",
                    Toast.LENGTH_SHORT
                ).show()
            }
            // v1.2.3: a pending native recording start resumes here (the
            // shared dialog also serves the WebView permission requests
            // queued above, so one grant can satisfy both race sides).
            if (pendingNativeRecStart) {
                pendingNativeRecStart = false
                if (granted) {
                    try { startNativeRecording() } catch (_: Throwable) { }
                } else {
                    nativeRecError("NotAllowedError", "permission denied")
                }
            }
        }

    // v1.3.3: notification permission (Android 13+ only — POST_NOTIFICATIONS
    // is a runtime permission from API 33; below that, notifications need
    // no grant). Requested lazily, once, after the first successful page
    // load — never in onCreate (launch-crash hardening). A denial is
    // respected: the receiver simply never shows anything, and the app
    // never asks again.
    private val notificationPermissionLauncher: ActivityResultLauncher<String> =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            try {
                getSharedPreferences("musehermes", MODE_PRIVATE)
                    .edit().putBoolean("notif_perm_asked", true).apply()
                if (!granted) {
                    Toast.makeText(
                        this,
                        "لن تصلك تنبيهات بالردود الجديدة — فعّل الإشعارات من إعدادات التطبيق",
                        Toast.LENGTH_LONG
                    ).show()
                }
            } catch (_: Throwable) { }
        }

    private fun requestNotificationPermissionIfNeeded() {
        try {
            if (Build.VERSION.SDK_INT < 33) return
            val prefs = getSharedPreferences("musehermes", MODE_PRIVATE)
            if (prefs.getBoolean("notif_perm_asked", false)) return
            if (ContextCompat.checkSelfPermission(
                    this, Manifest.permission.POST_NOTIFICATIONS
                ) == PackageManager.PERMISSION_GRANTED) {
                prefs.edit().putBoolean("notif_perm_asked", true).apply()
                return
            }
            notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        } catch (_: Throwable) { }
    }

    // v1.3.3: mark the latest assistant reply as seen, so the background
    // checker never notifies for a reply the user already read in the app.
    // Runs on a background thread; failures are silent (the next check
    // simply re-evaluates). Called on every onResume.
    private fun markLatestAssistantSeen() {
        try {
            Thread({
                try {
                    val latest = MessageCheckReceiver.fetchLatestAssistant(applicationContext)
                    if (latest != null) {
                        getSharedPreferences("musehermes", MODE_PRIVATE).edit()
                            .putString("last_seen_assistant_id", latest.id)
                            .putString("last_notified_assistant_id", latest.id)
                            .apply()
                    }
                } catch (_: Throwable) { }
            }, "mark-seen").start()
        } catch (_: Throwable) { }
    }
    // Every outcome is reported to JS through window.__nativeRecStarted /
    // __nativeRecError / __nativeRecStopped — the Kotlin side never shows
    // a toast here: JS switches silently (user instruction 2026-12-01:
    // no error messages in the switching path at all).
    private fun jsNativeCallback(js: String) {
        runOnUiThread {
            try { webView?.evaluateJavascript(js, null) } catch (_: Throwable) { }
        }
    }

    private fun nativeRecError(name: String, msg: String) {
        val detail = (if (name.isBlank()) "Error" else name) +
            (if (msg.isBlank()) "" else ": $msg")
        jsNativeCallback(
            "window.__nativeRecError && window.__nativeRecError(" +
                JSONObject.quote(detail) + ")")
    }

    private fun stopNativeRecorderSilently() {
        val rec = nativeRecorder
        nativeRecorder = null
        if (rec != null) {
            try { rec.stop() } catch (_: Throwable) { }
            try { rec.release() } catch (_: Throwable) { }
        }
        try { nativeRecFile?.delete() } catch (_: Throwable) { }
        nativeRecFile = null
    }

    private fun startNativeRecording() {
        // v1.3.9: light haptic when voice recording starts.
        try { webView?.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP) } catch (_: Throwable) { }
        // Stale recording from a page reload / lost race — never leak the mic.
        stopNativeRecorderSilently()
        try {
            val f = File(cacheDir, "voice-note-" + System.currentTimeMillis() + ".m4a")
            val rec = MediaRecorder()
            rec.setAudioSource(MediaRecorder.AudioSource.MIC)
            rec.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            rec.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
            rec.setAudioSamplingRate(44100)
            rec.setAudioEncodingBitRate(64000)
            rec.setOutputFile(f.absolutePath)
            rec.prepare()
            rec.start()
            nativeRecorder = rec
            nativeRecFile = f
            jsNativeCallback("window.__nativeRecStarted && window.__nativeRecStarted()")
        } catch (e: Throwable) {
            try { nativeRecorder?.release() } catch (_: Throwable) { }
            nativeRecorder = null
            try { nativeRecFile?.delete() } catch (_: Throwable) { }
            nativeRecFile = null
            nativeRecError(e.javaClass.simpleName, e.message ?: "")
        }
    }

    private fun stopNativeRecording() {
        val rec = nativeRecorder
        nativeRecorder = null
        val f = nativeRecFile
        nativeRecFile = null
        if (rec == null || f == null) return // nothing recording — JS watchdog resets the UI
        try {
            // stop() can throw when nothing was captured (e.g. a 0-byte
            // take): the file is still read below and the empty check
            // turns it into an honest error instead of a silent clip.
            try { rec.stop() } catch (_: Throwable) { }
            try { rec.release() } catch (_: Throwable) { }
            val bytes = f.readBytes()
            if (bytes.isEmpty()) {
                nativeRecError("NoAudioData", "empty recording")
                return
            }
            val b64 = android.util.Base64.encodeToString(bytes, android.util.Base64.NO_WRAP)
            jsNativeCallback(
                "window.__nativeRecStopped && window.__nativeRecStopped(" +
                    JSONObject.quote(b64) + ", \"audio/mp4\")")
        } catch (e: Throwable) {
            nativeRecError(e.javaClass.simpleName, e.message ?: "")
        } finally {
            try { f.delete() } catch (_: Throwable) { }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        // Step 0: splash is optional — it must never be able to kill launch.
        try { installSplashScreen() } catch (_: Throwable) { }
        super.onCreate(savedInstanceState)

        // Step 1: UI FIRST. If even layout inflation fails, fall back to a
        // programmatically built error screen so the app still OPENS.
        try {
            setContentView(R.layout.activity_main)
        } catch (_: Throwable) {
            // The fallback itself can fail the same way (e.g. a theme
            // problem): guard it too, and give up cleanly instead of
            // crashing on launch.
            try {
                setContentView(buildFallbackView())
            } catch (_: Throwable) {
                try { finish() } catch (_: Throwable) { }
                return
            }
            return
        }

        try {
            swipeRefresh = findViewById<View>(R.id.swipe_refresh) as? SwipeRefreshLayout
            webView = findViewById<View>(R.id.webview) as? WebView
            errorView = findViewById<View>(R.id.error_view) as? LinearLayout
            errorTitle = findViewById<View>(R.id.error_title) as? TextView
            errorSubtitle = findViewById<View>(R.id.error_subtitle) as? TextView
            serverStatus = findViewById<View>(R.id.server_status) as? TextView
            loadingProgress = findViewById<View>(R.id.loading_progress) as? ProgressBar
        } catch (_: Throwable) { }
        val retryButton: Button? = try { findViewById<View>(R.id.retry_button) as? Button } catch (_: Throwable) { null }

        try {
            swipeRefresh?.let { sr ->
                ViewCompat.setOnApplyWindowInsetsListener(sr) { v, insets ->
                    val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars())
                    // Include the keyboard (IME): without it the keyboard
                    // covers web input in edge-to-edge mode.
                    val ime = insets.getInsets(WindowInsetsCompat.Type.ime())
                    v.setPadding(0, bars.top, 0, maxOf(bars.bottom, ime.bottom))
                    insets
                }
            }
        } catch (_: Throwable) { }

        retryButton?.setOnClickListener {
            try { it.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY) } catch (_: Throwable) { }
            val wv = webView
            if (wv == null) {
                recreate()
                return@setOnClickListener
            }
            cancelAutoRetry(resetCount = true)
            errorView?.visibility = View.GONE
            wv.visibility = View.VISIBLE
            pageLoadFailed = false
            serverHealthy = false
            pageLoaded = false
            // Explicit user retry: drop the RAM cache so a stale cached
            // interstitial can never be served again for this URL.
            try { wv.clearCache(false) } catch (_: Throwable) { }
            startServerHealthCheck(null)
        }

        // v1.3.9: long-press the retry button opens the server settings
        // bottom sheet (same as tapping the status strip).
        retryButton?.setOnLongClickListener {
            try { it.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY) } catch (_: Throwable) { }
            showServerSettingsSheet()
            true
        }

        // v1.3.9: tapping the status strip opens the server settings
        // bottom sheet. Light haptic on the tap.
        serverStatus?.setOnClickListener {
            try { it.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY) } catch (_: Throwable) { }
            showServerSettingsSheet()
        }

        // v1.3.9: floating call pill button — REAL live voice call.
        // The click runs the real pre-flight: saved server URL +
        // token, RECORD_AUDIO permission (requested on the spot if
        // missing), and a live /healthz reachability check. A dead
        // server shows a real error and NEVER opens a fake call screen.
        try {
            findViewById<View>(R.id.call_button)?.setOnClickListener {
                try { it.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY) } catch (_: Throwable) { }
                try { startVoiceCall() } catch (_: Throwable) { }
            }
        } catch (_: Throwable) { }

        try {
            swipeRefresh?.setColorSchemeColors(Color.parseColor("#008069"))
            swipeRefresh?.setOnRefreshListener { try { webView?.reload() } catch (_: Throwable) { } }
            // v1.0.8: only allow the pull-to-refresh gesture when the page's
            // inner scroller is at the very top; otherwise the drag belongs
            // to the chat/view scroll. Default (no bridge report yet) is
            // "at top", so refresh still works on a fresh page.
            swipeRefresh?.setOnChildScrollUpCallback { _, _ ->
                !webAtTop || (webView?.canScrollVertically(-1) == true)
            }
        } catch (_: Throwable) { }

        try {
            WindowCompat.setDecorFitsSystemWindows(window, false)
            // v1.3.9: Muse AI look & feel — unify the Status Bar and the
            // Navigation Bar with the brand_dark background.
            window.statusBarColor = Color.parseColor("#111B21")
            window.navigationBarColor = Color.parseColor("#111B21")
        } catch (_: Throwable) { }

        // Step 2: WebView setup. If the WebView itself is broken on this
        // device, show the retry screen instead of crashing.
        val wv = webView
        if (wv == null) {
            showError()
            return
        }
        try {
            setupWebView(wv)
        } catch (e: Throwable) {
            showError()
            return
        }

        // v1.3.9: Muse AI look & feel — the WebView stays hidden behind
        // the dark background until the first paint (onPageCommitVisible
        // fades it in), so there is never a white flash on launch.
        try {
            wv.visibility = View.INVISIBLE
            wv.alpha = 0f
        } catch (_: Throwable) { }

        // v1.3.9: network monitor — hides error_view + auto-reconnects
        // when the internet returns.
        try { registerNetworkCallback() } catch (_: Throwable) { }

        // Step 3: launch gate — biometric lock first (if enabled), then
        // share/shortcut intents, the settings sheet on first run, and
        // the launch-time server health check. The phone app CANNOT
        // start the server (it runs on the cloud VM; the watchdogs restart
        // it server-side) — so on every launch the app VERIFIES the server
        // is up through the tunnel (healthz) and shows the live state in
        // the status strip, and only then loads the page. If the server is
        // down it retries for up to 5 minutes, then shows the manual retry
        // screen. The check runs on a background thread and can never crash
        // the app or leave it blank: any failure degrades to loading the
        // page anyway (its own auto-retry / retry screen takes over).
        beginLaunch(savedInstanceState)
    }

    // v1.3.3: foreground tracking for the reply notifications + mark
    // the latest reply seen whenever the user returns to the app.
    // v1.3.8: acquire the performance wake + Wi-Fi locks here so the
    // CPU stays awake and the radio runs at full performance while
    // the app is in the foreground.
    override fun onResume() {
        super.onResume()
        try { isInForeground = true } catch (_: Throwable) { }
        // v1.3.13: two-factor gate on every return from background —
        // fingerprint + server key, BOTH must match or the app does not open.
        try {
            if (pausedAtMs > 0L) {
                val wasAuthed = biometricAuthDone && sessionToken != null
                runTwoFactorGate(
                    onBothValid = { if (!wasAuthed) { try { pageLoaded = false; serverHealthy = false; loadFirstPage(null) } catch (_: Throwable) { } } },
                    onFail = { try { finish() } catch (_: Throwable) { } }
                )
            }
        } catch (_: Throwable) { }
        acquirePerfLocks()
        // v1.3.9: connection stability — keep the screen on while the
        // app is in the foreground so the WebSocket never drops from a
        // screen sleep during a page load or a chat interaction.
        try { window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) } catch (_: Throwable) { }
        markLatestAssistantSeen()
    }

    override fun onPause() {
        try { isInForeground = false } catch (_: Throwable) { }
        // v1.3.13: leaving the app voids BOTH factors — the fingerprint
        // auth, the session key, and the WebView's saved token — so the
        // next opening must pass the fingerprint + the key again.
        try { biometricAuthDone = false; biometricPromptShown = false; sessionToken = null; pausedAtMs = System.currentTimeMillis() } catch (_: Throwable) { }
        try { webView?.evaluateJavascript("try{localStorage.removeItem('claw_token')}catch(e){}", null) } catch (_: Throwable) { }
        releasePerfLocks()
        try { window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) } catch (_: Throwable) { }
        super.onPause()
    }

    // ---- v1.3.9: OpenClaw client — launch gate, settings sheet,
    // biometric lock, network monitor, share target. ----

    private fun prefs() = getSharedPreferences("musehermes", MODE_PRIVATE)

    private fun userServerUrl(): String? {
        return try {
            val u = prefs().getString("user_server_url", null)?.trim()?.takeIf { it.isNotEmpty() } ?: return null
            // v1.0.2: a saved DIRECT url (nip.io:8444, from before the fixed
            // serveo link existed) must not override the fixed link — treat
            // it as unset so the pointer/serveo URL is used.
            val host = try { java.net.URL(u).host } catch (_: Throwable) { null }
            if (host != null && host.equals(FIXED_VPS_HOST, ignoreCase = true)) return null
            u
        } catch (_: Throwable) { null }
    }

    private fun userAuthToken(): String? {
        return try { prefs().getString("user_auth_token", null)?.trim()?.takeIf { it.isNotEmpty() } } catch (_: Throwable) { null }
    }

    // The token actually used for requests: the key entered this session
    // first, the baked token only as a fallback before any key is entered.
    private fun activeToken(): String {
        return sessionToken?.takeIf { it.isNotEmpty() } ?: try { BuildConfig.BRIDGE_TOKEN } catch (_: Throwable) { "" }
    }

    private fun isBiometricLockEnabled(): Boolean {
        // v1.3.13: fingerprint lock is ON by default — it must actually
        // protect the app, not sit behind a toggle the user never finds.
        return try { prefs().getBoolean("biometric_lock", true) } catch (_: Throwable) { true }
    }

    // Launch gate: TWO factors, BOTH must match together or the app does
    // not open — the fingerprint (if the lock is on) AND the server key
    // (always, entered fresh and verified live). Then the rest of the
    // launch (share/shortcut intents, settings sheet on first run,
    // server health check, reply-check schedule).
    private fun beginLaunch(saved: Bundle?) {
        // No saved key may ever bypass the gate: drop any token a previous
        // version persisted, so only the key entered now can open the app.
        try { prefs().edit().remove("user_auth_token").apply() } catch (_: Throwable) { }
        runTwoFactorGate(
            onBothValid = { continueLaunch(saved) },
            onFail = { try { finish() } catch (_: Throwable) { } }
        )
    }

    // Two-factor gate: fingerprint (when the lock is on) + server key
    // (always). onBothValid runs ONLY when both conditions match together;
    // otherwise the app does not open. A gate already showing is never doubled.
    private fun runTwoFactorGate(onBothValid: () -> Unit, onFail: () -> Unit) {
        if (keyGateActive || biometricPromptActive) return
        val fingerprintOk = !isBiometricLockEnabled() || biometricAuthDone
        val keyOk = sessionToken != null
        if (fingerprintOk && keyOk) { try { onBothValid() } catch (_: Throwable) { }; return }
        val afterFingerprint: () -> Unit = {
            if (sessionToken != null) { try { onBothValid() } catch (_: Throwable) { } }
            else showKeyGate(onValid = { try { onBothValid() } catch (_: Throwable) { } }, onCancel = { try { onFail() } catch (_: Throwable) { } })
        }
        if (fingerprintOk) { afterFingerprint(); return }
        biometricPromptShown = true
        promptBiometric(
            onSuccess = { biometricAuthDone = true; afterFingerprint() },
            onFailure = { try { onFail() } catch (_: Throwable) { } }
        )
    }

    // Server-key gate: the key is entered fresh at every opening — never
    // saved, never pre-filled — and VERIFIED LIVE against the bridge
    // (/api/status with the entered Bearer must answer ok:true). A wrong
    // key keeps the gate open for another try; cancelling closes the app.
    // The app does not open until the key matches.
    private fun showKeyGate(onValid: () -> Unit, onCancel: () -> Unit) {
        if (keyGateActive) return
        keyGateActive = true
        try {
            val input = EditText(this).apply {
                hint = "الصق مفتاح السيرفر"
                inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
                setText("")
            }
            val dialog = AlertDialog.Builder(this)
                .setTitle("مفتاح السيرفر")
                .setMessage("أدخل مفتاح السيرفر للفتح (مع البصمة)")
                .setView(input)
                .setCancelable(false)
                .setPositiveButton("تحقق وافتح", null)
                .setNegativeButton("إلغاء") { _, _ -> try { keyGateActive = false } catch (_: Throwable) { }; try { onCancel() } catch (_: Throwable) { } }
                .create()
            dialog.setOnShowListener {
                val okBtn = dialog.getButton(AlertDialog.BUTTON_POSITIVE)
                okBtn?.setOnClickListener {
                    val entered = try { input.text?.toString()?.trim().orEmpty() } catch (_: Throwable) { "" }
                    if (entered.isEmpty()) { try { Toast.makeText(this, "أدخل المفتاح أولاً", Toast.LENGTH_SHORT).show() } catch (_: Throwable) { }; return@setOnClickListener }
                    okBtn.isEnabled = false
                    Thread {
                        val valid = verifyKeyLive(entered)
                        runOnUiThread {
                            try { okBtn.isEnabled = true } catch (_: Throwable) { }
                            if (valid) {
                                try { sessionToken = entered } catch (_: Throwable) { }
                                try { keyGateActive = false } catch (_: Throwable) { }
                                try { dialog.dismiss() } catch (_: Throwable) { }
                                try { onValid() } catch (_: Throwable) { }
                            } else {
                                try { Toast.makeText(this, "المفتاح غير صحيح، حاول مرة أخرى", Toast.LENGTH_LONG).show() } catch (_: Throwable) { }
                            }
                        }
                    }.start()
                }
            }
            dialog.show()
        } catch (_: Throwable) {
            try { keyGateActive = false } catch (_: Throwable) { }
            try { onCancel() } catch (_: Throwable) { }
        }
    }

    // Verify an entered key LIVE against the bridge: /api/status with the
    // entered Bearer must answer 200 with ok:true. Background thread only.
    private fun verifyKeyLive(entered: String): Boolean {
        // v1.3.14: /api/status can be slow on a cold cache (channels probe),
        // so use generous timeouts and retry once instead of failing the
        // gate on a single slow response.
        repeat(2) { attempt ->
            try {
                val base = try { resolveBridgeUrl() } catch (_: Throwable) { null } ?: return false
                val conn = URL("$base/api/status").openConnection() as HttpURLConnection
                try {
                    conn.requestMethod = "GET"
                    conn.instanceFollowRedirects = false
                    conn.setRequestProperty("Authorization", "Bearer $entered")
                    conn.connectTimeout = 20_000
                    conn.readTimeout = 30_000
                    conn.connect()
                    if (conn.responseCode == 200) {
                        val body = conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
                        if (body.contains("\"ok\": true") || body.contains("\"ok\":true")) return true
                    }
                } finally { try { conn.disconnect() } catch (_: Throwable) { } }
            } catch (_: Throwable) { /* retry once */ }
            if (attempt == 0) { try { Thread.sleep(1000) } catch (_: Throwable) { } }
        }
        return false
    }

    private fun continueLaunch(saved: Bundle?) {
        try { handleLaunchIntents() } catch (_: Throwable) { }
        // First run (no server URL saved): open the settings sheet so
        // the user enters the server URL + token before anything loads.
        try {
            if (userServerUrl().isNullOrEmpty()) {
                showServerSettingsSheet()
            }
        } catch (_: Throwable) { }
        startServerHealthCheck(saved)
        try { MessageCheckReceiver.schedule(this) } catch (_: Throwable) { }
    }

    // Biometric lock — FINGERPRINT ONLY (v1.3.13) — protects the Gateway Token.
    // Uses androidx.biometric (in manual_deps since v1.3.9). BIOMETRIC_STRONG is
    // a Class-3 biometric: on the Galaxy A56 that is the fingerprint sensor
    // (Samsung face unlock is WEAK and does not qualify). No DEVICE_CREDENTIAL
    // fallback, so the PIN/pattern can never bypass the fingerprint.
    // Every step guarded: a missing capability or a prompt failure degrades to
    // "no lock" instead of blocking launch.
    private fun promptBiometric(onSuccess: () -> Unit, onFailure: () -> Unit) {
        try {
            val mgr = BiometricManager.from(this)
            val can = try { mgr.canAuthenticate(BiometricManager.Authenticators.BIOMETRIC_STRONG) } catch (_: Throwable) { BiometricManager.BIOMETRIC_ERROR_NO_HARDWARE }
            if (can == BiometricManager.BIOMETRIC_SUCCESS) {
                // Fingerprint is enrolled: register + save it (first open),
                // so the lock knows it is set up and asks at every opening.
                try { prefs().edit().putBoolean("fingerprint_enrolled", true).apply() } catch (_: Throwable) { }
            } else if (can == BiometricManager.BIOMETRIC_ERROR_NONE_ENROLLED) {
                try { prefs().edit().putBoolean("fingerprint_enrolled", false).apply() } catch (_: Throwable) { }
                // No fingerprint enrolled yet: open the SYSTEM enrollment
                // screen once so he registers his fingerprint now. The app
                // does NOT open until the fingerprint exists and matches:
                // if he comes back without enrolling, it stays closed.
                if (!biometricEnrollOffered) {
                    biometricEnrollOffered = true
                    try {
                        val enroll = Intent(Settings.ACTION_BIOMETRIC_ENROLL)
                            .putExtra(Settings.EXTRA_BIOMETRIC_AUTHENTICATORS_ALLOWED, BiometricManager.Authenticators.BIOMETRIC_STRONG)
                        startActivity(enroll)
                    } catch (_: Throwable) { }
                    return
                }
                onFailure(); return
            } else { onSuccess(); return }
            biometricPromptActive = true
            val executor = ContextCompat.getMainExecutor(this)
            val prompt = BiometricPrompt(this, executor, object : BiometricPrompt.AuthenticationCallback() {
                override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                    try { biometricPromptActive = false } catch (_: Throwable) { }
                    try { onSuccess() } catch (_: Throwable) { }
                }
                override fun onAuthenticationError(errorCode: Int, errString: CharSequence) {
                    try { biometricPromptActive = false } catch (_: Throwable) { }
                    try { onFailure() } catch (_: Throwable) { }
                }
                override fun onAuthenticationFailed() {
                    // A single failed attempt does not close the app —
                    // the prompt stays up for another try.
                }
            })
            val info = BiometricPrompt.PromptInfo.Builder()
                .setTitle(getString(R.string.app_name))
                .setSubtitle(getString(R.string.biometric_prompt_subtitle))
                .setNegativeButtonText(getString(R.string.cancel))
                .build()
            prompt.authenticate(info)
        } catch (_: Throwable) {
            try { biometricPromptActive = false } catch (_: Throwable) { }
            try { onSuccess() } catch (_: Throwable) { }
        }
    }

    // Server settings bottom sheet (BottomSheetDialog, dark modern
    // design, rounded top corners). Reuses dialog_server_settings.xml
    // as its content. Holds server_url, auth_token and the biometric
    // lock toggle; everything is saved in SharedPreferences.
    private fun showServerSettingsSheet() {
        try {
            if (isFinishing || isDestroyed) return
            settingsSheet?.let { try { if (it.isShowing) it.dismiss() } catch (_: Throwable) { } }
            val sheet = BottomSheetDialog(this)
            val view = LayoutInflater.from(this).inflate(R.layout.dialog_server_settings, null)
            val urlField = view.findViewById<EditText>(R.id.server_url)
            val tokenField = view.findViewById<EditText>(R.id.auth_token)
            val bioToggle = view.findViewById<Switch>(R.id.biometric_toggle)
            val saveBtn = view.findViewById<Button>(R.id.btn_save)
            val cancelBtn = view.findViewById<Button>(R.id.btn_cancel)
            try { urlField?.setText(userServerUrl() ?: bridgeUrl ?: "") } catch (_: Throwable) { }
            try { tokenField?.setText("") } catch (_: Throwable) { } // never pre-fill a saved key
            try { bioToggle?.isChecked = isBiometricLockEnabled() } catch (_: Throwable) { }
            saveBtn?.setOnClickListener {
                try { it.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY) } catch (_: Throwable) { }
                try {
                    val url = urlField?.text?.toString()?.trim().orEmpty()
                    val tok = tokenField?.text?.toString()?.trim().orEmpty()
                    val bio = bioToggle?.isChecked == true
                    // v1.3.13: the key is NEVER saved — a token typed here
                    // applies to this session only (the gate asks again
                    // at the next opening). Only the URL + the lock persist.
                    if (tok.isNotEmpty()) { try { sessionToken = tok } catch (_: Throwable) { } }
                    prefs().edit()
                        .putString("user_server_url", url)
                        .putBoolean("biometric_lock", bio)
                        .apply()
                    try { sheet.dismiss() } catch (_: Throwable) { }
                    settingsSheet = null
                    // A changed server URL takes effect on the next load:
                    // re-resolve + reload so the new server is used now.
                    try {
                        if (url.isNotEmpty()) {
                            val host = try { java.net.URL(url).host } catch (_: Throwable) { null }
                            if (host != null) {
                                setBridgeInfo(url.trimEnd('/'), host)
                                pageLoaded = false
                                serverHealthy = false
                                loadFirstPage(null)
                            }
                        }
                    } catch (_: Throwable) { }
                } catch (_: Throwable) { try { sheet.dismiss() } catch (_: Throwable) { } }
            }
            cancelBtn?.setOnClickListener {
                try { it.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY) } catch (_: Throwable) { }
                try { sheet.dismiss() } catch (_: Throwable) { }
            }
            sheet.setContentView(view)
            // Rounded top corners + dark background: the dialog window
            // itself is transparent so the sheet background drawable
            // (bottom_sheet_bg) shows through.
            try { sheet.window?.setBackgroundDrawableResource(android.R.color.transparent) } catch (_: Throwable) { }
            sheet.setOnDismissListener { settingsSheet = null }
            settingsSheet = sheet
            sheet.show()
        } catch (_: Throwable) { }
    }

    // v1.3.9: live voice call — real pre-flight before the call
    // screen ever opens. (1) Resolve the server URL: the user-saved
    // URL from the settings sheet first, else the pointer-resolved
    // bridge URL. (2) Resolve the token the same way (user token,
    // else the baked bridge token). (3) RECORD_AUDIO must be
    // granted — if not, request it now and continue on grant.
    // (4) A live /healthz reachability check on a background thread:
    // a dead server shows a REAL error toast and the call screen is
    // never opened. No fake call screen, ever.
    private fun startVoiceCall() {
        val url = userServerUrl() ?: bridgeUrl
        val tok = activeToken()
        if (url.isNullOrEmpty() || tok.isNullOrEmpty()) {
            try {
                Toast.makeText(this, getString(R.string.call_error_no_server), Toast.LENGTH_LONG).show()
            } catch (_: Throwable) { }
            try { showServerSettingsSheet() } catch (_: Throwable) { }
            return
        }
        val micGranted = try {
            ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
                PackageManager.PERMISSION_GRANTED
        } catch (_: Throwable) { false }
        if (!micGranted) {
            pendingCallStart = true
            try { callMicPermissionLauncher.launch(Manifest.permission.RECORD_AUDIO) } catch (_: Throwable) {
                pendingCallStart = false
                try {
                    Toast.makeText(this, getString(R.string.call_error_mic), Toast.LENGTH_LONG).show()
                } catch (_: Throwable) { }
            }
            return
        }
        Thread({
            try {
                val ok = try {
                    val conn = java.net.URL("${url.trimEnd('/')}/healthz")
                        .openConnection() as java.net.HttpURLConnection
                    try {
                        conn.requestMethod = "GET"
                        conn.instanceFollowRedirects = false
                        conn.connectTimeout = 5000
                        conn.readTimeout = 5000
                        conn.connect()
                        conn.responseCode == 200
                    } finally {
                        try { conn.disconnect() } catch (_: Throwable) { }
                    }
                } catch (_: Throwable) { false }
                runOnUiThread {
                    try {
                        if (!ok) {
                            Toast.makeText(
                                this,
                                getString(R.string.call_error_no_server),
                                Toast.LENGTH_LONG
                            ).show()
                            return@runOnUiThread
                        }
                        val intent = Intent(this, CallActivity::class.java).apply {
                            putExtra(VoiceCallService.EXTRA_BRIDGE_URL, url.trimEnd('/'))
                            putExtra(VoiceCallService.EXTRA_TOKEN, tok)
                        }
                        try { startActivity(intent) } catch (_: Throwable) {
                            Toast.makeText(
                                this,
                                getString(R.string.call_error_generic),
                                Toast.LENGTH_LONG
                            ).show()
                        }
                    } catch (_: Throwable) { }
                }
            } catch (_: Throwable) {
                runOnUiThread {
                    try {
                        Toast.makeText(this, getString(R.string.call_error_no_server), Toast.LENGTH_LONG).show()
                    } catch (_: Throwable) { }
                }
            }
        }, "voice-call-preflight").start()
    }

    // Network monitor — hides error_view + auto-reconnects when the
    // internet returns. Registered once in onCreate, unregistered in
    // onDestroy.
    private fun registerNetworkCallback() {
        try {
            val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return
            val req = NetworkRequest.Builder()
                .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                .build()
            networkCallback = object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) {
                    runOnUiThread {
                        try {
                            if (pageLoadFailed || errorView?.visibility == View.VISIBLE) {
                                errorView?.visibility = View.GONE
                                pageLoadFailed = false
                                serverHealthy = false
                                pageLoaded = false
                                startServerHealthCheck(null)
                            }
                        } catch (_: Throwable) { }
                    }
                }
            }
            cm.registerNetworkCallback(req, networkCallback!!)
        } catch (_: Throwable) { }
    }

    // Share target (ACTION_SEND) + app-shortcut intents. Shared text is
    // copied to the clipboard (ready to paste in the chat) with a
    // notification; a shared file is announced (the in-app file chooser
    // handles the actual upload).
    private fun handleLaunchIntents() {
        val it = intent ?: return
        try {
            when (it.action) {
                "com.musehermes.app.NEW_CHAT" -> {
                    try {
                        webView?.clearCache(false)
                        pageLoaded = false
                        serverHealthy = false
                    } catch (_: Throwable) { }
                }
                "com.musehermes.app.OPEN_SETTINGS" -> {
                    showServerSettingsSheet()
                }
                Intent.ACTION_SEND -> {
                    val text = it.getStringExtra(Intent.EXTRA_TEXT)?.trim().orEmpty()
                    if (text.isNotEmpty()) {
                        try {
                            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
                            cm?.setPrimaryClip(ClipData.newPlainText("muse_Hermes", text))
                        } catch (_: Throwable) { }
                        try {
                            Toast.makeText(this, getString(R.string.share_ready_to_paste), Toast.LENGTH_LONG).show()
                        } catch (_: Throwable) { }
                    } else if (it.getParcelableExtra<android.os.Parcelable>(Intent.EXTRA_STREAM) != null) {
                        try {
                            Toast.makeText(this, getString(R.string.share_file_received), Toast.LENGTH_LONG).show()
                        } catch (_: Throwable) { }
                    }
                }
            }
        } catch (_: Throwable) { }
    }

    // v1.3.8: performance locks — PARTIAL_WAKE_LOCK (CPU awake, screen
    // may sleep) + WifiLock WIFI_MODE_FULL_HIGH_PERF (radio at max
    // throughput, no power-save throttling). Reference-counted OFF so
    // one release always fully releases even if acquire ran twice.
    // Every step guarded: a lock failure degrades silently, never crashes.
    private fun acquirePerfLocks() {
        try {
            if (perfWakeLock == null) {
                val pm = getSystemService(Context.POWER_SERVICE) as? PowerManager
                perfWakeLock = pm?.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "MuseHermes:perf")
                try { perfWakeLock?.setReferenceCounted(false) } catch (_: Throwable) { }
            }
            try { if (perfWakeLock?.isHeld != true) perfWakeLock?.acquire() } catch (_: Throwable) { }
        } catch (_: Throwable) { }
        try {
            if (perfWifiLock == null) {
                val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
                perfWifiLock = wm?.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "MuseHermes:perf")
                try { perfWifiLock?.setReferenceCounted(false) } catch (_: Throwable) { }
            }
            try { if (perfWifiLock?.isHeld != true) perfWifiLock?.acquire() } catch (_: Throwable) { }
        } catch (_: Throwable) { }
    }

    private fun releasePerfLocks() {
        try { if (perfWakeLock?.isHeld == true) perfWakeLock?.release() } catch (_: Throwable) { }
        try { if (perfWifiLock?.isHeld == true) perfWifiLock?.release() } catch (_: Throwable) { }
    }

    // v1.3.9: Muse AI look & feel — the status strip is a glowing top
    // capsule: a rounded pill whose background + glow follow the
    // connection state (green connected, amber retrying, grey working).
    private fun setServerStatus(text: String, colorHex: String) {
        try {
            runOnUiThread {
                try {
                    val tv = serverStatus ?: return@runOnUiThread
                    tv.text = text
                    val color = try { Color.parseColor(colorHex) } catch (_: Throwable) { Color.parseColor("#8696A0") }
                    val bg = GradientDrawable().apply {
                        shape = GradientDrawable.RECTANGLE
                        cornerRadius = 48f
                        setColor(color)
                        setStroke(2, color)
                    }
                    tv.background = bg
                    tv.setTextColor(Color.WHITE)
                    try { tv.setShadowLayer(12f, 0f, 0f, color) } catch (_: Throwable) { }
                } catch (_: Throwable) { }
            }
        } catch (_: Throwable) { }
    }

    /**
     * Resolve the bridge address from the public GitHub pointer.
     * NEVER sends the bridge token (the pointer host is public GitHub).
     * Returns the resolved URL, or the last-known cached URL, or null.
     * Background threads only — never call on the UI thread.
     */
    /**
     * Single writer for the runtime bridge address (v1.0.6, V2).
     * SharedPreferences is persisted BEFORE the volatile write, so a
     * reader can never observe a URL that is not already the cached
     * one. Clearing sets the snapshot to null; the cached URL stays
     * in preferences for the next launch's fallback, as before.
     */
    private fun setBridgeInfo(url: String?, host: String?) {
        if (url != null && host != null) {
            getSharedPreferences("musehermes", MODE_PRIVATE)
                .edit().putString("last_bridge_url", url)
                .putLong("last_bridge_url_ts", System.currentTimeMillis()).apply()
            bridgeInfo = BridgeInfo(url, host)
        } else {
            bridgeInfo = null
        }
    }

    /**
     * Fetch the pointer file, following redirects MANUALLY and only to
     * GitHub hosts (v1.0.6, V3): raw.githubusercontent.com serves the
     * file directly most of the time but can 302 to a CDN host; an
     * automatic redirect would silently follow anywhere. No token is
     * sent (the pointer is public). Cache-Control: no-cache (v1.0.6,
     * V8) — the ?t= stamp already busts caches; this is belt and
     * braces against a stale pointer after a rotation. Returns the
     * body on 200, else null.
     */
    private fun fetchPointerText(): String? {
        var current = pointerUrl + "?t=" + System.currentTimeMillis()
        var hops = 0
        while (hops <= 5) {
            var conn: HttpURLConnection? = null
            try {
                val url = URL(current)
                if (!"https".equals(url.protocol, ignoreCase = true)) return null
                val host = url.host.lowercase()
                if (host != "raw.githubusercontent.com" && !host.endsWith(".githubusercontent.com")) return null
                conn = url.openConnection() as HttpURLConnection
                conn.requestMethod = "GET"
                conn.instanceFollowRedirects = false
                conn.setRequestProperty("Cache-Control", "no-cache")
                conn.connectTimeout = 10_000
                conn.readTimeout = 10_000
                conn.connect()
                val code = conn.responseCode
                if (code in 300..399) {
                    val loc = conn.getHeaderField("Location")
                    try { conn.disconnect() } catch (_: Throwable) { }
                    conn = null
                    if (loc.isNullOrEmpty()) return null
                    val next = try { URL(URL(current), loc).toString() } catch (_: Throwable) { null }
                    if (next.isNullOrEmpty()) return null
                    current = next
                    hops++
                    continue
                }
                if (code != 200) return null
                return conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
            } catch (_: Throwable) {
                return null
            } finally {
                try { conn?.disconnect() } catch (_: Throwable) { }
            }
        }
        return null
    }

    // v1.3.0: the pointer (tunnel.json) holds the static Worker
    // front-door URL — it never changes. A fresh cached URL (TTL 24 h
    // from the last network fetch) skips the GitHub fetch entirely:
    // faster launch, less data, less battery. A forced refresh
    // (auto-retry) or an expired cache fetches from GitHub as before.
    // The fast path sets the volatile snapshot directly so the fetch
    // timestamp is NOT refreshed (the TTL is real, not sliding).
    private fun resolveBridgeUrl(forceRefresh: Boolean = false): String? {
        val prefs = getSharedPreferences("musehermes", MODE_PRIVATE)
        val cached = prefs.getString("last_bridge_url", null)
        // v1.0.2: the POINTER is the source of truth for the fixed link and
        // must be read FIRST — a cached direct URL (24 h TTL) used to shadow
        // it, so v1.0.1 kept showing :8444 after the pointer moved to serveo.
        repeat(3) { attempt ->
            try {
                val body = fetchPointerText()
                if (body != null) {
                    val url = org.json.JSONObject(body).optString("url", "").trim().trimEnd('/')
                    if (url.startsWith("https://") && url.length > 10) {
                        val host = try { java.net.URL(url).host } catch (_: Throwable) { null }
                        if (host != null) {
                            setBridgeInfo(url, host)
                            return url
                        }
                    }
                }
            } catch (_: Throwable) { /* fall through to retry / cache */ }
            if (attempt < 2) { try { Thread.sleep(1000) } catch (_: Throwable) { } }
        }
        // Pointer unreachable: fall back to the last-known URL, but never a
        // stale DIRECT url — the fixed link is serveo now.
        if (!cached.isNullOrBlank()) {
            val fallback = cached.trim().trimEnd('/')
            val host = try { java.net.URL(fallback).host } catch (_: Throwable) { null }
            if (host != null && host.equals(FIXED_SERVEO_HOST, ignoreCase = true)) {
                setBridgeInfo(fallback, host)
                return fallback
            }
        }
        // Final fallback: the FIXED serveo link (same as the first app).
        // The direct VPS URL stays only as a last resort inside the app's
        // retry path, never as the shown/default link.
        val fixed = "https://$FIXED_SERVEO_HOST"
        setBridgeInfo(fixed, FIXED_SERVEO_HOST)
        return fixed
    }

    private fun checkHealthz(): Boolean {
        val u = bridgeUrl ?: return false
        return try {
            val conn = java.net.URL("$u/healthz")
                .openConnection() as java.net.HttpURLConnection
            try {
                conn.requestMethod = "GET"
                // v1.0.6 (V8): never follow redirects here — a 3xx is
                // unhealthy, not a detour to follow (a redirect to a
                // 200 elsewhere would fake a healthy server). 3xx
                // already fails the `== 200` check below; the flag
                // stops the follow itself.
                conn.instanceFollowRedirects = false
                conn.connectTimeout = 5000
                conn.readTimeout = 5000
                conn.connect()
                conn.responseCode == 200
            } finally {
                try { conn.disconnect() } catch (_: Throwable) { }
            }
        } catch (_: Throwable) { false }
    }

    private fun startServerHealthCheck(saved: Bundle?) {
        try {
            if (healthCheckThread?.isAlive == true) return
            setServerStatus("جارٍ الاتصال بالسيرفر…", "#8696A0")
            val t = Thread({
                try {
                    // Resolve the (rotating) tunnel URL first: every later
                    // step in this thread uses bridgeUrl / bridgeHost.
                    resolveBridgeUrl()
                    var attempts = 0
                    while (attempts < MAX_AUTO_RETRIES && !serverHealthy) {
                        attempts++
                        if (checkHealthz()) {
                            serverHealthy = true
                            runOnUiThread {
                                try {
                                    setServerStatus("متصل بالسيرفر", "#00A884")
                                    loadFirstPage(saved)
                                } catch (_: Throwable) { showError() }
                            }
                            return@Thread
                        }
                        setServerStatus("السيرفر مش شغال — جارٍ إعادة المحاولة", "#FFB020")
                        // After ~20 s of failed health checks, load the page
                        // anyway: a momentarily down health endpoint must
                        // not delay the UI — the page's own auto-retry takes
                        // over from there, and the status strip keeps
                        // updating through the page lifecycle.
                        if (attempts >= HEALTH_UNCONDITIONAL_AFTER) {
                            runOnUiThread {
                                try { loadFirstPage(saved) } catch (_: Throwable) { showError() }
                            }
                            return@Thread
                        }
                        try { Thread.sleep(AUTO_RETRY_DELAY_MS) } catch (_: InterruptedException) { return@Thread }
                    }
                    if (!serverHealthy) {
                        runOnUiThread { showError() }
                    }
                } catch (_: Throwable) {
                    // The health check itself must never leave the app blank:
                    // fall back to loading the page; its own error handling
                    // (auto-retry / retry screen) takes over from there.
                    if (!isFinishing && !isDestroyed) {
                        runOnUiThread {
                            try { loadFirstPage(saved) } catch (_: Throwable) { showError() }
                        }
                    }
                }
            }, "server-health")
            healthCheckThread = t
            t.start()
        } catch (_: Throwable) {
            // If even starting the check fails, load the page directly.
            try { loadFirstPage(saved) } catch (_: Throwable) { showError() }
        }
    }

    private fun loadFirstPage(saved: Bundle?) {
        try {
            if (pageLoaded) return
            pageLoaded = true
            val wv = webView ?: run { showError(); return }
            // Deferred until after the first frame is drawn so the interface
            // is visible even if the load hangs or fails.
            wv.post {
                try {
                    if (saved == null) {
                        val u = bridgeUrl ?: run { showError(); return@post }
                        wv.loadUrl(u)
                    } else {
                        // restoreState returns null on failure (it does not
                        // throw) — a null means a blank page unless we load.
                        val restored = try { wv.restoreState(saved) } catch (_: Throwable) { null }
                        if (restored == null) {
                            val u = bridgeUrl ?: run { showError(); return@post }
                            wv.loadUrl(u)
                        } else {
                            // A restored state can point at a tunnel URL
                            // that has since rotated away: if its host is
                            // not the current bridge host, load fresh.
                            val restoredHost = try { wv.url?.let { java.net.URL(it).host } } catch (_: Throwable) { null }
                            if (restoredHost != null && bridgeHost != null &&
                                bridgeHost?.equals(restoredHost, ignoreCase = true) != true) {
                                val u = bridgeUrl ?: run { showError(); return@post }
                                wv.loadUrl(u)
                            }
                        }
                    }
                } catch (_: Throwable) {
                    showError()
                }
            }
        } catch (_: Throwable) { showError() }
    }

    private fun setupWebView(wv: WebView) {
        // v1.3.8: maximum GPU/CPU performance — full hardware rendering
        // layer + high render priority, so the WebView uses the GPU and
        // is scheduled ahead of background work. Guarded: a failure
        // here must never break WebView setup.
        try { wv.setLayerType(View.LAYER_TYPE_HARDWARE, null) } catch (_: Throwable) { }
        val settings: WebSettings = wv.settings
        try { settings.setRenderPriority(WebSettings.RenderPriority.HIGH) } catch (_: Throwable) { }
        settings.javaScriptEnabled = true
        settings.domStorageEnabled = true
        // v1.3.8: database enabled (was false) so the page's local
        // storage / database caches work at full speed alongside DOM
        // storage. Remotely served dashboard: no local file/content
        // access is needed. The file chooser still works — it returns
        // content URIs.
        settings.databaseEnabled = true
        settings.allowFileAccess = false
        settings.allowContentAccess = false
        settings.mediaPlaybackRequiresUserGesture = false
        settings.loadsImagesAutomatically = true
        settings.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        settings.cacheMode = WebSettings.LOAD_DEFAULT
        settings.setSupportZoom(false)
        // v1.3.9: Muse AI look & feel — disable browser behaviors: no
        // built-in zoom controls, no scroll bars, no over-scroll glow.
        settings.builtInZoomControls = false
        try { wv.isVerticalScrollBarEnabled = false } catch (_: Throwable) { }
        try { wv.isHorizontalScrollBarEnabled = false } catch (_: Throwable) { }
        try { wv.overScrollMode = View.OVER_SCROLL_NEVER } catch (_: Throwable) { }
        // v1.0.8: JS bridge for the pull-to-refresh guard (ui.html
        // reportScrollTop()). One boolean, no data leaves the page.
        // v1.3.3: the bridge only answers while the loaded page is on
        // an allowed host — a foreign page must never drive app state.
        try {
            wv.addJavascriptInterface(object : Any() {
                @JavascriptInterface
                fun setAtTop(atTop: Boolean) { if (pageIsAllowed()) webAtTop = atTop }
            }, "MuseClawScroll")
        } catch (_: Throwable) { }
        // v1.1.0: native clipboard for the agent-mode copy buttons
        // (ui.html copyText() calls window.MuseClawClipboard.copy(text)
        // FIRST, before the navigator.clipboard / execCommand fallbacks).
        // The WebView's synthetic copy is proven unreliable (the
        // 2026-11-30 OpenRouter key copy failed exactly that way), so
        // the real copy is the ClipboardManager write. One method only,
        // no logging of the text.
        try {
            wv.addJavascriptInterface(object : Any() {
                @JavascriptInterface
                fun copy(text: String) {
                    // v1.3.3: the clipboard write only serves our own page.
                    if (!pageIsAllowed()) return
                    try {
                        val cm = getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager ?: return
                        cm.setPrimaryClip(ClipData.newPlainText("muse_Hermes", text))
                    } catch (_: Throwable) { }
                }
            }, "MuseClawClipboard")
        } catch (_: Throwable) { }
        // v1.2.3: native audio recorder (window.MuseClawRecorder). JS
        // races this against WebView getUserMedia on one tap — first
        // success wins, the loser is torn down silently. start/stop are
        // async (results arrive via window.__nativeRec* callbacks);
        // pause/resume answer synchronously so JS can keep its pause
        // bookkeeping exact; cancel() stops a stray recorder silently
        // (lost race / page reload). No toasts here ever.
        try {
            wv.addJavascriptInterface(object : Any() {
                @JavascriptInterface
                fun start() {
                    // v1.3.3: the recorder only serves our own page.
                    if (!pageIsAllowed()) {
                        nativeRecError("NotAllowedError", "page not allowed")
                        return
                    }
                    // @JavascriptInterface runs on a bridge thread: hop
                    // to the UI thread for MediaRecorder + callback order.
                    runOnUiThread {
                        try {
                            val granted = try {
                                ContextCompat.checkSelfPermission(
                                    this@MainActivity, Manifest.permission.RECORD_AUDIO
                                ) == PackageManager.PERMISSION_GRANTED
                            } catch (_: Throwable) { false }
                            if (granted) { startNativeRecording(); return@runOnUiThread }
                            pendingNativeRecStart = true
                            if (micDialogShowing) return@runOnUiThread
                            micDialogShowing = true
                            try {
                                micPermissionLauncher.launch(Manifest.permission.RECORD_AUDIO)
                            } catch (_: Throwable) {
                                micDialogShowing = false
                                pendingNativeRecStart = false
                                nativeRecError("NotAllowedError", "permission request failed")
                            }
                        } catch (e: Throwable) {
                            nativeRecError(e.javaClass.simpleName, e.message ?: "")
                        }
                    }
                }

                @JavascriptInterface
                fun stop() {
                    // v1.3.3: only our own page may stop the recorder.
                    if (!pageIsAllowed()) return
                    runOnUiThread {
                        try { stopNativeRecording() } catch (e: Throwable) {
                            nativeRecError(e.javaClass.simpleName, e.message ?: "")
                        }
                    }
                }

                @JavascriptInterface
                fun cancel() {
                    if (!pageIsAllowed()) return
                    runOnUiThread {
                        try { stopNativeRecorderSilently() } catch (_: Throwable) { }
                    }
                }

                @JavascriptInterface
                fun pause(): Boolean {
                    if (!pageIsAllowed()) return false
                    return try {
                        val rec = nativeRecorder ?: return false
                        rec.pause()
                        true
                    } catch (_: Throwable) { false }
                }

                @JavascriptInterface
                fun resume(): Boolean {
                    if (!pageIsAllowed()) return false
                    return try {
                        val rec = nativeRecorder ?: return false
                        rec.resume()
                        true
                    } catch (_: Throwable) { false }
                }
            }, "MuseClawRecorder")
        } catch (_: Throwable) { }
        try {
            CookieManager.getInstance().setAcceptCookie(true)
            // v1.3.9: third-party cookies ON (was false) so the OpenClaw
            // session/cookies persist across the bridge + tunnel hosts.
            CookieManager.getInstance().setAcceptThirdPartyCookies(wv, true)
        } catch (_: Throwable) { }

        wv.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                return try {
                    val u = request?.url ?: return false
                    // v1.3.3: ONLY an HTTPS URL on an allowed host stays
                    // inside the WebView — the bridge host (from the
                    // pointer) or the fixed serveo domain. Anything
                    // else opens in the system browser. The token is
                    // never injected into an external page.
                    if ("https".equals(u.scheme, ignoreCase = true) &&
                        isAllowedHost(u.host)) {
                        false
                    } else {
                        try { startActivity(Intent(Intent.ACTION_VIEW, u)) } catch (_: Throwable) { }
                        true
                    }
                } catch (_: Throwable) { false }
            }

            override fun onRenderProcessGone(view: WebView?, detail: RenderProcessGoneDetail?): Boolean {
                // The renderer died (crash / OOM-kill): without this override
                // Android kills the WHOLE app — the most likely remaining
                // instant-close source on a device with no logcat. Destroy
                // the dead view, drop the reference, show the retry screen.
                // The retry button recreates the activity (webView is null).
                cancelAutoRetry()
                try { view?.stopLoading() } catch (_: Throwable) { }
                try { (view?.parent as? ViewGroup)?.removeView(view) } catch (_: Throwable) { }
                try { view?.destroy() } catch (_: Throwable) { }
                webView = null
                pageLoadFailed = true
                showError()
                return true
            }

            override fun shouldInterceptRequest(
                view: WebView?,
                request: WebResourceRequest?
            ): WebResourceResponse? {
                val req = request ?: return null
                val url = req.url
                // Primary auth path: inject Bearer token ONLY on HTTPS
                // requests to the bridge host (case-insensitive). Anything
                // else falls through to a normal, unauthenticated load.
                if (!"https".equals(url.scheme, ignoreCase = true)) return null
                if (bridgeHost?.equals(url.host, ignoreCase = true) != true) return null
                if (req.method != "GET") return null // POST/PUT handled natively; UI JS adds the header from seeded localStorage
                return try {
                    fetchWithAuth(url.toString(), req.requestHeaders)
                } catch (_: Throwable) {
                    // ANY failure here (not just IOException) must degrade to
                    // a normal load / error screen — a RuntimeException on
                    // the WebView thread kills the whole process.
                    null
                }
            }

            // v1.3.9: Muse AI look & feel — fade the WebView in the
            // moment the first paint commits, so there is never a white
            // flash. (onPageFinished keeps VISIBLE as a fallback.)
            override fun onPageCommitVisible(view: WebView?, url: String?) {
                try { super.onPageCommitVisible(view, url) } catch (_: Throwable) { }
                try {
                    val wv2 = view ?: return
                    if (wv2.visibility != View.VISIBLE || wv2.alpha < 1f) {
                        wv2.visibility = View.VISIBLE
                        wv2.animate().alpha(1f).setDuration(250).start()
                    }
                } catch (_: Throwable) { }
            }

            override fun onPageStarted(view: WebView?, url: String?, favicon: android.graphics.Bitmap?) {
                try { super.onPageStarted(view, url, favicon) } catch (_: Throwable) { }
                // A new navigation is in flight: any pending retry is stale.
                cancelAutoRetry()
                // v1.0.6 (V7): a new main-frame navigation gets a fresh
                // interstitial auto-submit budget — a rotation mid-session
                // must not inherit a spent counter from the old URL.
                serveoAutoSubmits = 0
                // Clear the per-load error flags so a later success resets
                // the retry budget.
                mainFrameError = false
                pageLoadFailed = false
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                try {
                    super.onPageFinished(view, url)
                    swipeRefresh?.isRefreshing = false
                    // Serveo interstitial fallback (only while serveo is the
                    // tunnel — delete once on Cloudflare): the documented
                    // header in fetchWithAuth should prevent the warning
                    // from appearing at all. Detection is case-insensitive
                    // and matches the real page text ("Browser Warning -
                    // Continue to Site"). The counter resets on "no" so a
                    // fresh URL rotation gets a fresh budget, and it is
                    // incremented BEFORE the JS runs so concurrent callbacks
                    // cannot overspend it. Click the submit control first
                    // (a plain form.submit() omits the button's name/value).
                    try {
                        if (serveoAutoSubmits < MAX_SERVEO_SUBMITS) {
                            serveoAutoSubmits++
                            view?.evaluateJavascript(
                                "(function(){try{" +
                                "var t=((document.title||'')+' '+(document.body?document.body.innerText:'')).toLowerCase();" +
                                "if(t.indexOf('serveo')<0 && t.indexOf('browser warning')<0 && t.indexOf('continue to site')<0) return 'no';" +
                                "var b=document.querySelector('button[type=submit],input[type=submit],button');" +
                                "if(b){b.click();return 'submitted';}" +
                                "var f=document.querySelector('form');" +
                                "if(f){f.submit();return 'submitted';} return 'noform';" +
                                "}catch(e){return 'err';}})()",
                                ValueCallback<String> { r ->
                                    try { if (r?.contains("no") == true) serveoAutoSubmits = 0 } catch (_: Throwable) { }
                                }
                            )
                        }
                    } catch (_: Throwable) { }
                    if (!mainFrameError && !pageLoadFailed) {
                        cancelAutoRetry(resetCount = true)
                        setServerStatus("متصل بالسيرفر", "#00A884")
                        errorView?.visibility = View.GONE
                        webView?.visibility = View.VISIBLE
                        // v1.3.3: first successful load is the right
                        // moment to ask for the notification permission
                        // (Android 13+) — lazy, post-first-frame.
                        requestNotificationPermissionIfNeeded()
                    }
                } catch (_: Throwable) { }
            }

            override fun onReceivedError(
                view: WebView?,
                request: WebResourceRequest?,
                error: WebResourceError?
            ) {
                try { super.onReceivedError(view, request, error) } catch (_: Throwable) { }
                if (request?.isForMainFrame == true) {
                    mainFrameError = true
                    scheduleAutoRetry()
                }
            }

            override fun onReceivedHttpError(
                view: WebView?,
                request: WebResourceRequest?,
                errorResponse: WebResourceResponse?
            ) {
                try { super.onReceivedHttpError(view, request, errorResponse) } catch (_: Throwable) { }
                if (request?.isForMainFrame == true) {
                    val code = errorResponse?.statusCode ?: 200
                    mainFrameError = true
                    // 5xx (serveo 502 windows) is transient: auto-retry.
                    // 4xx is not transient: show the error screen at once.
                    if (code >= 500) scheduleAutoRetry() else showError()
                }
            }
        }

        wv.webChromeClient = object : WebChromeClient() {
            // v1.3.9: top linear loading indicator — shown while a page
            // loads, hidden on completion.
            override fun onProgressChanged(view: WebView?, newProgress: Int) {
                try { super.onProgressChanged(view, newProgress) } catch (_: Throwable) { }
                try {
                    val bar = loadingProgress ?: return
                    if (newProgress in 1..99) {
                        if (bar.visibility != View.VISIBLE) bar.visibility = View.VISIBLE
                        bar.progress = newProgress
                    } else {
                        bar.visibility = View.GONE
                    }
                } catch (_: Throwable) { }
            }

            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?
            ): Boolean {
                // The picker (ACTION_GET_CONTENT) needs NO permissions — it
                // returns content URIs. Only the camera capture needs
                // CAMERA, and only the camera option depends on it. The
                // picker is NEVER blocked on permissions (the old flow
                // forced the user to press attach twice), and broad media
                // permissions are never requested.
                fileChooserCallback?.onReceiveValue(null)
                fileChooserCallback = filePathCallback
                return try {
                    // v1.3.3: the camera option is offered only when the
                    // page is on an allowed host; the file picker itself
                    // is host-independent (it returns content URIs).
                    val pageAllowed = pageIsAllowed()
                    val cameraGranted = pageAllowed && try {
                        ContextCompat.checkSelfPermission(
                            this@MainActivity, Manifest.permission.CAMERA
                        ) == PackageManager.PERMISSION_GRANTED
                    } catch (_: Throwable) { false }
                    val contentIntent = Intent(Intent.ACTION_GET_CONTENT).apply {
                        addCategory(Intent.CATEGORY_OPENABLE)
                        type = "*/*"
                        putExtra(Intent.EXTRA_MIME_TYPES, arrayOf("image/*", "video/*", "audio/*"))
                        putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                    }
                    val chooser = Intent(Intent.ACTION_CHOOSER).apply {
                        putExtra(Intent.EXTRA_INTENT, contentIntent)
                        putExtra(Intent.EXTRA_TITLE, "اختر ملفًا أو التقط صورة")
                        if (cameraGranted) {
                            val cameraIntent = Intent(android.provider.MediaStore.ACTION_IMAGE_CAPTURE)
                            val photoFile = createImageFile()
                            cameraPhotoUri = FileProvider.getUriForFile(
                                this@MainActivity,
                                "${applicationContext.packageName}.fileprovider",
                                photoFile
                            )
                            cameraIntent.putExtra(
                                android.provider.MediaStore.EXTRA_OUTPUT,
                                cameraPhotoUri
                            )
                            cameraIntent.addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
                            putExtra(Intent.EXTRA_INITIAL_INTENTS, arrayOf(cameraIntent))
                        }
                    }
                    if (!cameraGranted) {
                        Toast.makeText(
                            this@MainActivity,
                            "لالتقاط صورة: اسمح بالكاميرا من إعدادات التطبيق",
                            Toast.LENGTH_SHORT
                        ).show()
                    }
                    fileChooserLauncher.launch(chooser)
                    true
                } catch (e: Exception) {
                    fileChooserCallback = null
                    cameraPhotoUri = null
                    Toast.makeText(
                        this@MainActivity,
                        "تعذّر فتح اختيار الملفات",
                        Toast.LENGTH_SHORT
                    ).show()
                    false
                }
            }

            // v1.2.0 (voice notes): grant the WebView's audio capture only
            // for the in-page mic recorder. Video capture is never granted.
            // v1.3.3: the grant is origin-gated — the requesting origin
            // must be on an allowed host (bridge host / fixed serveo
            // domain). A foreign origin is denied outright.
            override fun onPermissionRequest(request: PermissionRequest?) {
                val req = request ?: return
                if (!req.resources.contains(PermissionRequest.RESOURCE_AUDIO_CAPTURE)) {
                    req.deny()
                    return
                }
                val originHost = try { req.origin?.host } catch (_: Throwable) { null }
                if (!isAllowedHost(originHost)) {
                    try { req.deny() } catch (_: Throwable) { }
                    return
                }
                val granted = try {
                    ContextCompat.checkSelfPermission(
                        this@MainActivity, Manifest.permission.RECORD_AUDIO
                    ) == PackageManager.PERMISSION_GRANTED
                } catch (_: Throwable) { false }
                if (granted) {
                    req.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE))
                    return
                }
                // v1.2.1: queue — never deny a pending request because a
                // new one arrived, and never launch the dialog twice.
                if (!pendingMicRequests.contains(req)) pendingMicRequests.add(req)
                if (micDialogShowing) return
                micDialogShowing = true
                try {
                    micPermissionLauncher.launch(Manifest.permission.RECORD_AUDIO)
                } catch (_: Throwable) {
                    micDialogShowing = false
                    pendingMicRequests.clear()
                    req.deny()
                }
            }
        }

        wv.setDownloadListener(DownloadListener { url, userAgent, contentDisposition, mimeType, _ ->
            try {
                val uri = Uri.parse(url)
                // The Bearer token goes ONLY to HTTPS downloads on the
                // bridge host. Anything else opens externally, with no
                // token attached — an external download must never receive
                // the private bridge token.
                if (!"https".equals(uri.scheme, ignoreCase = true) ||
                    bridgeHost?.equals(uri.host, ignoreCase = true) != true) {
                    try { startActivity(Intent(Intent.ACTION_VIEW, uri)) } catch (_: Throwable) {
                        Toast.makeText(this, "تعذّر فتح الرابط", Toast.LENGTH_SHORT).show()
                    }
                    return@DownloadListener
                }
                val fileName = URLUtil.guessFileName(url, contentDisposition, mimeType)
                val request = DownloadManager.Request(Uri.parse(url)).apply {
                    addRequestHeader("Authorization", "Bearer ${activeToken()}")
                    addRequestHeader("User-Agent", userAgent)
                    setTitle(fileName)
                    setDescription("muse_Hermes")
                    setMimeType(mimeType)
                    setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                    setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, fileName)
                    allowScanningByMediaScanner()
                }
                val dm = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
                dm.enqueue(request)
                Toast.makeText(this, "بدأ التنزيل: $fileName", Toast.LENGTH_SHORT).show()
            } catch (e: Exception) {
                Toast.makeText(this, "تعذّر تنزيل الملف", Toast.LENGTH_SHORT).show()
            }
        })

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                try {
                    val w = webView
                    if (w != null && w.canGoBack()) w.goBack() else finish()
                } catch (_: Throwable) {
                    try { finish() } catch (_: Throwable) { }
                }
            }
        })
    }

    /**
     * Fetch a bridge GET request with the Bearer token injected, and seed
     * localStorage with the same token so the web UI's own fetch/XHR calls
     * (POST uploads, API calls) carry it too — the login gate never appears.
     * The token value itself is never logged.
     *
     * Behavior (rewritten per the Claude review, verified live):
     * - Sends Serveo's DOCUMENTED bypass header
     *   (`serveo-skip-browser-warning: true`) — verified live 2026-11-29:
     *   full browser headers + this header return the real UI (55 KB),
     *   the same headers without it return the 2.8 KB warning page. The
     *   browser headers are forwarded normally (no stripping): stripping
     *   them while forwarding a Chrome User-Agent looks like a bot.
     * - Redirects are followed MANUALLY, same-host only, max 5 hops:
     *   automatic redirects would re-send the Bearer token to whatever
     *   host the server redirects to, and the WebView would never learn
     *   the final URL. An unfollowable redirect degrades to a 502
     *   response (the auto-retry then takes over) — never a 3xx
     *   WebResourceResponse, whose constructor throws.
     * - Cookies round-trip through CookieManager (the "Continue" bypass
     *   cookie is kept, and the WebView stores Set-Cookie responses).
     * - Only HTML is buffered (for the seed injection); everything else
     *   streams, so large files / media / Range requests work.
     * - Hop-by-hop / framing headers are dropped (a stale Content-Length
     *   after seed injection truncates the HTML). The real upstream
     *   reason phrase is used, not a hard-coded "OK".
     */
    private fun fetchWithAuth(urlString: String, headers: Map<String, String>): WebResourceResponse {
        var current = urlString
        var hops = 0
        while (true) {
            var conn: HttpURLConnection? = null
            try {
                val url = URL(current)
                if (!"https".equals(url.protocol, ignoreCase = true) ||
                    bridgeHost?.equals(url.host, ignoreCase = true) != true) {
                    return plainResponse(502, "Upstream response")
                }
                conn = url.openConnection() as HttpURLConnection
                conn.requestMethod = "GET"
                conn.instanceFollowRedirects = false
                // v1.3.0: connect must be fast (serveo answers in ~1 s);
                // a 30 s connect timeout held the radio on a dead
                // connection. readTimeout stays 60 s: the gateway team
                // turn behind /api/chat takes ~33 s.
                conn.connectTimeout = 10_000
                conn.readTimeout = 60_000
                conn.setRequestProperty("serveo-skip-browser-warning", "true")
                try {
                    val cookie = CookieManager.getInstance().getCookie(current)
                    if (!cookie.isNullOrEmpty()) conn.setRequestProperty("Cookie", cookie)
                } catch (_: Throwable) { }
                for ((k, v) in headers) {
                    if (k.equals("Authorization", ignoreCase = true)) continue
                    if (k.equals("Cookie", ignoreCase = true)) continue
                    conn.setRequestProperty(k, v)
                }
                conn.setRequestProperty("Authorization", "Bearer ${activeToken()}")
                conn.connect()
                val status = conn.responseCode
                val reason = conn.responseMessage?.takeIf { it.isNotBlank() } ?: "Upstream response"
                try {
                    conn.headerFields?.forEach { (k, vs) ->
                        if (k != null && k.equals("Set-Cookie", ignoreCase = true)) {
                            vs?.forEach { sc ->
                                // v1.0.6 (V6): only store cookies for our
                                // own host — a Set-Cookie naming another
                                // Domain must never be round-tripped into
                                // the WebView. (The bridge sends no
                                // cookies today and serveo's bypass cookie
                                // is host-scoped, so this changes nothing
                                // in practice; it closes the hole.)
                                try { if (cookieDomainIsOurs(sc)) CookieManager.getInstance().setCookie(current, sc) } catch (_: Throwable) { }
                            }
                        }
                    }
                    try { CookieManager.getInstance().flush() } catch (_: Throwable) { }
                } catch (_: Throwable) { }
                if (status in 300..399) {
                    val loc = conn.getHeaderField("Location")
                    try { conn.disconnect() } catch (_: Throwable) { }
                    conn = null
                    if (loc.isNullOrEmpty() || hops >= 5) return plainResponse(502, "Upstream response")
                    val next = try { URL(URL(current), loc).toString() } catch (_: Throwable) { null }
                    if (next.isNullOrEmpty()) return plainResponse(502, "Upstream response")
                    val nextUrl = try { URL(next) } catch (_: Throwable) { null }
                    if (nextUrl == null || !"https".equals(nextUrl.protocol, ignoreCase = true) ||
                        bridgeHost?.equals(nextUrl.host, ignoreCase = true) != true) {
                        return plainResponse(502, "Upstream response")
                    }
                    current = next
                    hops++
                    continue
                }
                val contentType = conn.contentType ?: "text/html"
                val mime = contentType.substringBefore(";").trim().ifEmpty { "text/html" }
                val encoding = contentType.substringAfter("charset=", "").substringBefore(";").trim()
                    .ifEmpty { "UTF-8" }
                val responseHeaders = mutableMapOf<String, String>()
                conn.headerFields?.forEach { (k, vs) ->
                    if (k == null || vs.isNullOrEmpty()) return@forEach
                    when (k.lowercase()) {
                        "content-length", "content-encoding", "transfer-encoding",
                        "connection", "keep-alive", "upgrade", "proxy-connection",
                        "te", "trailer" -> return@forEach
                    }
                    responseHeaders[k] = vs.first()
                }
                if (mime == "text/html" && status in 200..299) {
                    // Bound the body: an unbounded readBytes() on a huge or
                    // malicious response can OOM the WebView network thread.
                    // Over the cap it throws and degrades to a 502 (retry).
                    val bytes = readBounded(conn.inputStream, MAX_HTML_BYTES)
                    try { conn.disconnect() } catch (_: Throwable) { }
                    val html = try { String(bytes, Charsets.UTF_8) } catch (_: Throwable) { "" }
                    // v1.0.6 (V1): seed the token ONLY into the real
                    // dashboard shell. Before this, EVERY 2xx HTML page
                    // from the bridge host got seeded — including
                    // serveo's warning interstitial or an error page
                    // rendered with 200, which would hand the token to
                    // a page that is not ours. The dashboard is
                    // identified by its own product name plus the token
                    // key its JS already uses (both verified live in
                    // the served shell; the interstitial has neither).
                    // Anything else is served UNSEEDED — the page still
                    // loads; its JS simply cannot auth, instead of
                    // receiving the token. Deliberately NOT moved to
                    // onPageFinished: dashboard JS can fire API calls
                    // before onPageFinished runs (auth race).
                    val isDashboard = html.contains("muse_Hermes") && html.contains("claw_token")
                    val body = if (!isDashboard) {
                        html
                    } else {
                        val seed = "<script>try{localStorage.setItem('claw_token',${JSONObject.quote(activeToken())});}catch(e){}</script>"
                        when {
                            html.contains("<head>", ignoreCase = true) ->
                                html.replaceFirst("<head>", "<head>$seed", ignoreCase = true)
                            html.contains("<body>", ignoreCase = true) ->
                                html.replaceFirst("<body>", "<body>$seed", ignoreCase = true)
                            else -> seed + html
                        }
                    }
                    return WebResourceResponse(
                        mime, encoding, status, reason, responseHeaders,
                        ByteArrayInputStream(body.toByteArray(Charsets.UTF_8))
                    )
                }
                // Non-HTML (or an error page): STREAM, never buffer. The
                // connection stays open until the WebView closes the stream.
                val stream = try { if (status in 200..299) conn.inputStream else conn.errorStream } catch (_: Throwable) { null }
                return WebResourceResponse(
                    mime, encoding, status, reason, responseHeaders,
                    stream ?: ByteArrayInputStream(ByteArray(0))
                )
            } catch (_: Throwable) {
                try { conn?.disconnect() } catch (_: Throwable) { }
                // Any failure degrades to a 502 response (the auto-retry
                // takes over) — never null, which would trigger an
                // unauthenticated browser load and the warning page.
                return plainResponse(502, "Upstream response")
            }
        }
    }

    /**
     * v1.0.6 (V6): true when a Set-Cookie value belongs to our bridge
     * host — no Domain attribute (host-only cookie), the exact host,
     * or a parent domain of the host. Anything else is a foreign
     * cookie and must not be stored.
     */
    private fun cookieDomainIsOurs(setCookie: String): Boolean {
        val host = bridgeHost ?: return false
        val domain = setCookie.split(";")
            .firstOrNull { it.trim().startsWith("Domain=", ignoreCase = true) }
            ?.substringAfter("=", "")?.trim()?.trimStart('.')
            ?: return true
        if (domain.isEmpty()) return true
        val d = domain.lowercase()
        val h = host.lowercase()
        return h == d || h.endsWith(".$d")
    }

    @Throws(IOException::class)
    private fun readBounded(stream: InputStream?, maxBytes: Int): ByteArray {
        val s = stream ?: return ByteArray(0)
        val out = ByteArrayOutputStream()
        val buf = ByteArray(8192)
        var total = 0
        while (true) {
            val n = s.read(buf)
            if (n < 0) break
            total += n
            if (total > maxBytes) throw IOException("Response too large")
            out.write(buf, 0, n)
        }
        return out.toByteArray()
    }

    private fun plainResponse(status: Int, reason: String): WebResourceResponse {
        return WebResourceResponse(
            "text/plain", "UTF-8", status, reason, emptyMap(),
            ByteArrayInputStream(ByteArray(0))
        )
    }

    /**
     * Cancel any pending auto-retry. There is ever only ONE pending retry:
     * a recovered page must never be reloaded by a stale Runnable, and
     * failures must not stack Runnables. Called on a successful load, on a
     * new navigation, at the start of showError(), and from the manual
     * retry button.
     */
    private fun cancelAutoRetry(resetCount: Boolean = false) {
        try {
            autoRetryRunnable?.let { webView?.removeCallbacks(it) }
        } catch (_: Throwable) { }
        autoRetryRunnable = null
        if (resetCount) autoRetryCount = 0
    }

    /**
     * Bounded auto-retry for transient main-frame failures (serveo's edge
     * drops the forwarding with 502 windows lasting minutes). Retries the
     * load every 5s for up to 5 minutes while showing a "connecting…"
     * state; after the budget is exhausted the manual retry screen
     * appears. Never loops forever. The retry uses loadUrl (never
     * reload): after a failed first load there may be no good entry to
     * reload, and with a rotating URL the page URL can be stale.
     */
    private fun scheduleAutoRetry() {
        if (autoRetryCount >= MAX_AUTO_RETRIES) {
            showError()
            return
        }
        // Single pending retry only: a second failure while one is already
        // scheduled must not stack another Runnable.
        if (autoRetryRunnable != null) return
        autoRetryCount++
        try {
            pageLoadFailed = true
            runOnUiThread {
                try {
                    errorTitle?.text = "جارٍ الاتصال بالسيرفر…"
                    errorSubtitle?.text = "انقطع الاتصال مؤقتًا — تتم إعادة المحاولة تلقائيًا…"
                    setServerStatus("السيرفر مش شغال — جارٍ إعادة المحاولة", "#FFB020")
                    swipeRefresh?.isRefreshing = false
                    webView?.visibility = View.GONE
                    errorView?.visibility = View.VISIBLE
                } catch (_: Throwable) { }
            }
            val r = Runnable {
                autoRetryRunnable = null
                if (isFinishing || isDestroyed) return@Runnable
                val wv = webView
                if (wv == null) { showError(); return@Runnable }
                // Re-resolve the pointer on a background thread (a rotation
                // mid-retry must be picked up); network never runs on the
                // UI thread. The load itself goes back to the UI thread.
                Thread({
                    try { resolveBridgeUrl(true) } catch (_: Throwable) { }
                    runOnUiThread {
                        try {
                            val u = bridgeUrl
                            if (u == null) { showError(); return@runOnUiThread }
                            wv.loadUrl(u)
                        } catch (_: Throwable) { showError() }
                    }
                }, "pointer-resolve-retry").start()
            }
            autoRetryRunnable = r
            if (webView?.postDelayed(r, AUTO_RETRY_DELAY_MS) != true) {
                autoRetryRunnable = null
                showError()
            }
        } catch (_: Throwable) { showError() }
    }

    private fun showError() {
        cancelAutoRetry()
        pageLoadFailed = true
        try {
            runOnUiThread {
                try {
                    errorTitle?.text = "تعذّر الاتصال بالسيرفر"
                    errorSubtitle?.text = "تحقق من اتصال الإنترنت ثم حاول مرة أخرى."
                    swipeRefresh?.isRefreshing = false
                    webView?.visibility = View.GONE
                    errorView?.visibility = View.VISIBLE
                } catch (_: Throwable) { }
            }
        } catch (_: Throwable) { }
    }

    /** Last-resort screen if even layout inflation fails: the app still opens. */
    private fun buildFallbackView(): View {
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(48, 48, 48, 48)
            setBackgroundColor(Color.parseColor("#111B21"))
        }
        val title = TextView(this).apply {
            text = "تعذّر فتح الواجهة"
            setTextColor(Color.WHITE)
            textSize = 20f
            gravity = Gravity.CENTER
        }
        val retry = Button(this).apply {
            text = "إعادة المحاولة"
            setTextColor(Color.WHITE)
            setOnClickListener { try { recreate() } catch (_: Throwable) { } }
        }
        layout.addView(title)
        layout.addView(retry)
        return layout
    }

    @Throws(IOException::class)
    private fun createImageFile(): File {
        val stamp = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date())
        val dir = getExternalFilesDir(Environment.DIRECTORY_PICTURES)
            ?: throw IOException("Pictures directory unavailable")
        return File.createTempFile("claw_${stamp}_", ".jpg", dir)
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        try { webView?.saveState(outState) } catch (_: Throwable) { }
    }

    override fun onDestroy() {
        cancelAutoRetry()
        try {
            networkCallback?.let { cb ->
                val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
                try { cm?.unregisterNetworkCallback(cb) } catch (_: Throwable) { }
            }
        } catch (_: Throwable) { }
        networkCallback = null
        try { settingsSheet?.let { if (it.isShowing) it.dismiss() } } catch (_: Throwable) { }
        settingsSheet = null
        try { healthCheckThread?.interrupt() } catch (_: Throwable) { }
        healthCheckThread = null
        try {
            fileChooserCallback?.onReceiveValue(null)
        } catch (_: Throwable) { }
        fileChooserCallback = null
        try {
            webView?.let { wv ->
                try { wv.stopLoading() } catch (_: Throwable) { }
                try { (wv.parent as? ViewGroup)?.removeView(wv) } catch (_: Throwable) { }
                // destroy() clears the clients internally; the setters
                // reject null in Kotlin, so they are not nulled here.
                try { wv.destroy() } catch (_: Throwable) { }
            }
        } catch (_: Throwable) { }
        webView = null
        super.onDestroy()
    }
}
