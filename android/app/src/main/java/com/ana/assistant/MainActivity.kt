package com.ana.assistant

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.webkit.JavascriptInterface
import android.webkit.WebView
import androidx.appcompat.app.AppCompatActivity
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import org.json.JSONObject
import java.util.Locale

class MainActivity : AppCompatActivity(), TextToSpeech.OnInitListener, AnaStateBus.Listener {
    private lateinit var prefs: AnaPreferences
    private lateinit var modelManager: VoskModelManager
    private lateinit var learner: AdaptiveIntentLearner
    private lateinit var appResolver: InstalledAppResolver
    private lateinit var voiceProfileManager: VoiceProfileManager
    private lateinit var router: CommandRouter

    private lateinit var webView: WebView
    private lateinit var tts: TextToSpeech
    private var speechRecognizer: SpeechRecognizer? = null
    private var ttsEnabled = true
    private var uiReady = false
    private var pendingVoiceStart = false
    private var pendingServiceSync = false

    private val micRequest = 41
    private val speechRequest = 42
    private val notifRequest = 43

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = AnaPreferences(this)
        modelManager = VoskModelManager(this)
        learner = AdaptiveIntentLearner(this)
        appResolver = InstalledAppResolver(this)
        voiceProfileManager = VoiceProfileManager(this)
        router = CommandRouter(this, learner, appResolver, voiceProfileManager, prefs)

