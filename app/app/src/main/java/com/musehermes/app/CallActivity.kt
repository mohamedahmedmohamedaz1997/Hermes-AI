package com.musehermes.app

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.os.Bundle
import android.os.IBinder
import android.util.AttributeSet
import android.view.HapticFeedbackConstants
import android.view.View
import android.widget.Button
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import kotlin.math.min

/**
 * v1.3.9: live voice call screen — REAL, no mock UI. Binds to
 * VoiceCallService, which owns the audio loop (STT -> /api/chat ->
 * TTS via AudioTrack). Every control here drives the real service:
 * mute stops the recognizer, speaker switches AudioManager routing,
 * end closes the service and returns to the chat. The waveform is
 * driven ONLY by real RMS levels (mic from SpeechRecognizer, agent
 * from the PCM played through AudioTrack) — never random motion.
 */
class CallActivity : AppCompatActivity() {

    private var service: VoiceCallService? = null
    private var bound = false
    private var callStarted = false

    private var statusText: TextView? = null
    private var partialText: TextView? = null
    private var agentText: TextView? = null
    private var waveView: WaveformView? = null
    private var muteButton: Button? = null
    private var speakerButton: Button? = null
    private var endButton: Button? = null

    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName?, binder: IBinder?) {
            try {
                val b = binder as? VoiceCallService.CallBinder ?: return
                service = b.getService()
                bound = true
                service?.listener = callListener
            } catch (_: Throwable) { }
        }

        override fun onServiceDisconnected(name: ComponentName?) {
            bound = false
            service = null
        }
    }

    private val callListener = object : VoiceCallService.CallListener {
        override fun onStateChanged(state: Int, detail: String?) {
            runOnUiThread {
                try {
                    statusText?.text = when (state) {
                        VoiceCallService.STATE_CONNECTING -> getString(R.string.call_connecting)
                        VoiceCallService.STATE_LISTENING -> detail ?: getString(R.string.call_listening)
                        VoiceCallService.STATE_THINKING -> getString(R.string.call_thinking)
                        VoiceCallService.STATE_SPEAKING -> getString(R.string.call_speaking)
                        VoiceCallService.STATE_ERROR -> detail ?: getString(R.string.call_error_generic)
                        VoiceCallService.STATE_ENDED -> getString(R.string.call_ended)
                        else -> ""
                    }
                    if (state == VoiceCallService.STATE_ERROR) {
                        detail?.let {
                            Toast.makeText(this@CallActivity, it, Toast.LENGTH_LONG).show()
                        }
                    }
                } catch (_: Throwable) { }
            }
        }

        override fun onMicRms(level: Float) {
            runOnUiThread { try { waveView?.setLevel(level, false) } catch (_: Throwable) { } }
        }

        override fun onAgentRms(level: Float) {
            runOnUiThread { try { waveView?.setLevel(level, true) } catch (_: Throwable) { } }
        }

        override fun onPartialText(text: String) {
            runOnUiThread { try { partialText?.text = text } catch (_: Throwable) { } }
        }

        override fun onAgentText(text: String) {
            runOnUiThread { try { agentText?.text = text } catch (_: Throwable) { } }
        }

        override fun onCallEnded() {
            runOnUiThread {
                try { finish() } catch (_: Throwable) { }
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        try { setContentView(R.layout.activity_call) } catch (_: Throwable) {
            try { finish() } catch (_: Throwable) { }
            return
        }
        try {
            statusText = findViewById(R.id.call_status)
            partialText = findViewById(R.id.call_partial)
            agentText = findViewById(R.id.call_agent_text)
            waveView = findViewById(R.id.call_wave)
            muteButton = findViewById(R.id.btn_mute)
            speakerButton = findViewById(R.id.btn_speaker)
            endButton = findViewById(R.id.btn_end_call)
        } catch (_: Throwable) { }

        muteButton?.setOnClickListener {
            try { it.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY) } catch (_: Throwable) { }
            try {
                val s = service ?: return@setOnClickListener
                val nowMuted = !s.isMuted()
                s.setMuted(nowMuted)
                muteButton?.text = if (nowMuted) getString(R.string.call_unmute) else getString(R.string.call_mute)
            } catch (_: Throwable) { }
        }
        speakerButton?.setOnClickListener {
            try { it.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY) } catch (_: Throwable) { }
            try {
                val s = service ?: return@setOnClickListener
                val nowOn = !s.isSpeakerOn()
                s.setSpeaker(nowOn)
                speakerButton?.text = if (nowOn) getString(R.string.call_speaker_on) else getString(R.string.call_speaker)
            } catch (_: Throwable) { }
        }
        endButton?.setOnClickListener {
            try { it.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY) } catch (_: Throwable) { }
            try { service?.endCall() } catch (_: Throwable) { }
            try { finish() } catch (_: Throwable) { }
        }

        // Bind + start the service with the resolved bridge URL + token
        // MainActivity verified (server URL + token + mic permission +
        // /healthz reachability) before launching this screen.
        try {
            val bridgeUrl = intent.getStringExtra(VoiceCallService.EXTRA_BRIDGE_URL).orEmpty()
            val token = intent.getStringExtra(VoiceCallService.EXTRA_TOKEN).orEmpty()
            if (bridgeUrl.isEmpty() || token.isEmpty()) {
                Toast.makeText(this, getString(R.string.call_error_no_server), Toast.LENGTH_LONG).show()
                finish()
                return
            }
            val svc = Intent(this, VoiceCallService::class.java).apply {
                putExtra(VoiceCallService.EXTRA_BRIDGE_URL, bridgeUrl)
                putExtra(VoiceCallService.EXTRA_TOKEN, token)
            }
            try { startForegroundService(svc) } catch (_: Throwable) { startService(svc) }
            bindService(Intent(this, VoiceCallService::class.java), connection, Context.BIND_AUTO_CREATE)
            callStarted = true
        } catch (_: Throwable) {
            try {
                Toast.makeText(this, getString(R.string.call_error_generic), Toast.LENGTH_LONG).show()
            } catch (_: Throwable) { }
            try { finish() } catch (_: Throwable) { }
        }
    }

    override fun onDestroy() {
        try {
            if (bound) unbindService(connection)
        } catch (_: Throwable) { }
        bound = false
        try { service?.listener = null } catch (_: Throwable) { }
        service = null
        super.onDestroy()
    }
}

