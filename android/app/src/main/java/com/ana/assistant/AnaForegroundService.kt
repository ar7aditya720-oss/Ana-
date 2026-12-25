package com.ana.assistant

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.content.res.Configuration
import android.media.AudioManager
import android.media.ToneGenerator
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.provider.Settings
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import androidx.core.app.NotificationCompat
import java.util.Locale

/**
 * Foreground service hosting Ana's background microphone listeners (Hey Ana + Double-Clap),
 * offline TTS feedback, and the FloatingOrbController overlay.
 */
class AnaForegroundService : Service(), TextToSpeech.OnInitListener {
    private lateinit var prefs: AnaPreferences
    private lateinit var modelManager: VoskModelManager
    private lateinit var learner: AdaptiveIntentLearner
    private lateinit var appResolver: InstalledAppResolver
    private lateinit var voiceProfileManager: VoiceProfileManager
    private lateinit var router: CommandRouter
    private lateinit var overlay: FloatingOrbController
    private var activeSessionUntilMs: Long = 0L
    private var wakeEngine: WakeWordEngine? = null
    private var tts: TextToSpeech? = null
    private val mainHandler = Handler(Looper.getMainLooper())

    override fun onCreate() {
        super.onCreate()
        prefs = AnaPreferences(this)
        modelManager = VoskModelManager(this)
        learner = AdaptiveIntentLearner(this)
        appResolver = InstalledAppResolver(this)
        voiceProfileManager = VoiceProfileManager(this)
        router = CommandRouter(this, learner, appResolver, voiceProfileManager, prefs)

        overlay = FloatingOrbController(
            context = this,
            prefs = prefs,
            onSpeakPressed = { handleOverlaySpeakTap() },
            onCommandSubmitted = { text -> executeTextCommand(text) },
            onHidePressed = {
                prefs.floatingOrbEnabled = false
                overlay.hide()
                stopSelfIfIdle()
            }
        )

        tts = TextToSpeech(this, this).apply {
            setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                override fun onStart(utteranceId: String?) {
                    wakeEngine?.setMutedForSpeaking(true)
                }

                override fun onDone(utteranceId: String?) {
                    wakeEngine?.setMutedForSpeaking(false)
                    mainHandler.post {
                        val inActiveSession = System.currentTimeMillis() < activeSessionUntilMs
                        if (utteranceId == "ana_wake_ack" || (utteranceId == "ana_reply" && inActiveSession)) {
                            AnaStateBus.setState(AssistantState.LISTENING, "Listening…")
                            wakeEngine?.startCommandCaptureWindow()
                        } else {
                            refreshListeningState()
                        }
                    }
                }

                @Deprecated("Deprecated in Java")
                override fun onError(utteranceId: String?) {
                    wakeEngine?.setMutedForSpeaking(false)
                    mainHandler.post { refreshListeningState() }
                }
            })
        }

        wakeEngine = WakeWordEngine(
            modelManager = modelManager,
            prefs = prefs,
            onWakeDetected = { handleWakeActivation("Hey Ana detected") },
            onDoubleClapDetected = { handleDoubleClapActivation() },
            onOfflineCommandCaptured = { text, pcm -> handleCapturedSpeech(text, pcm) },
            onEngineError = { msg ->
                mainHandler.post {
                    AnaStateBus.setState(AssistantState.ERROR, msg)
                    updateNotification(msg)
                }
            }
        )

        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP_ALL -> {
                prefs.heyAnaEnabled = false
                prefs.doubleClapEnabled = false
                prefs.floatingOrbEnabled = false
                wakeEngine?.stop()
                overlay.hide()
                AnaStateBus.update {
                    it.copy(
                        state = AssistantState.DISABLED,
                        statusMessage = AssistantState.DISABLED.label,
                        serviceRunning = false,
                        wakeWordActive = false,
                        doubleClapActive = false,
                        overlayShowing = false
                    )
                }
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_HIDE_ORB -> {
                prefs.floatingOrbEnabled = false
                overlay.hide()
                stopSelfIfIdle()
                return START_STICKY
            }
            ACTION_PAUSE_MIC -> {
                wakeEngine?.stop()
                return START_STICKY
            }
            ACTION_RESUME_MIC -> {
                val hasMic = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
                if (hasMic && (prefs.heyAnaEnabled || prefs.doubleClapEnabled)) {
                    wakeEngine?.start()
                }
                return START_STICKY
            }
            ACTION_SHOW_ORB -> {
                prefs.floatingOrbEnabled = true
            }
        }

        val needsMic = prefs.heyAnaEnabled || prefs.doubleClapEnabled
        val hasMicPerm = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

        if (needsMic && !hasMicPerm) {
            prefs.heyAnaEnabled = false
            prefs.doubleClapEnabled = false
            AnaStateBus.setState(AssistantState.PERMISSION_REQUIRED, "Microphone permission required for listening.")
        }

        val activeMic = (prefs.heyAnaEnabled || prefs.doubleClapEnabled) && hasMicPerm
        val notif = buildNotification(
            if (activeMic) "Ana is listening in background" else "Ana floating assistant active"
        )

        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                val fgType = if (activeMic && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
                } else {
                    0
                }
                if (fgType != 0) {
                    startForeground(NOTIFICATION_ID, notif, fgType)
                } else {
                    startForeground(NOTIFICATION_ID, notif)
                }
            } else {
                startForeground(NOTIFICATION_ID, notif)
            }
        } catch (_: Exception) {
            AnaStateBus.setState(
                AssistantState.ERROR,
                "Background mic restricted by OS. Reopen Ana to activate."
            )
            stopSelf()
            return START_NOT_STICKY
        }

        if (prefs.floatingOrbEnabled && Settings.canDrawOverlays(this)) {
            overlay.show()
        } else {
            overlay.hide()
        }

        wakeEngine?.stop()
        if (activeMic) {
            wakeEngine?.start()
        }

        AnaStateBus.update {
            it.copy(
                serviceRunning = true,
                wakeWordActive = prefs.heyAnaEnabled && hasMicPerm,
                doubleClapActive = prefs.doubleClapEnabled && hasMicPerm,
                modelReady = modelManager.isModelReady()
            )
        }
        refreshListeningState()
        stopSelfIfIdle()
        return START_STICKY
    }

    private fun handleWakeActivation(reason: String) {
        mainHandler.post {
            if (System.currentTimeMillis() < activeSessionUntilMs) return@post
            activeSessionUntilMs = System.currentTimeMillis() + 60000L
            playChime()
            AnaStateBus.setState(AssistantState.LISTENING, "Listening…")
            if (Settings.canDrawOverlays(this)) {
                overlay.show(autoHideAfterMs = 60000L)
            }
            // Start capturing command right after the short chime (like Siri) without slow TTS delay
            mainHandler.postDelayed({
                wakeEngine?.startCommandCaptureWindow()
            }, 180L)
        }
    }

    private fun handleDoubleClapActivation() {
        mainHandler.post {
            if (System.currentTimeMillis() < activeSessionUntilMs) return@post
            activeSessionUntilMs = System.currentTimeMillis() + 60000L
            playChime()
            AnaStateBus.setState(AssistantState.LISTENING, "Listening…")
            if (Settings.canDrawOverlays(this)) {
                overlay.show(autoHideAfterMs = 60000L)
            } else {
                val i = Intent(this, MainActivity::class.java).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                }
                startActivity(i)
            }
            if (modelManager.isModelReady()) {
                mainHandler.postDelayed({
                    wakeEngine?.startCommandCaptureWindow()
                }, 180L)
            } else {
                AnaStateBus.setState(AssistantState.IDLE, "Double-clap activated Hey.")
                if (overlay.isShowing() && !prefs.floatingOrbEnabled) {
                    overlay.scheduleAutoHide(60000L)
                }
            }
        }
    }

    private fun handleOverlaySpeakTap() {
        val hasMic = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        if (!hasMic) {
            AnaStateBus.setState(AssistantState.PERMISSION_REQUIRED, "Grant microphone permission in Ana.")
            return
        }
        if (modelManager.isModelReady() && wakeEngine?.isRunning() == true) {
            AnaStateBus.setState(AssistantState.LISTENING, "Listening…")
            wakeEngine?.startCommandCaptureWindow()
        } else {
            val i = Intent(this, MainActivity::class.java).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                putExtra(MainActivity.EXTRA_START_VOICE, true)
            }
            startActivity(i)
        }
    }

    private fun handleCapturedSpeech(transcript: String, pcm: ShortArray) {
        mainHandler.post {
            if (transcript.isBlank()) {
                // Empty/noise-only captures end this turn. Automatically reopening capture here
                // creates an unbounded retry loop and repeated prompts in quiet rooms.
                AnaStateBus.setState(AssistantState.IDLE, "I didn't catch a command. Tap Speak to try again.")
                activeSessionUntilMs = 0L
                if (overlay.isShowing() && !prefs.floatingOrbEnabled) {
                    overlay.scheduleAutoHide(60000L)
                }
                refreshListeningState()
                return@post
            }
            activeSessionUntilMs = System.currentTimeMillis() + 60000L
            AnaStateBus.update {
                it.copy(
                    state = AssistantState.PROCESSING,
                    statusMessage = "Processing…",
                    lastTranscript = transcript
                )
            }

            if (prefs.voiceVerificationEnabled && voiceProfileManager.isEnrolled()) {
                val res = voiceProfileManager.verify(pcm, prefs.voiceVerifyThreshold)
                if (!res.accepted) {
                    speak(res.reason, "ana_reply")
                    return@post
                }
            }
            executeTextCommand(transcript)
        }
    }

    private fun executeTextCommand(text: String) {
        AnaStateBus.update {
            it.copy(
                state = AssistantState.PROCESSING,
                statusMessage = "Processing…",
                lastTranscript = text
            )
        }
        val lower = text.trim().lowercase()
        if (prefs.lanSyncEnabled && (lower.startsWith("dictate on pc ") || lower.startsWith("type on pc "))) {
            val pcText = text.trim().replaceFirst(Regex("^(?:dictate|type)\\s+on\\s+pc\\s+", RegexOption.IGNORE_CASE), "")
            LanSyncBridge.sendDictationToPeer(prefs.lanPeerHost, prefs.lanPeerPort, prefs.lanPairingToken, pcText) { _, reply ->
                mainHandler.post { speak(reply, "ana_reply") }
            }
            return
        }
        if (prefs.lanSyncEnabled && (lower.startsWith("on pc ") || lower.startsWith("pc "))) {
            val pcCmd = text.trim().replaceFirst(Regex("^(?:on\\s+)?pc\\s+", RegexOption.IGNORE_CASE), "")
            LanSyncBridge.sendCommandToPeer(prefs.lanPeerHost, prefs.lanPeerPort, prefs.lanPairingToken, pcCmd) { _, reply ->
                mainHandler.post { speak(reply, "ana_reply") }
            }
            return
        }
        val outcome = router.execute(text)
        if (outcome.requiresBiometric) {
            val i = Intent(this, MainActivity::class.java).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                putExtra(MainActivity.EXTRA_PENDING_COMMAND, text)
            }
            startActivity(i)
            speak(outcome.reply, "ana_reply")
            return
        }
        if (outcome.quitSelf) {
            prefs.heyAnaEnabled = false
            prefs.doubleClapEnabled = false
            prefs.floatingOrbEnabled = false
            wakeEngine?.stop()
            overlay.hide()
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return
        }
        if (outcome.hideUi) {
            activeSessionUntilMs = 0L
            prefs.floatingOrbEnabled = false
            overlay.hide()
            stopSelfIfIdle()
        } else if (overlay.isShowing() && !prefs.floatingOrbEnabled) {
            overlay.scheduleAutoHide(60000L)
        }
        speak(outcome.reply, "ana_reply")
    }

    private fun speak(message: String, utteranceId: String) {
        AnaStateBus.setState(AssistantState.SPEAKING, message)
        val engine = tts
        if (engine != null) {
            wakeEngine?.setMutedForSpeaking(true)
            engine.speak(message, TextToSpeech.QUEUE_FLUSH, null, utteranceId)
        } else {
            refreshListeningState()
        }
    }

    private fun refreshListeningState() {
        val active = (prefs.heyAnaEnabled || prefs.doubleClapEnabled) &&
            checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        if (active) {
            val label = buildString {
                if (prefs.heyAnaEnabled) append("Hey wake active")
                if (prefs.heyAnaEnabled && prefs.doubleClapEnabled) append(" • ")
                if (prefs.doubleClapEnabled) append("Double-clap active")
            }
            AnaStateBus.setState(AssistantState.LISTENING, label)
            updateNotification(label)
        } else if (overlay.isShowing()) {
            AnaStateBus.setState(AssistantState.IDLE, "Floating orb ready")
            updateNotification("Ana floating orb ready")
        } else {
            AnaStateBus.setState(AssistantState.IDLE, AssistantState.IDLE.label)
        }
    }

    private fun playChime() {
        try {
            val tg = ToneGenerator(AudioManager.STREAM_NOTIFICATION, 65)
            tg.startTone(ToneGenerator.TONE_PROP_ACK, 120)
            mainHandler.postDelayed({ tg.release() }, 200)
        } catch (_: Exception) {
        }
    }

    private fun stopSelfIfIdle() {
        val activeMic = (prefs.heyAnaEnabled || prefs.doubleClapEnabled) &&
            checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        if (!activeMic && !prefs.floatingOrbEnabled) {
            AnaStateBus.update {
                it.copy(serviceRunning = false, wakeWordActive = false, doubleClapActive = false, overlayShowing = false)
            }
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
        }
    }

    private fun createNotificationChannel() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val ch = NotificationChannel(
            CHANNEL_ID,
            "Hey Background Service",
            NotificationManager.IMPORTANCE_MIN
        ).apply {
            description = "Silent background listener for Hey."
            setShowBadge(false)
        }
        nm.createNotificationChannel(ch)
    }

    private fun updateNotification(text: String) {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(NOTIFICATION_ID, buildNotification(text))
    }

    private fun buildNotification(text: String): Notification {
        val openIntent = PendingIntent.getActivity(
            this,
            1,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val stopIntent = PendingIntent.getService(
            this,
            2,
            Intent(this, AnaForegroundService::class.java).apply { action = ACTION_STOP_ALL },
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle("Hey")
            .setContentText(text)
            .setPriority(NotificationCompat.PRIORITY_MIN)
            .setSilent(true)
            .setShowWhen(false)
            .setOngoing(true)
            .setContentIntent(openIntent)
            .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Stop", stopIntent)
            .build()
    }

    override fun onInit(status: Int) {
        if (status == TextToSpeech.SUCCESS) {
            tts?.language = Locale.US
        }
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        overlay.onScreenConfigurationChanged()
    }

    override fun onDestroy() {
        wakeEngine?.stop()
        overlay.hide()
        tts?.stop()
        tts?.shutdown()
        AnaStateBus.update {
            it.copy(serviceRunning = false, wakeWordActive = false, doubleClapActive = false, overlayShowing = false)
        }
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        const val CHANNEL_ID = "ana_listening"
        const val NOTIFICATION_ID = 1001
        const val ACTION_SYNC_STATE = "com.ana.assistant.SYNC_STATE"
        const val ACTION_STOP_ALL = "com.ana.assistant.STOP_ALL"
        const val ACTION_SHOW_ORB = "com.ana.assistant.SHOW_ORB"
        const val ACTION_HIDE_ORB = "com.ana.assistant.HIDE_ORB"
        const val ACTION_PAUSE_MIC = "com.ana.assistant.PAUSE_MIC"
        const val ACTION_RESUME_MIC = "com.ana.assistant.RESUME_MIC"

        fun syncService(context: Context) {
            val prefs = AnaPreferences(context)
            val shouldRun = prefs.heyAnaEnabled || prefs.doubleClapEnabled || prefs.floatingOrbEnabled
            val intent = Intent(context, AnaForegroundService::class.java).apply {
                action = if (shouldRun) ACTION_SYNC_STATE else ACTION_STOP_ALL
            }
            if (shouldRun) {
                context.startForegroundService(intent)
            } else {
                context.stopService(Intent(context, AnaForegroundService::class.java))
            }
        }
    }
}