        tts = TextToSpeech(this, this).apply {
            setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                override fun onStart(utteranceId: String?) {}
                override fun onDone(utteranceId: String?) {
                    runOnUiThread {
                        if (AnaStateBus.current.state == AssistantState.SPEAKING) {
                            AnaStateBus.setState(AssistantState.IDLE, "Ready when you are")
                        }
                    }
                }
                @Deprecated("Deprecated in Java")
                override fun onError(utteranceId: String?) {}
            })
        }

        webView = WebView(this).apply {
            setBackgroundColor(Color.rgb(7, 8, 11))
            fitsSystemWindows = true
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            addJavascriptInterface(HeyJsBridge(), "AndroidHey")
            webViewClient = object : android.webkit.WebViewClient() {
                override fun onPageFinished(view: WebView?, url: String?) {
                    uiReady = true
                    pushSnapshotToWeb(AnaStateBus.current)
                }
            }
            loadUrl("file:///android_asset/hey_ui.html")
        }
        setContentView(webView)

        AnaStateBus.addListener(this)
        handleIncomingIntent(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleIncomingIntent(intent)
    }

    private fun handleIncomingIntent(intent: Intent?) {
        if (intent == null) return
        if (intent.getBooleanExtra(EXTRA_START_VOICE, false)) {
            intent.removeExtra(EXTRA_START_VOICE)
            startSpeech()
        }
        val pendingCmd = intent.getStringExtra(EXTRA_PENDING_COMMAND)
        if (!pendingCmd.isNullOrBlank()) {
            intent.removeExtra(EXTRA_PENDING_COMMAND)
            route(pendingCmd)
        }
    }

    inner class HeyJsBridge {
        @JavascriptInterface
        fun startVoiceListen() {
            runOnUiThread { startSpeech() }
        }

        @JavascriptInterface
        fun executeCommand(cmd: String) {
            runOnUiThread { route(cmd) }
        }

        @JavascriptInterface
        fun setTtsEnabled(enabled: Boolean) {
            ttsEnabled = enabled
            if (!enabled && ::tts.isInitialized) tts.stop()
        }

        @JavascriptInterface
        fun toggleFloatingOrb() {
            runOnUiThread {
                if (!Settings.canDrawOverlays(this@MainActivity)) {
                    requestOverlayPermission()
                } else {
                    prefs.floatingOrbEnabled = !prefs.floatingOrbEnabled
                    AnaForegroundService.syncService(this@MainActivity)
                    pushSnapshotToWeb(AnaStateBus.current)
                }
            }
        }

        @JavascriptInterface
        fun toggleHeyWake() {
            runOnUiThread {
                val next = !prefs.heyAnaEnabled
                if (next && !modelManager.isModelReady()) {
                    AnaStateBus.setState(
                        AssistantState.PERMISSION_REQUIRED,
                        "Download the offline speech model in Settings first."
                    )
                    startActivity(Intent(this@MainActivity, SettingsActivity::class.java))
                    return@runOnUiThread
                }
                prefs.heyAnaEnabled = next
                ensurePermissionsAndSyncService()
                pushSnapshotToWeb(AnaStateBus.current)
            }
        }

        @JavascriptInterface
        fun toggleDoubleClap() {
            runOnUiThread {
                prefs.doubleClapEnabled = !prefs.doubleClapEnabled
                ensurePermissionsAndSyncService()
                pushSnapshotToWeb(AnaStateBus.current)
            }
        }

        @JavascriptInterface
        fun openSettings() {
            runOnUiThread { startActivity(Intent(this@MainActivity, SettingsActivity::class.java)) }
        }

        @JavascriptInterface
        fun openVoiceId() {
            runOnUiThread { startActivity(Intent(this@MainActivity, VoiceEnrollmentActivity::class.java)) }
        }

        @JavascriptInterface
        fun stopMic() {
            runOnUiThread { stopListeningImmediately() }
        }
    }

    private fun requestOverlayPermission() {
        AnaStateBus.setState(AssistantState.PERMISSION_REQUIRED, "Grant 'Display over other apps' permission.")
        try {
            startActivity(
                Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName"))
            )
        } catch (_: Exception) {
            AnaStateBus.setState(AssistantState.ERROR, "Unable to open overlay settings on this device.")
        }
    }

    private fun ensurePermissionsAndSyncService() {
        val needsMic = prefs.heyAnaEnabled || prefs.doubleClapEnabled
        if (needsMic && checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            pendingServiceSync = true
            AnaStateBus.setState(AssistantState.PERMISSION_REQUIRED, "Microphone permission required.")
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), micRequest)
            return
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            pendingServiceSync = true
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), notifRequest)
            return
        }
        AnaForegroundService.syncService(this)
    }

    private fun stopListeningImmediately() {
        try { speechRecognizer?.cancel() } catch (_: Exception) {}
        prefs.heyAnaEnabled = false
        prefs.doubleClapEnabled = false
        if (!prefs.floatingOrbEnabled) {
            startService(Intent(this, AnaForegroundService::class.java).apply {
                action = AnaForegroundService.ACTION_STOP_ALL
            })
        } else {
            AnaForegroundService.syncService(this)
        }
        AnaStateBus.setState(AssistantState.DISABLED, "Background listening stopped.")
        pushSnapshotToWeb(AnaStateBus.current)
    }

    override fun onResume() {
        super.onResume()
        pushSnapshotToWeb(AnaStateBus.current)
    }

    override fun onInit(code: Int) {
        if (code == TextToSpeech.SUCCESS) tts.language = Locale.US
    }

    private fun startSpeech() {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            pendingVoiceStart = true
            AnaStateBus.setState(AssistantState.PERMISSION_REQUIRED, "Grant microphone permission to speak.")
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), micRequest)
            return
        }

        AnaStateBus.setState(AssistantState.LISTENING, "Listening…")
        if (SpeechRecognizer.isRecognitionAvailable(this)) {
            startInlineSpeechRecognizer()
        } else {
            startLegacySpeechIntent()
        }
    }

    private fun pauseBgMic(pause: Boolean) {
        if (!(prefs.heyAnaEnabled || prefs.doubleClapEnabled)) return
        try {
            startService(Intent(this, AnaForegroundService::class.java).apply {
                action = if (pause) AnaForegroundService.ACTION_PAUSE_MIC else AnaForegroundService.ACTION_RESUME_MIC
            })
        } catch (_: Exception) {
        }
    }

    private fun startInlineSpeechRecognizer() {
        pauseBgMic(true)
        try {
            speechRecognizer?.destroy()
            val sr = SpeechRecognizer.createSpeechRecognizer(this)
            speechRecognizer = sr
            sr.setRecognitionListener(object : RecognitionListener {
                override fun onReadyForSpeech(params: Bundle?) {
                    pushWebJson(JSONObject().apply {
                        put("state", "ACTIVE")
                        put("dialogue", "Listening...")
                        put("subtext", "Speak your command clearly")
                        put("clearAction", true)
                    })
                }
                override fun onBeginningOfSpeech() {}
                override fun onRmsChanged(rmsdB: Float) {
                    val norm = ((rmsdB + 2f) / 12f).coerceIn(0f, 1f)
                    if (uiReady) webView.evaluateJavascript("window.onMicLevel && window.onMicLevel($norm)", null)
                }
                override fun onBufferReceived(buffer: ByteArray?) {}
                override fun onEndOfSpeech() {
                    AnaStateBus.setState(AssistantState.PROCESSING, "Processing…")
                }
                override fun onError(error: Int) {
                    pauseBgMic(false)
                    if (uiReady) webView.evaluateJavascript("window.onMicLevel && window.onMicLevel(0)", null)
                    AnaStateBus.setState(AssistantState.IDLE, "Say it again.")
                }
                override fun onResults(results: Bundle?) {
                    pauseBgMic(false)
                    if (uiReady) webView.evaluateJavascript("window.onMicLevel && window.onMicLevel(0)", null)
                    val matches = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                    if (!matches.isNullOrEmpty()) {
                        routeBestCandidate(matches)
                    } else {
                        AnaStateBus.setState(AssistantState.IDLE, "Say it again.")
                    }
                }
                override fun onPartialResults(partialResults: Bundle?) {
                    val partial = partialResults?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()
                    if (!partial.isNullOrBlank()) {
                        pushWebJson(JSONObject().apply {
                            put("state", "ACTIVE")
                            put("dialogue", partial)
                            put("subtext", "Listening...")
                        })
                    }
                }
                override fun onEvent(eventType: Int, params: Bundle?) {}
            })
            val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                putExtra(RecognizerIntent.EXTRA_LANGUAGE, Locale.getDefault())
                putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
                putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 5)
                putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, 1500L)
                putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_POSSIBLY_COMPLETE_SILENCE_LENGTH_MILLIS, 1200L)
            }
            sr.startListening(intent)
        } catch (_: Exception) {
            startLegacySpeechIntent()
        }
    }

    @Suppress("DEPRECATION")
    private fun startLegacySpeechIntent() {
        try {
            val i = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                putExtra(RecognizerIntent.EXTRA_LANGUAGE, Locale.getDefault())
                putExtra(RecognizerIntent.EXTRA_PROMPT, "Speak to Hey")
            }
            startActivityForResult(i, speechRequest)
        } catch (_: Exception) {
            AnaStateBus.setState(AssistantState.ERROR, "Speech recognizer unavailable. Type your command below.")
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        val granted = grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
        when (requestCode) {
            micRequest -> {
                if (granted) {
                    if (pendingVoiceStart) {
                        pendingVoiceStart = false
                        startSpeech()
                    }
                    if (pendingServiceSync) {
                        pendingServiceSync = false
                        ensurePermissionsAndSyncService()
                    }
                } else {
                    pendingVoiceStart = false
                    pendingServiceSync = false
                    prefs.heyAnaEnabled = false
                    prefs.doubleClapEnabled = false
                    AnaStateBus.setState(
                        AssistantState.PERMISSION_REQUIRED,
                        "Microphone denied. You can type commands or grant permission in App Settings."
                    )
                }
            }
            notifRequest -> {
                pendingServiceSync = false
                AnaForegroundService.syncService(this)
            }
        }
    }

    @Deprecated("Legacy activity result API for broad Android compatibility")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == speechRequest) {
            val words = data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)
            if (resultCode == RESULT_OK && !words.isNullOrEmpty()) {
                route(words[0])
            } else {
                AnaStateBus.setState(AssistantState.IDLE, "I couldn't recognize that. Please type.")
            }
        }
    }

    private fun speak(message: String) {
        AnaStateBus.setState(AssistantState.SPEAKING, message)
        if (ttsEnabled && ::tts.isInitialized) {
            tts.speak(message, TextToSpeech.QUEUE_FLUSH, null, "hey_response")
        }
    }

    private fun routeBestCandidate(candidates: List<String>) {
        // Recognition hypotheses are alternatives for one utterance. Executing each candidate
        // can repeat side effects before a later hypothesis is selected.
        route(candidates.first())
    }

    private fun route(raw: String) {
        AnaStateBus.update {
            it.copy(
                state = AssistantState.PROCESSING,
                statusMessage = "Processing…",
                lastTranscript = raw
            )
        }
        pushWebJson(JSONObject().apply {
            put("state", "EXECUTING")
            put("dialogue", "\"$raw\"")
            put("subtext", "Processing command...")
            put("actionText", "SYS.EXEC // $raw")
            put("actionDone", false)
        })

        val lower = raw.trim().lowercase(Locale.getDefault())
        if (prefs.lanSyncEnabled && (lower.startsWith("dictate on pc ") || lower.startsWith("type on pc "))) {
            val pcText = raw.trim().replaceFirst(Regex("^(?:dictate|type)\\s+on\\s+pc\\s+", RegexOption.IGNORE_CASE), "")
            LanSyncBridge.sendDictationToPeer(prefs.lanPeerHost, prefs.lanPeerPort, prefs.lanPairingToken, pcText) { ok, reply ->
                runOnUiThread {
                    pushWebJson(JSONObject().apply {
                        put("state", if (ok) "EXECUTING" else "REJECTED")
                        put("dialogue", reply)
                        put("actionText", "DICTATE // $reply")
                        put("actionDone", true)
                    })
                    speak(reply)
                }
            }
            return
        }
        if (prefs.lanSyncEnabled && (lower.startsWith("on pc ") || lower.startsWith("pc "))) {
            val pcCmd = raw.trim().replaceFirst(Regex("^(?:on\\s+)?pc\\s+", RegexOption.IGNORE_CASE), "")
            LanSyncBridge.sendCommandToPeer(prefs.lanPeerHost, prefs.lanPeerPort, prefs.lanPairingToken, pcCmd) { ok, reply ->
                runOnUiThread {
                    pushWebJson(JSONObject().apply {
                        put("state", if (ok) "EXECUTING" else "REJECTED")
                        put("dialogue", reply)
                        put("actionText", "DONE // $reply")
                        put("actionDone", true)
                    })
                    speak(reply)
                }
            }
            return
        }

        val outcome = router.execute(raw)
        handleOutcome(raw, outcome)
    }

    private fun handleOutcome(raw: String, outcome: CommandOutcome) {
        if (outcome.requiresBiometric && outcome.pendingSensitiveAction != null) {
            authenticateSensitiveAction(outcome.pendingSensitiveAction)
            return
        }
        if (outcome.quitSelf) {
            stopListeningImmediately()
            finishAndRemoveTask()
            return
        }
        if (outcome.hideUi) {
            prefs.floatingOrbEnabled = false
            AnaForegroundService.syncService(this)
            moveTaskToBack(true)
        }
        pushWebJson(JSONObject().apply {
            put("state", if (outcome.recognized) "EXECUTING" else "ACTIVE")
            put("dialogue", outcome.reply)
            put("subtext", if (outcome.recognized) "Completed" else "Say it again")
            put("actionText", if (outcome.recognized) "DONE // ${outcome.reply}" else "")
            put("actionDone", true)
        })
        speak(outcome.reply)
    }

    private fun authenticateSensitiveAction(action: () -> String) {
        val bm = BiometricManager.from(this)
        val allowed = BiometricManager.Authenticators.BIOMETRIC_WEAK or
            BiometricManager.Authenticators.DEVICE_CREDENTIAL
        if (bm.canAuthenticate(allowed) != BiometricManager.BIOMETRIC_SUCCESS) {
            speak(action())
            return
        }
        val prompt = BiometricPrompt(
            this,
            ContextCompat.getMainExecutor(this),
            object : BiometricPrompt.AuthenticationCallback() {
                override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                    speak(action())
                }
                override fun onAuthenticationError(errorCode: Int, errString: CharSequence) {
                    AnaStateBus.setState(AssistantState.ERROR, "Authentication cancelled.")
                }
            }
        )
        val info = BiometricPrompt.PromptInfo.Builder()
            .setTitle("Hey Security Check")
            .setSubtitle("Verify your identity to continue")
            .setAllowedAuthenticators(allowed)
            .build()
        prompt.authenticate(info)
    }

    override fun onSnapshotChanged(snapshot: AnaUiSnapshot) {
        runOnUiThread { pushSnapshotToWeb(snapshot) }
    }

    private fun pushSnapshotToWeb(snapshot: AnaUiSnapshot) {
        if (uiReady && snapshot.micLevel > 0f) {
            webView.evaluateJavascript("window.onMicLevel && window.onMicLevel(${snapshot.micLevel})", null)
        }
        val webState = when (snapshot.state) {
            AssistantState.IDLE, AssistantState.DISABLED -> "SLEEPING"
            AssistantState.WAKE_DETECTED -> "CUE_DETECTED"
            AssistantState.LISTENING -> "ACTIVE"
            AssistantState.PROCESSING, AssistantState.SPEAKING -> "EXECUTING"
            AssistantState.PERMISSION_REQUIRED -> "VERIFYING"
            AssistantState.ERROR -> "REJECTED"
        }
        pushWebJson(JSONObject().apply {
            put("state", webState)
            put("badgeText", snapshot.state.name.replace('_', ' '))
            put("dialogue", snapshot.statusMessage)
            if (snapshot.lastTranscript.isNotBlank()) {
                put("subtext", "Heard: ${snapshot.lastTranscript}")
            }
            put("heyWake", prefs.heyAnaEnabled)
            put("doubleClap", prefs.doubleClapEnabled)
            put("orbShowing", prefs.floatingOrbEnabled && Settings.canDrawOverlays(this@MainActivity))
        })
    }

    private fun pushWebJson(obj: JSONObject) {
        if (!uiReady) return
        webView.evaluateJavascript("window.onNativeState && window.onNativeState(${obj})", null)
    }

    override fun onDestroy() {
        AnaStateBus.removeListener(this)
        try { speechRecognizer?.destroy() } catch (_: Exception) {}
        if (::tts.isInitialized) {
            tts.stop()
            tts.shutdown()
        }
        super.onDestroy()
    }

    companion object {
        const val EXTRA_START_VOICE = "extra_start_voice"
        const val EXTRA_PENDING_COMMAND = "extra_pending_command"
    }
}
