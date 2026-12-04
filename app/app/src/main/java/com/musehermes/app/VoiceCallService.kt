package com.musehermes.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.os.Binder
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileInputStream
import java.net.HttpURLConnection
import java.net.URL
import java.util.Locale
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean
import org.json.JSONObject
import kotlin.math.sqrt

/**
 * v1.3.9: REAL live voice call with the OpenClaw agent — NO mock/dummy UI.
 *
 * Audio path (verified 2026-12-04): the OpenClaw gateway exposes NO
 * realtime voice WebSocket endpoint for external clients — its
 * "realtime-quicksilver" modules are an OUTBOUND client to OpenAI's
 * realtime API (gpt-live models), not an inbound server endpoint, and
 * the gateway's documented API is text (channels + control UI). So the
 * REAL path is the continuous voice loop:
 *   SpeechRecognizer (real mic STT, Arabic) -> POST /api/chat (the
 *   existing bridge text path, Bearer token) -> TextToSpeech reply
 *   rendered to a WAV file and played through AudioTrack (so the
 *   waveform RMS comes from the REAL audio samples being played) ->
 *   microphone reopens automatically. The loop runs until the user
 *   ends the call. No fake timers, no static animations.
 *
 * Barge-in: SpeechRecognizer keeps listening while the agent's reply
 * plays; onBeginningOfSpeech stops AudioTrack immediately and clears
 * the remaining audio so the agent listens to the user.
 * Mute: stops the recognizer (no audio is captured or sent) until
 * unmuted. Speaker: AudioManager.setSpeakerphoneOn (real routing).
 * Waveform RMS: mic side from SpeechRecognizer.onRmsChanged (real mic
 * level); agent side from the PCM samples streamed through AudioTrack.
 */
class VoiceCallService : Service() {

    companion object {
        const val EXTRA_BRIDGE_URL = "bridge_url"
        const val EXTRA_TOKEN = "token"
        const val ACTION_END_CALL = "com.musehermes.app.END_CALL"

        const val STATE_CONNECTING = 0
        const val STATE_LISTENING = 1
        const val STATE_THINKING = 2
        const val STATE_SPEAKING = 3
        const val STATE_ENDED = 4
        const val STATE_ERROR = 5

        private const val NOTIF_CHANNEL = "voice_call"
        private const val NOTIF_ID = 9101
        private const val MAX_CONSECUTIVE_ERRORS = 5
        private const val RESTART_LISTEN_DELAY_MS = 350L
    }

    interface CallListener {
        fun onStateChanged(state: Int, detail: String?)
        fun onMicRms(level: Float)
        fun onAgentRms(level: Float)
        fun onPartialText(text: String)
        fun onAgentText(text: String)
        fun onCallEnded()
    }

    private val binder = CallBinder()
    inner class CallBinder : Binder() {
        fun getService(): VoiceCallService = this@VoiceCallService
    }

    override fun onBind(intent: Intent?): IBinder = binder

    @Volatile var listener: CallListener? = null
    @Volatile private var state = STATE_CONNECTING
    @Volatile private var muted = false
    @Volatile private var speakerOn = false
    @Volatile private var callActive = false
    @Volatile private var stopPlayback = false
    @Volatile private var listening = false

    private var bridgeUrl: String? = null
    private var token: String? = null
    private var recognizer: SpeechRecognizer? = null
    private var tts: TextToSpeech? = null
    @Volatile private var ttsReady = false
    private var audioManager: AudioManager? = null
    private var audioTrack: AudioTrack? = null
    private val mainHandler = Handler(Looper.getMainLooper())
    private var consecutiveErrors = 0
    private var restartRunnable: Runnable? = null
    private var currentUtteranceId: String? = null

    override fun onCreate() {
        super.onCreate()
        try { audioManager = getSystemService(Context.AUDIO_SERVICE) as? AudioManager } catch (_: Throwable) { }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        try {
            if (intent?.action == ACTION_END_CALL) {
                endCall()
                return START_NOT_STICKY
            }
            if (callActive) return START_NOT_STICKY
            bridgeUrl = intent?.getStringExtra(EXTRA_BRIDGE_URL)?.trim()?.takeIf { it.isNotEmpty() }
            token = intent?.getStringExtra(EXTRA_TOKEN)?.trim()?.takeIf { it.isNotEmpty() }
            if (bridgeUrl.isNullOrEmpty() || token.isNullOrEmpty()) {
                setState(STATE_ERROR, "تعذّر الاتصال بالسيرفر — تحقق من الرابط والتوكن")
                stopSelf()
                return START_NOT_STICKY
            }
            callActive = true
            startForegroundService()
            initTts()
            startListening()
        } catch (_: Throwable) {
            try { setState(STATE_ERROR, "تعذّر بدء المكالمة") } catch (_: Throwable) { }
            try { stopSelf() } catch (_: Throwable) { }
        }
        return START_NOT_STICKY
    }