/**
 * Real audio waveform: concentric circles whose radius is a pure
 * function of the latest RMS level (0..1) — mic level when the user
 * speaks, agent level while the reply plays. No animation loop, no
 * random motion: when the level is 0 the circles sit at base radius.
 * Agent audio renders in brand_teal; mic input renders in white.
 */
class WaveformView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null
) : View(context, attrs) {

    @Volatile private var level = 0f
    @Volatile private var isAgent = false

    private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 6f
    }
    private val fillPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
    }

    fun setLevel(l: Float, agent: Boolean) {
        level = l.coerceIn(0f, 1f)
        isAgent = agent
        try { postInvalidate() } catch (_: Throwable) { }
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        try {
            val cx = width / 2f
            val cy = height / 2f
            val base = min(width, height) * 0.22f
            val maxR = min(width, height) * 0.48f
            val color = if (isAgent) Color.parseColor("#008069") else Color.WHITE
            // Core circle (filled) + two expanding rings, all scaled
            // by the REAL current RMS level.
            fillPaint.color = color
            fillPaint.alpha = 255
            canvas.drawCircle(cx, cy, base * (0.7f + 0.3f * level), fillPaint)
            paint.color = color
            paint.alpha = 180
            canvas.drawCircle(cx, cy, base + (maxR - base) * level * 0.66f, paint)
            paint.alpha = 90
            canvas.drawCircle(cx, cy, base + (maxR - base) * level, paint)
        } catch (_: Throwable) { }
    }
}
