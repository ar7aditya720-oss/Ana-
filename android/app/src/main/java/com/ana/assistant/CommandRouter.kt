package com.ana.assistant

import android.content.Context
import android.content.Intent
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.media.AudioManager
import android.net.Uri
import android.os.BatteryManager
import android.os.SystemClock
import android.provider.AlarmClock
import android.provider.CalendarContract
import android.provider.Settings
import android.view.KeyEvent
import java.net.URLEncoder
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.random.Random

data class CommandOutcome(
    val reply: String,
    val recognized: Boolean = true,
    val intentId: String = "unknown",
    val hideUi: Boolean = false,
    val quitSelf: Boolean = false,
    val requiresBiometric: Boolean = false,
    val pendingSensitiveAction: (() -> String)? = null
)

/**
 * Allow-listed, offline-capable local command engine for Android.
 * Integrates AdaptiveIntentLearner so Ana gets faster and learns user phrasing over time,
 * plus InstalledAppResolver for dynamic launching of any installed app.
 */
class CommandRouter(
    private val context: Context,
    val learner: AdaptiveIntentLearner,
    private val appResolver: InstalledAppResolver,
    private val voiceProfileManager: VoiceProfileManager,
    private val prefs: AnaPreferences
) {
    private var torchOn = false
    private var lastOpenedApp: String = ""

    private fun pick(vararg options: String): String =
        options[Random.nextInt(options.size)]

    fun execute(rawInput: String, skipVoiceGate: Boolean = false): CommandOutcome {
        val trimmed = rawInput.trim()
        if (trimmed.isBlank()) {
            return CommandOutcome("Please say or type a command.", recognized = false)
        }

        // Strip leading wake phrase if user spoke "Hey Ana, open YouTube" in one breath
        val stripped = stripWakePrefix(trimmed)
        val norm = AdaptiveIntentLearner.normalize(stripped)
        if (norm.isBlank()) {
            return CommandOutcome("Yes, I'm listening.", recognized = true, intentId = "greeting")
        }

        // 0. Sensitive action check (always protected by BiometricPrompt / Device Credentials)
        if ("delete voice" in norm || "clear voice" in norm || "reset voice profile" in norm) {
            if (!skipVoiceGate) {
                return CommandOutcome(
                    reply = "Device authentication is required to delete your voice profile.",
                    recognized = true,
                    intentId = "delete_voice_profile",
                    requiresBiometric = true,
                    pendingSensitiveAction = {
                        voiceProfileManager.clearProfile()
                        prefs.voiceVerificationEnabled = false
                        "Your enrolled voice profile has been deleted."
                    }
                )
            }
        }

        // 0b. Bare "open" / "open hey" / "open yourself" -> opens the full Hey app window
        if (norm in listOf("open", "open hey", "open yourself", "open hey app", "show hey")) {
            startSafeActivity(Intent(context, MainActivity::class.java).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            })
            return CommandOutcome("Opening Hey.", true, "open_self", hideUi = true)
        }

        // 0c. Explicit "close <app>" -> prevent ML learner from matching "open <app>"
        if (norm.startsWith("close ") && norm !in listOf("close yourself", "close hey", "close ana", "close overlay")) {
            val homeIntent = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME)
            val ok = startSafeActivity(homeIntent)
            return CommandOutcome(if (ok) "Closed to home screen." else "Could not minimize app.", ok, "close_current_app", hideUi = true)
        }

        // 1. Parameterized search intents (Brave search, context-aware bare search, YouTube search, Google search)
        extractBraveSearchQuery(stripped)?.let { query ->
            val url = "https://search.brave.com/search?q=" + encode(query)
            openUrl(url)
            lastOpenedApp = "brave"
            learner.learn(norm, "search_brave")
            return CommandOutcome("Searching Brave for $query.", true, "search_brave")
        }

        val bareSearch = Regex("^(?:search|find|look up|lookup)\\s+(?:for\\s+|about\\s+)?(.+)$", RegexOption.IGNORE_CASE).find(stripped)
        if (bareSearch != null &&
            !Regex("^(?:search|find)\\s+(?:on\\s+|in\\s+)?(?:youtube|yt|google|brave|bro)\\b", RegexOption.IGNORE_CASE).containsMatchIn(stripped)
        ) {
            val qVal = bareSearch.groupValues[1].trim()
            if (qVal.isNotBlank()) {
                if (lastOpenedApp == "youtube") {
                    openUrl("https://www.youtube.com/results?search_query=" + encode(qVal))
                    return CommandOutcome("Searching YouTube for $qVal.", true, "search_youtube")
                }
                if (lastOpenedApp == "brave") {
                    openUrl("https://search.brave.com/search?q=" + encode(qVal))
                    return CommandOutcome("Searching Brave for $qVal.", true, "search_brave")
                }
            }
        }

        extractYouTubeSearchQuery(stripped)?.let { query ->
            val url = "https://www.youtube.com/results?search_query=" + encode(query)
            openUrl(url)
            lastOpenedApp = "youtube"
            learner.learn(norm, "search_youtube")
            return CommandOutcome(pick("Looking up $query on YouTube.", "Searching YouTube for $query."), true, "search_youtube")
        }

        extractGoogleSearchQuery(stripped)?.let { query ->
            val url = "https://www.google.com/search?q=" + encode(query)
            openUrl(url)
            learner.learn(norm, "search_google")
            return CommandOutcome(pick("Checking Google for $query.", "Searching Google for $query."), true, "search_google")
        }

        // 2. Parameterized reminder creation
        extractReminderText(stripped)?.let { reminderTitle ->
            val ok = openReminderCreator(reminderTitle)
            learner.learn(norm, "create_reminder")
            return CommandOutcome(
                if (ok) "Got it, setting a reminder for $reminderTitle." else "Couldn't open a reminder app on this device.",
                ok,
                "create_reminder"
            )
        }

        // 3. Direct built-in intent matching (fast, deterministic)
        val directIntent = matchDirectIntent(norm)
        if (directIntent != null) {
            val outcome = runIntent(directIntent, norm)
            if (outcome.recognized) learner.learn(norm, directIntent)
            return outcome
        }

        // 4. Direct "open / launch / start <app>" OR bare app name ("whatsapp", "youtube", "instagram")
        val openTarget = extractOpenTarget(norm) ?: norm.takeIf { it.split(" ").size <= 3 }
        if (openTarget != null) {
            val app = appResolver.findBestMatch(openTarget)
            if (app != null && appResolver.launch(app)) {
                learner.learn(norm, "open_app", app.packageName, saveAlias = true)
                return CommandOutcome(pick("On it, opening ${app.label}.", "Got it, launching ${app.label}.", "Opening ${app.label} for you."), true, "open_app")
            }
        }

        // 5. Adaptive ML Intent Learner fallback (learned aliases + char/word n-gram cosine similarity)
        val prediction = learner.predict(norm)
        if (prediction != null) {
            if (prediction.intentId == "open_app" && !prediction.argument.isNullOrBlank()) {
                val app = appResolver.findBestMatch(prediction.argument)
                if (app != null && appResolver.launch(app)) {
                    learner.learn(norm, "open_app", app.packageName)
                    return CommandOutcome("Opening ${app.label}.", true, "open_app")
                }
            } else {
                val outcome = runIntent(prediction.intentId, norm)
                if (outcome.recognized) {
                    learner.learn(norm, prediction.intentId)
                    return outcome
                }
            }
        }

        return CommandOutcome(
            "Say it again.",
            recognized = false
        )
    }

    private fun stripWakePrefix(input: String): String {
        return input.replace(Regex("^(hey|hi|ok|okay)\\s+(ana|anna|hana|hannah)[,\\s]*", RegexOption.IGNORE_CASE), "")
            .trim()
    }

    private fun extractBraveSearchQuery(raw: String): String? {
        val lower = raw.lowercase(Locale.getDefault()).trim()
        val patterns = listOf(
            Regex("^(?:open\\s+)?(?:brave|bro)\\s+and\\s+search\\s+(?:for\\s+)?(.+)$"),
            Regex("^(?:in|on)\\s+(?:brave|bro)\\s+search\\s+(?:for\\s+)?(.+)$"),
            Regex("^(?:brave|bro)\\s+search\\s+(?:for\\s+)?(.+)$")
        )
        for (p in patterns) {
            val m = p.find(lower)
            if (m != null) {
                val q = m.groupValues[1].trim()
                if (q.isNotBlank()) return q
            }
        }
        return null
    }

    private fun extractYouTubeSearchQuery(raw: String): String? {
        val lower = raw.lowercase(Locale.getDefault()).trim()
        if (lower in listOf("play a song", "play song", "play some music", "play music")) {
            return "trending songs"
        }
        val patterns = listOf(
            Regex("^(?:open\\s+)?(?:youtube|yt)\\s+and\\s+(?:search|find|play)\\s+(?:for\\s+)?(.+)$"),
            Regex("^(?:in|on)\\s+(?:youtube|yt)\\s+(?:search|find|play)\\s+(?:for\\s+)?(.+)$"),
            Regex("^search\\s+(?:on\\s+|in\\s+)?(?:youtube|yt)\\s+(?:for\\s+)?(.+)$"),
            Regex("^(?:youtube|yt)\\s+search\\s+(?:for\\s+)?(.+)$"),
            Regex("^play\\s+(.+?)\\s+on\\s+(?:youtube|yt)$"),
            Regex("^play\\s+(?:song\\s+)?(.+)$"),
            Regex("^(?:youtube|yt)\\s+(.+)$")
        )
        for (p in patterns) {
            val m = p.find(lower)
            if (m != null) {
                val q = m.groupValues[1].trim()
                if (q.isNotBlank() && q !in listOf("open", "media", "pause", "or pause")) return q
            }
        }
        return null
    }

    private fun extractGoogleSearchQuery(raw: String): String? {
        val lower = raw.lowercase(Locale.getDefault()).trim()
        val patterns = listOf(
            Regex("^(?:open\\s+)?(?:google|chrome)\\s+and\\s+search\\s+(?:for\\s+)?(.+)$"),
            Regex("^search\\s+(?:on\\s+)?google\\s+(?:for\\s+)?(.+)$"),
            Regex("^google\\s+search\\s+(?:for\\s+)?(.+)$"),
            Regex("^google\\s+(.+)$"),
            Regex("^search\\s+(?:for\\s+)?(.+)$")
        )
        for (p in patterns) {
            val m = p.find(lower)
            if (m != null) {
                val q = m.groupValues[1].trim()
                if (q.isNotBlank() && q != "open" && !q.startsWith("youtube")) return q
            }
        }
        return null
    }

    private fun extractReminderText(raw: String): String? {
        val lower = raw.lowercase(Locale.getDefault()).trim()
        val m = Regex("^(?:create|set|add)\\s+(?:a\\s+)?reminder\\s+(?:to\\s+|for\\s+)?(.+)$").find(lower)
            ?: Regex("^remind\\s+me\\s+(?:to\\s+)?(.+)$").find(lower)
        return m?.groupValues?.getOrNull(1)?.trim()?.takeIf { it.isNotBlank() }
    }

    private fun extractOpenTarget(norm: String): String? {
        val m = Regex("^(?:open|launch|start)\\s+(.+)$").find(norm) ?: return null
        return m.groupValues[1].trim().takeIf { it.isNotBlank() }
    }

    private fun matchDirectIntent(q: String): String? = when {
        "watch something" in q || "youtube open" in q -> "open_youtube"
        "kya time" in q || "time kya" in q -> "time"
        q in listOf("hello", "hi", "hey", "hello ana", "hi ana", "hey boss") -> "greeting"
        "how are you" in q || "how r u" in q -> "how_are_you"
        "who are you" in q || "what is your name" in q || "whats your name" in q -> "who_are_you"
        q in listOf("thanks", "thank you", "thank u") -> "thanks"
        "time" in q && ("what" in q || "current" in q || q == "time") -> "time"
        "date" in q || "what day is it" in q -> "date"
        "battery" in q -> "battery"
        "turn on flashlight" in q || "flashlight on" in q || "torch on" in q -> "flashlight_on"
        "turn off flashlight" in q || "flashlight off" in q || "torch off" in q -> "flashlight_off"
        q in listOf("open youtube", "launch youtube", "youtube", "open yt", "yt") -> "open_youtube"
        q in listOf("open brave", "launch brave", "brave", "open bro", "bro") -> "open_brave"
        q in listOf("open chatgpt", "launch chatgpt", "chatgpt", "open gpt", "gpt") -> "open_chatgpt"
        q in listOf("open antigravity", "launch antigravity", "antigravity", "open gravity", "gravity") -> "open_antigravity"
        q in listOf("open gemini", "launch gemini", "gemini", "open gem", "gem") -> "open_gemini"
        q in listOf("open codex", "launch codex", "codex", "open code", "code") -> "open_codex"
        q in listOf("open vs code", "open visual studio code", "vs code", "vscode", "vs", "open vs") -> "open_vscode"
        q in listOf("open google", "launch google", "google") -> "open_google"
        q in listOf("open chrome", "launch chrome", "chrome") -> "open_chrome"
        "open whatsapp" in q || "launch whatsapp" in q || q == "whatsapp" -> "open_whatsapp"
        "open email" in q || "open mail" in q || "open gmail" in q || q in listOf("email", "mail", "gmail") -> "open_email"
        "wifi settings" in q || "wi fi settings" in q || "open wifi" in q || q in listOf("wifi", "wi fi") -> "open_wifi"
        "bluetooth settings" in q || "open bluetooth" in q || q == "bluetooth" -> "open_bluetooth"
        "open settings" in q || "phone settings" in q || q == "settings" -> "open_settings"
        "open camera" in q || "launch camera" in q || q == "camera" -> "open_camera"
        "open notes" in q || "open notepad" in q || "open note" in q || "my notes" in q || q in listOf("notes", "note", "notepad") -> "open_notes"
        "create a reminder" in q || "set a reminder" in q || q == "reminder" -> "create_reminder"
        "play media" in q || "pause media" in q || "play or pause" in q || "pause music" in q || "resume music" in q -> "media_play_pause"
        "next track" in q || "next song" in q -> "media_next"
        "previous track" in q || "previous song" in q -> "media_prev"
        "volume up" in q || "increase volume" in q -> "volume_up"
        "volume down" in q || "decrease volume" in q -> "volume_down"
        "mute volume" in q -> "volume_mute"
        q in listOf("exit hey completely", "shut down hey") -> "close_self"
        q in listOf("close yourself", "close hey", "exit hey", "quit hey", "quit", "exit", "turn off hey") -> "hide_ana"
        "minimize window" in q || "minimize it" in q || "minimize app" in q || q in listOf("minimize", "minimise", "minimise window", "minimise it") -> "minimize_current_app"
        "close app" in q || "close it" in q || q == "close" || "close window" in q || "go home" in q -> "close_current_app"
        "hide ana" in q || "hide hey" in q || "close ana" in q || "hide overlay" in q ||
            q in listOf("hide", "hide it", "hide yourself", "dismiss", "cancel", "never mind", "nevermind", "bye", "go away") -> "hide_ana"
        else -> null
    }

    private fun runIntent(intentId: String, norm: String): CommandOutcome {
        return when (intentId) {
            "greeting" -> CommandOutcome(pick("Hey boss! What's the work?", "I'm listening, boss. What's the plan?", "Ready when you are!"), true, intentId)
            "how_are_you" -> CommandOutcome(pick("Doing great and ready to help, boss!", "Running smooth! What's the work?"), true, intentId)
            "who_are_you" -> CommandOutcome("I'm Hey, your personal local assistant.", true, intentId)
            "thanks" -> CommandOutcome(pick("Anytime, boss!", "You got it!", "Happy to help!"), true, intentId)
            "time" -> {
                val t = SimpleDateFormat("h:mm a", Locale.getDefault()).format(Date())
                CommandOutcome(pick("It's $t.", "Right now it's $t."), true, intentId)
            }
            "date" -> {
                val d = SimpleDateFormat("EEEE, MMMM d", Locale.getDefault()).format(Date())
                CommandOutcome("Today is $d.", true, intentId)
            }
            "battery" -> {
                val bm = context.getSystemService(Context.BATTERY_SERVICE) as BatteryManager
                val pct = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
                val msg = if (pct in 1..20) "Heads up, battery is at $pct percent." else "You're at $pct percent battery."
                CommandOutcome(msg, true, intentId)
            }
            "flashlight_on" -> setTorch(true, intentId)
            "flashlight_off" -> setTorch(false, intentId)
            "open_youtube" -> {
                lastOpenedApp = "youtube"
                val launched = launchPackageOrUrl("com.google.android.youtube", "https://youtube.com")
                CommandOutcome(if (launched) pick("On it, opening YouTube.", "Launching YouTube.") else "Could not open YouTube.", launched, intentId)
            }
            "open_brave" -> {
                lastOpenedApp = "brave"
                val launched = launchFirstAvailablePackage(listOf("com.brave.browser", "com.brave.browser_beta"))
                CommandOutcome(if (launched) pick("On it, opening Brave.", "Launching Brave browser.") else "Brave is not installed.", launched, intentId)
            }
            "open_chatgpt" -> {
                val launched = launchPackageOrUrl("com.openai.chatgpt", "https://chatgpt.com")
                CommandOutcome(if (launched) "On it, opening ChatGPT." else "Could not open ChatGPT.", launched, intentId)
            }
            "open_antigravity" -> {
                val app = appResolver.findBestMatch("antigravity")
                val launched = (app != null && appResolver.launch(app)) || openUrl("https://antigravity.google")
                CommandOutcome(if (launched) "Opening Antigravity." else "Antigravity is not installed.", launched, intentId)
            }
            "open_gemini" -> {
                val launched = launchPackageOrUrl("com.google.android.apps.bard", "https://gemini.google.com")
                CommandOutcome(if (launched) "Opening Gemini." else "Could not open Gemini.", launched, intentId)
            }
            "open_codex" -> {
                val launched = openUrl("https://chatgpt.com/codex")
                CommandOutcome(if (launched) "Opening Codex." else "Could not open Codex.", launched, intentId)
            }
            "open_vscode" -> {
                val app = appResolver.findBestMatch("code")
                val launched = (app != null && appResolver.launch(app)) || openUrl("https://vscode.dev")
                CommandOutcome(if (launched) "Opening VS Code." else "Could not open VS Code.", launched, intentId)
            }
            "open_google" -> {
                val launched = openUrl("https://www.google.com")
                CommandOutcome(if (launched) pick("Opening Google.", "Pulling up Google.") else "Could not open Google.", launched, intentId)
            }
            "open_chrome" -> {
                val launched = launchPackageOrUrl("com.android.chrome", "https://www.google.com")
                CommandOutcome(if (launched) pick("Opening Chrome.", "Launching Chrome.") else "Could not open Chrome.", launched, intentId)
            }
            "open_whatsapp" -> {
                val launched = launchFirstAvailablePackage(listOf("com.whatsapp", "com.whatsapp.w4b"))
                    || openUrl("https://wa.me")
                CommandOutcome(if (launched) pick("Opening WhatsApp for you.", "On it, launching WhatsApp.") else "WhatsApp is not installed.", launched, intentId)
            }
            "open_email" -> {
                val launched = openEmailClient()
                CommandOutcome(if (launched) "Opening Email." else "No email app found.", launched, intentId)
            }
            "open_settings" -> {
                val ok = startSafeActivity(Intent(Settings.ACTION_SETTINGS))
                CommandOutcome(if (ok) "Opening phone settings." else "Could not open settings.", ok, intentId)
            }
            "open_wifi" -> {
                val ok = startSafeActivity(Intent(Settings.ACTION_WIFI_SETTINGS))
                CommandOutcome(if (ok) "Opening Wi-Fi settings." else "Could not open Wi-Fi settings.", ok, intentId)
            }
            "open_bluetooth" -> {
                val ok = startSafeActivity(Intent(Settings.ACTION_BLUETOOTH_SETTINGS))
                CommandOutcome(if (ok) "Opening Bluetooth settings." else "Could not open Bluetooth settings.", ok, intentId)
            }
            "open_camera" -> {
                val ok = startSafeActivity(Intent("android.media.action.IMAGE_CAPTURE"))
                CommandOutcome(if (ok) "Opening camera." else "Camera could not be opened.", ok, intentId)
            }
            "open_notes" -> {
                val ok = openNotesApp()
                CommandOutcome(if (ok) "Opening Notes." else "No notes app found on this device.", ok, intentId)
            }
            "create_reminder" -> {
                val ok = openReminderCreator("Reminder from Ana")
                CommandOutcome(if (ok) "Opening reminder setup." else "No reminder or calendar app found.", ok, intentId)
            }
            "media_play_pause" -> {
                dispatchMediaKey(KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE)
                CommandOutcome("Toggled media playback.", true, intentId)
            }
            "media_next" -> {
                dispatchMediaKey(KeyEvent.KEYCODE_MEDIA_NEXT)
                CommandOutcome("Skipped to next track.", true, intentId)
            }
            "media_prev" -> {
                dispatchMediaKey(KeyEvent.KEYCODE_MEDIA_PREVIOUS)
                CommandOutcome("Returned to previous track.", true, intentId)
            }
            "volume_up" -> {
                adjustVolume(AudioManager.ADJUST_RAISE)
                CommandOutcome("Volume increased.", true, intentId)
            }
            "volume_down" -> {
                adjustVolume(AudioManager.ADJUST_LOWER)
                CommandOutcome("Volume decreased.", true, intentId)
            }
            "volume_mute" -> {
                adjustVolume(AudioManager.ADJUST_MUTE)
                CommandOutcome("Media volume muted.", true, intentId)
            }
            "close_self" -> CommandOutcome("Goodbye.", true, intentId, hideUi = true, quitSelf = true)
            "minimize_current_app" -> {
                val homeIntent = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME)
                val ok = startSafeActivity(homeIntent)
                CommandOutcome(if (ok) "Minimized to recent apps." else "Could not minimize.", ok, intentId, hideUi = true)
            }
            "close_current_app" -> {
                val homeIntent = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME)
                val ok = startSafeActivity(homeIntent)
                CommandOutcome(if (ok) "Closed to home screen." else "Could not minimize app.", ok, intentId, hideUi = true)
            }
            "hide_ana" -> CommandOutcome("Closing.", true, intentId, hideUi = true)
            else -> CommandOutcome("Say it again.", false)
        }
    }

    private fun startSafeActivity(intent: Intent): Boolean {
        return try {
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            context.startActivity(intent)
            true
        } catch (_: Exception) {
            false
        }
    }

    private fun openUrl(url: String): Boolean =
        startSafeActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))

    private fun launchPackageOrUrl(pkg: String, fallbackUrl: String): Boolean {
        val launch = context.packageManager.getLaunchIntentForPackage(pkg)
        if (launch != null && startSafeActivity(launch)) return true
        return openUrl(fallbackUrl)
    }

    private fun launchFirstAvailablePackage(pkgs: List<String>): Boolean {
        for (pkg in pkgs) {
            val launch = context.packageManager.getLaunchIntentForPackage(pkg)
            if (launch != null && startSafeActivity(launch)) return true
        }
        return false
    }

    private fun openEmailClient(): Boolean {
        val selector = Intent.makeMainSelectorActivity(Intent.ACTION_MAIN, Intent.CATEGORY_APP_EMAIL)
        if (startSafeActivity(selector)) return true
        if (launchFirstAvailablePackage(listOf("com.google.android.gm", "com.microsoft.office.outlook"))) return true
        return startSafeActivity(Intent(Intent.ACTION_SENDTO, Uri.parse("mailto:")))
    }

    private fun openNotesApp(): Boolean {
        val app = appResolver.findBestMatch("notes")
            ?: appResolver.findBestMatch("keep")
            ?: appResolver.findBestMatch("samsung notes")
        if (app != null && appResolver.launch(app)) return true
        return startSafeActivity(Intent(Intent.ACTION_MAIN).addCategory("android.intent.category.APP_NOTES"))
    }

    private fun openReminderCreator(title: String): Boolean {
        val calIntent = Intent(Intent.ACTION_INSERT).apply {
            data = CalendarContract.Events.CONTENT_URI
            putExtra(CalendarContract.Events.TITLE, title)
        }
        if (startSafeActivity(calIntent)) return true
        val alarmIntent = Intent(AlarmClock.ACTION_SET_ALARM).apply {
            putExtra(AlarmClock.EXTRA_MESSAGE, title)
        }
        return startSafeActivity(alarmIntent)
    }

    private fun dispatchMediaKey(keyCode: Int) {
        val am = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        val eventTime = SystemClock.uptimeMillis()
        am.dispatchMediaKeyEvent(KeyEvent(eventTime, eventTime, KeyEvent.ACTION_DOWN, keyCode, 0))
        am.dispatchMediaKeyEvent(KeyEvent(eventTime, eventTime, KeyEvent.ACTION_UP, keyCode, 0))
    }

    private fun adjustVolume(direction: Int) {
        val am = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        am.adjustStreamVolume(AudioManager.STREAM_MUSIC, direction, AudioManager.FLAG_SHOW_UI)
    }

    private fun setTorch(on: Boolean, intentId: String): CommandOutcome {
        return try {
            val cm = context.getSystemService(Context.CAMERA_SERVICE) as CameraManager
            val flashId = cm.cameraIdList.firstOrNull { id ->
                cm.getCameraCharacteristics(id)
                    .get(CameraCharacteristics.FLASH_INFO_AVAILABLE) == true
            } ?: return CommandOutcome("No camera flash was found on this device.", false, intentId)
            cm.setTorchMode(flashId, on)
            torchOn = on
            CommandOutcome(if (on) "Flashlight on." else "Flashlight off.", true, intentId)
        } catch (_: Exception) {
            CommandOutcome("I couldn't control the flashlight on this device.", false, intentId)
        }
    }

    private fun encode(q: String): String = URLEncoder.encode(q, "UTF-8")
}