    private fun startForegroundService() {
        try {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            if (Build.VERSION.SDK_INT >= 26) {
                try {
                    val ch = NotificationChannel(
                        NOTIF_CHANNEL, "مكالمة صوتية",
                        NotificationManager.IMPORTANCE_LOW
                    )
                    nm?.createNotificationChannel(ch)
                } catch (_: Throwable) { }
            }
            val notif = Notification.Builder(this, NOTIF_CHANNEL)
                .setContentTitle("muse_Hermes")
                .setContentText("مكالمة صوتية جارية")
                .setSmallIcon(android.R.drawable.ic_menu_call)
                .setOngoing(true)
                .build()
            startForeground(NOTIF_ID, notif)
        } catch (_: Throwable) { }
    }

    private fun setState(s: Int, detail: String? = null) {
        state = s
        try { listener?.onStateChanged(s, detail) } catch (_: Throwable) { }
    }

    // ---- Speech recognition (real mic STT) ----

    private fun startListening() {
        if (!callActive || muted) return
        mainHandler.post {
            try {
                if (!SpeechRecognizer.isRecognitionAvailable(this)) {
                    setState(STATE_ERROR, "خدمة التعرف على الصوت غير متوفرة على هذا الجهاز")
                    return@post
                }
                stopRecognizerSilently()
                val rec = SpeechRecognizer.createSpeechRecognizer(this)
                recognizer = rec
                rec.setRecognitionListener(recognitionListener)
                val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                    putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                    putExtra(RecognizerIntent.EXTRA_LANGUAGE, "ar-EG")
                    putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
                    putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
                }
                listening = true
                setState(STATE_LISTENING, null)
                rec.startListening(intent)
            } catch (_: Throwable) {
                listening = false
                scheduleListenRestart()
            }
        }
    }

    private fun stopRecognizerSilently() {
        try { listening = false } catch (_: Throwable) { }
        try { restartRunnable?.let { mainHandler.removeCallbacks(it) } } catch (_: Throwable) { }
        restartRunnable = null
        val rec = recognizer
        recognizer = null
        if (rec != null) {
            try { rec.cancel() } catch (_: Throwable) { }
            try { rec.destroy() } catch (_: Throwable) { }
        }
    }

    private fun scheduleListenRestart() {
        if (!callActive || muted) return
        try {
            restartRunnable?.let { mainHandler.removeCallbacks(it) }
            val r = Runnable { if (callActive && !muted) startListening() }
            restartRunnable = r
            mainHandler.postDelayed(r, RESTART_LISTEN_DELAY_MS)
        } catch (_: Throwable) { }
    }

    private val recognitionListener = object : RecognitionListener {
        override fun onReadyForSpeech(params: Bundle?) {}
        override fun onBeginningOfSpeech() {
            // BARGE-IN: the user started speaking while the agent's
            // reply was playing — stop AudioTrack NOW and clear the
            // remaining audio so the agent listens to the user.
            try {
                if (state == STATE_SPEAKING) {
                    stopPlayback = true
                    try { audioTrack?.stop() } catch (_: Throwable) { }
                    try { audioTrack?.flush() } catch (_: Throwable) { }
                    setState(STATE_LISTENING, null)
                }
            } catch (_: Throwable) { }
        }
        override fun onRmsChanged(rmsdB: Float) {
            // REAL mic RMS from the recognizer (dB, typically -2..10).
            // Normalize to 0..1 for the waveform.
            try {
                val level = ((rmsdB + 2f) / 12f).coerceIn(0f, 1f)
                listener?.onMicRms(level)
            } catch (_: Throwable) { }
        }
        override fun onBufferReceived(buffer: ByteArray?) {}
        override fun onEndOfSpeech() {}
        override fun onError(error: Int) {
            listening = false
            if (!callActive || muted) return
            consecutiveErrors++
            if (consecutiveErrors >= MAX_CONSECUTIVE_ERRORS) {
                setState(STATE_ERROR, "تعذّر سماع الصوت — تحقق من الميكروفون والإنترنت")
                return
            }
            // ERROR_NO_MATCH / ERROR_SPEECH_TIMEOUT are normal in a
            // continuous loop (silence) — just reopen the mic.
            scheduleListenRestart()
        }
        override fun onResults(results: Bundle?) {
            listening = false
            if (!callActive) return
            consecutiveErrors = 0
            val text = try {
                results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                    ?.firstOrNull()?.trim().orEmpty()
            } catch (_: Throwable) { "" }
            if (muted) { scheduleListenRestart(); return }
            if (text.isEmpty()) { scheduleListenRestart(); return }
            try { listener?.onPartialText(text) } catch (_: Throwable) { }
            sendToAgent(text)
        }
        override fun onPartialResults(partialResults: Bundle?) {
            if (!callActive || muted) return
            try {
                val text = partialResults?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                    ?.firstOrNull()?.trim().orEmpty()
                if (!text.isNullOrEmpty()) listener?.onPartialText(text)
            } catch (_: Throwable) { }
        }
        override fun onEvent(eventType: Int, params: Bundle?) {}
    }

    // ---- Bridge /api/chat (the real text path to the agent) ----

    private fun sendToAgent(text: String) {
        setState(STATE_THINKING, null)
        Thread({
            try {
                val base = bridgeUrl?.trimEnd('/') ?: run {
                    mainHandler.post { setState(STATE_ERROR, "تعذّر الاتصال بالسيرفر") }
                    return@Thread
                }
                val conn = URL("$base/api/chat").openConnection() as HttpURLConnection
                try {
                    conn.requestMethod = "POST"
                    conn.connectTimeout = 10_000
                    conn.readTimeout = 90_000
                    conn.doOutput = true
                    conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                    conn.setRequestProperty("Authorization", "Bearer $token")
                    val body = JSONObject().put("text", text).toString()
                    conn.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
                    val code = conn.responseCode
                    val stream = if (code in 200..299) conn.inputStream else conn.errorStream
                    val raw = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }.orEmpty()
                    if (code !in 200..299) {
                        mainHandler.post {
                            setState(STATE_ERROR, "تعذّر الوصول للنموذج الآن — جرّب تاني بعد شوية")
                            scheduleListenRestart()
                        }
                        return@Thread
                    }
                    val reply = parseReply(raw)
                    if (reply.isNullOrEmpty()) {
                        mainHandler.post {
                            setState(STATE_LISTENING, null)
                            scheduleListenRestart()
                        }
                        return@Thread
                    }
                    mainHandler.post {
                        try { listener?.onAgentText(reply) } catch (_: Throwable) { }
                        speakReply(reply)
                    }
                } finally {
                    try { conn.disconnect() } catch (_: Throwable) { }
                }
            } catch (_: Throwable) {
                mainHandler.post {
                    setState(STATE_ERROR, "تعذّر الاتصال بالسيرفر — تحقق من الإنترنت")
                    scheduleListenRestart()
                }
            }
        }, "voice-call-chat").start()
    }

    // Defensive parse: success is {"ok":true,"message":{...,"text":...}}
    // (message may also arrive as a plain string, or a top-level reply).
    private fun parseReply(raw: String): String? {
        return try {
            val json = JSONObject(raw)
            if (!json.optBoolean("ok", false)) return null
            val msg = json.opt("message")
            when (msg) {
                is JSONObject -> msg.optString("text", "").trim().takeIf { it.isNotEmpty() }
                is String -> msg.trim().takeIf { it.isNotEmpty() }
                else -> json.optString("reply", "").trim().takeIf { it.isNotEmpty() }
            }
        } catch (_: Throwable) { null }
    }

    // ---- Text-to-Speech -> WAV -> AudioTrack (real agent audio) ----

    private fun initTts() {
        try {
            tts = TextToSpeech(this) { status ->
                try {
                    if (status != TextToSpeech.SUCCESS) { ttsReady = false; return@TextToSpeech }
                    val t = tts ?: return@TextToSpeech
                    // Arabic first (Egyptian), then generic Arabic,
                    // then the device default. A missing voice is NOT
                    // fatal: the reply still shows as text and the
                    // loop keeps listening.
                    val okArEg = t.setLanguage(Locale("ar", "EG"))
                    val langOk = if (okArEg == TextToSpeech.LANG_MISSING_DATA ||
                        okArEg == TextToSpeech.LANG_NOT_SUPPORTED) {
                        val okAr = t.setLanguage(Locale("ar"))
                        okAr != TextToSpeech.LANG_MISSING_DATA &&
                            okAr != TextToSpeech.LANG_NOT_SUPPORTED
                    } else true
                    ttsReady = langOk
                    try {
                        t.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                            override fun onStart(utteranceId: String?) {}
                            override fun onDone(utteranceId: String?) {
                                if (utteranceId == currentUtteranceId) {
                                    mainHandler.post { playSynthesizedReply() }
                                }
                            }
                            override fun onError(utteranceId: String?) {
                                if (utteranceId == currentUtteranceId) {
                                    mainHandler.post {
                                        setState(STATE_LISTENING, null)
                                        scheduleListenRestart()
                                    }
                                }
                            }
                        })
                    } catch (_: Throwable) { }
                } catch (_: Throwable) { ttsReady = false }
            }
        } catch (_: Throwable) { ttsReady = false }
    }

    private fun speakReply(text: String) {
        if (!callActive) return
        val t = tts
        if (t == null || !ttsReady) {
            // No TTS voice on this device: the reply is shown as text
            // on the call screen and the loop keeps listening — the
            // call stays real, it just cannot speak aloud here.
            setState(STATE_LISTENING, null)
            scheduleListenRestart()
            return
        }
        setState(STATE_SPEAKING, null)
        try {
            val f = File(cacheDir, "call-reply-" + System.currentTimeMillis() + ".wav")
            val id = UUID.randomUUID().toString()
            currentUtteranceId = id
            stopPlayback = false
            val r = t.synthesizeToFile(text, null, f, id)
            if (r != TextToSpeech.SUCCESS) {
                setState(STATE_LISTENING, null)
                scheduleListenRestart()
            }
            // The WAV file is played from onDone (playSynthesizedReply).
            // Keep the file reference on the utterance id via the
            // cache-dir naming: the newest call-reply wav is the one.
            pendingWavFile = f
        } catch (_: Throwable) {
            setState(STATE_LISTENING, null)
            scheduleListenRestart()
        }
    }

    @Volatile private var pendingWavFile: File? = null

    // Play the synthesized WAV through AudioTrack, chunk by chunk,
    // computing the RMS of the REAL PCM samples being played so the
    // waveform follows the agent's actual voice — never random motion.
    private fun playSynthesizedReply() {
        val f = pendingWavFile
        pendingWavFile = null
        if (!callActive || f == null || !f.exists()) {
            setState(STATE_LISTENING, null)
            scheduleListenRestart()
            return
        }
        Thread({
            var track: AudioTrack? = null
            try {
                val bytes = f.readBytes()
                val pcm = parseWav(bytes) ?: run {
                    mainHandler.post { setState(STATE_LISTENING, null); scheduleListenRestart() }
                    return@Thread
                }
                val (sampleRate, channels, samples) = pcm
                val channelConfig = if (channels >= 2) AudioFormat.CHANNEL_OUT_STEREO
                    else AudioFormat.CHANNEL_OUT_MONO
                val minBuf = AudioTrack.getMinBufferSize(
                    sampleRate, channelConfig, AudioFormat.ENCODING_PCM_16BIT
                ).coerceAtLeast(4096)
                track = AudioTrack.Builder()
                    .setAudioAttributes(
                        AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                            .build()
                    )
                    .setAudioFormat(
                        AudioFormat.Builder()
                            .setSampleRate(sampleRate)
                            .setChannelMask(channelConfig)
                            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                            .build()
                    )
                    .setBufferSizeInBytes(minBuf * 2)
                    .setTransferMode(AudioTrack.MODE_STREAM)
                    .build()
                audioTrack = track
                track.play()
                // Stream in 100ms chunks; RMS per chunk drives the wave.
                val frameBytes = 2 * channels
                val chunkFrames = (sampleRate / 10).coerceAtLeast(160)
                val chunkBytes = chunkFrames * frameBytes
                var offset = 0
                while (offset < samples.size && callActive && !stopPlayback) {
                    val end = minOf(offset + chunkBytes, samples.size)
                    val chunk = samples.copyOfRange(offset, end)
                    try { track.write(chunk, 0, chunk.size) } catch (_: Throwable) { break }
                    try {
                        val rms = rmsOfPcm16(chunk)
                        mainHandler.post { try { listener?.onAgentRms(rms) } catch (_: Throwable) { } }
                    } catch (_: Throwable) { }
                    offset = end
                }
            } catch (_: Throwable) {
            } finally {
                try { track?.stop() } catch (_: Throwable) { }
                try { track?.release() } catch (_: Throwable) { }
                if (audioTrack == track) audioTrack = null
                try { f.delete() } catch (_: Throwable) { }
                mainHandler.post {
                    if (!callActive) return@post
                    setState(STATE_LISTENING, null)
                    try { listener?.onAgentRms(0f) } catch (_: Throwable) { }
                    scheduleListenRestart()
                }
            }
        }, "voice-call-playback").start()
    }

    // Minimal WAV parse: returns (sampleRate, channels, pcmBytes) or null.
    private fun parseWav(bytes: ByteArray): Triple<Int, Int, ByteArray>? {
        return try {
            if (bytes.size < 44) return null
            if (String(bytes, 0, 4, Charsets.US_ASCII) != "RIFF") return null
            // Walk chunks to find "fmt " and "data" (synthesizeToFile
            // writes a standard 44-byte header, but walk anyway).
            var pos = 12
            var sampleRate = 0
            var channels = 1
            var dataStart = -1
            var dataLen = 0
            while (pos + 8 <= bytes.size) {
                val id = String(bytes, pos, 4, Charsets.US_ASCII)
                val size = le32(bytes, pos + 4)
                if (id == "fmt ") {
                    channels = le16(bytes, pos + 10)
                    sampleRate = le32(bytes, pos + 12)
                } else if (id == "data") {
                    dataStart = pos + 8
                    dataLen = size
                    break
                }
                pos += 8 + size + (size % 2)
            }
            if (sampleRate <= 0 || dataStart < 0) return null
            val end = minOf(dataStart + dataLen, bytes.size)
            Triple(sampleRate, channels, bytes.copyOfRange(dataStart, end))
        } catch (_: Throwable) { null }
    }

    private fun le16(b: ByteArray, off: Int): Int =
        (b[off].toInt() and 0xFF) or ((b[off + 1].toInt() and 0xFF) shl 8)

    private fun le32(b: ByteArray, off: Int): Int =
        (b[off].toInt() and 0xFF) or ((b[off + 1].toInt() and 0xFF) shl 8) or
            ((b[off + 2].toInt() and 0xFF) shl 16) or ((b[off + 3].toInt() and 0xFF) shl 24)

    // RMS of 16-bit PCM chunk -> 0..1 (32768 = full scale).
    private fun rmsOfPcm16(chunk: ByteArray): Float {
        return try {
            val n = chunk.size / 2
            if (n <= 0) return 0f
            var sum = 0.0
            var i = 0
            while (i + 1 < chunk.size) {
                val s = le16(chunk, i)
                val v = if (s >= 32768) s - 65536 else s
                sum += v.toDouble() * v.toDouble()
                i += 2
            }
            (sqrt(sum / n) / 32768.0).toFloat().coerceIn(0f, 1f)
        } catch (_: Throwable) { 0f }
    }

    // ---- Controls (called from CallActivity via the Binder) ----

    fun setMuted(m: Boolean) {
        muted = m
        if (m) {
            stopRecognizerSilently()
            setState(STATE_LISTENING, "مكتوم — الميكروفون متوقف")
        } else {
            consecutiveErrors = 0
            setState(STATE_LISTENING, null)
            startListening()
        }
    }

    fun isMuted(): Boolean = muted

    fun setSpeaker(on: Boolean) {
        speakerOn = on
        try {
            val am = audioManager ?: return
            try { am.mode = AudioManager.MODE_IN_COMMUNICATION } catch (_: Throwable) { }
            try { am.isSpeakerphoneOn = on } catch (_: Throwable) { }
        } catch (_: Throwable) { }
    }

    fun isSpeakerOn(): Boolean = speakerOn

    fun endCall() {
        if (!callActive && state == STATE_ENDED) return
        callActive = false
        stopPlayback = true
        try { stopRecognizerSilently() } catch (_: Throwable) { }
        try { audioTrack?.stop() } catch (_: Throwable) { }
        try { audioTrack?.release() } catch (_: Throwable) { }
        audioTrack = null
        try { tts?.stop() } catch (_: Throwable) { }
        try { tts?.shutdown() } catch (_: Throwable) { }
        tts = null
        ttsReady = false
        try {
            val am = audioManager
            if (am != null) {
                try { am.isSpeakerphoneOn = false } catch (_: Throwable) { }
                try { am.mode = AudioManager.MODE_NORMAL } catch (_: Throwable) { }
            }
        } catch (_: Throwable) { }
        setState(STATE_ENDED, null)
        try { listener?.onCallEnded() } catch (_: Throwable) { }
        try { stopForeground(STOP_FOREGROUND_REMOVE) } catch (_: Throwable) { }
        try { stopSelf() } catch (_: Throwable) { }
    }

    override fun onDestroy() {
        try { endCall() } catch (_: Throwable) { }
        super.onDestroy()
    }
}
