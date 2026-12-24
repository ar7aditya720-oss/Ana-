package com.ana.assistant

import android.content.Context
import org.json.JSONObject
import java.io.File
import kotlin.math.ln
import kotlin.math.sqrt

data class IntentPrediction(
    val intentId: String,
    val confidence: Double,
    val argument: String? = null,
    val fromAlias: Boolean = false
)

/**
 * Lightweight, 100% offline adaptive intent classifier and alias learner.
 * Combines O(1) learned alias lookup with char-trigram + word n-gram cosine
 * similarity and online prototype updates so Ana adapts to the user's phrasing.
 */
class AdaptiveIntentLearner(context: Context) {
    private val modelFile = File(context.applicationContext.filesDir, "intent_model.json")
    private val prototypes = mutableMapOf<String, MutableMap<String, Double>>()
    private val intentCounts = mutableMapOf<String, Int>()
    private val aliasMap = mutableMapOf<String, String>() // normalized phrase -> "intentId|arg"

    init {
        loadOrSeed()
    }

    @Synchronized
    private fun loadOrSeed() {
        if (modelFile.exists()) {
            try {
                val root = JSONObject(modelFile.readText())
                val protosObj = root.optJSONObject("prototypes")
                if (protosObj != null) {
                    val keys = protosObj.keys()
                    while (keys.hasNext()) {
                        val intent = keys.next()
                        val vecObj = protosObj.getJSONObject(intent)
                        val vec = mutableMapOf<String, Double>()
                        val fKeys = vecObj.keys()
                        while (fKeys.hasNext()) {
                            val feat = fKeys.next()
                            vec[feat] = vecObj.getDouble(feat)
                        }
                        prototypes[intent] = vec
                    }
                }
                val countsObj = root.optJSONObject("counts")
                if (countsObj != null) {
                    val keys = countsObj.keys()
                    while (keys.hasNext()) {
                        val intent = keys.next()
                        intentCounts[intent] = countsObj.getInt(intent)
                    }
                }
                val aliasesObj = root.optJSONObject("aliases")
                if (aliasesObj != null) {
                    val keys = aliasesObj.keys()
                    while (keys.hasNext()) {
                        val phrase = keys.next()
                        aliasMap[phrase] = aliasesObj.getString(phrase)
                    }
                }
                if (prototypes.isNotEmpty()) return
            } catch (_: Exception) {
                prototypes.clear()
                intentCounts.clear()
                aliasMap.clear()
            }
        }
        seedDefaults()
        save()
    }

    private fun seedDefaults() {
        val seeds = mapOf(
            "greeting" to listOf("hello", "hi", "hey", "good morning", "good evening", "hello ana"),
            "time" to listOf("what time is it", "tell me the time", "current time", "time now"),
            "date" to listOf("what is today date", "whats todays date", "today date", "what day is it"),
            "battery" to listOf("battery status", "show battery status", "battery percentage", "how much battery"),
            "flashlight_on" to listOf("turn on flashlight", "flashlight on", "torch on", "turn on torch"),
            "flashlight_off" to listOf("turn off flashlight", "flashlight off", "torch off", "turn off torch"),
            "open_youtube" to listOf("open youtube", "launch youtube", "start youtube"),
            "open_google" to listOf("open google", "launch google"),
            "open_chrome" to listOf("open chrome", "open browser", "launch chrome"),
            "open_whatsapp" to listOf("open whatsapp", "launch whatsapp", "start whatsapp"),
            "open_email" to listOf("open email", "open mail", "open gmail", "check my email"),
            "open_settings" to listOf("open settings", "open phone settings", "device settings"),
            "open_wifi" to listOf("open wifi settings", "wifi settings", "wi-fi settings"),
            "open_bluetooth" to listOf("open bluetooth settings", "bluetooth settings"),
            "open_camera" to listOf("open camera", "launch camera", "take a photo"),
            "open_notes" to listOf("open notes", "my notes", "launch notes"),
            "create_reminder" to listOf("create a reminder", "set a reminder", "remind me", "set alarm"),
            "media_play_pause" to listOf("play media", "pause media", "play pause", "resume music", "pause music"),
            "media_next" to listOf("next song", "next track", "skip track"),
            "media_prev" to listOf("previous song", "previous track", "go back track"),
            "volume_up" to listOf("volume up", "increase volume", "turn up volume", "louder"),
            "volume_down" to listOf("volume down", "decrease volume", "turn down volume", "quieter"),
            "volume_mute" to listOf("mute volume", "mute media", "silence volume"),
            "hide_ana" to listOf("hide ana", "close ana", "close it", "close", "dismiss", "hide overlay", "minimize ana")
        )
        for ((intent, phrases) in seeds) {
            intentCounts[intent] = 1
            for (p in phrases) {
                updatePrototype(p, intent, weight = 1.0)
            }
        }
    }

    @Synchronized
    fun predict(rawText: String): IntentPrediction? {
        val norm = normalize(rawText)
        if (norm.isBlank()) return null

        // 1. O(1) exact/alias memory fast-path
        aliasMap[norm]?.let { packed ->
            val parts = packed.split("|", limit = 2)
            val id = parts[0]
            val arg = parts.getOrNull(1)?.takeIf { it.isNotBlank() }
            return IntentPrediction(id, 1.0, arg, fromAlias = true)
        }

        // 2. Score against learned prototypes using cosine similarity + mild log-frequency boost
        val queryVec = extractFeatures(norm)
        if (queryVec.isEmpty()) return null

        var bestIntent: String? = null
        var bestScore = 0.0
        for ((intent, proto) in prototypes) {
            val sim = cosine(queryVec, proto)
            val count = intentCounts[intent] ?: 1
            val freqBoost = 1.0 + 0.04 * ln(1.0 + count.toDouble())
            val score = (sim * freqBoost).coerceAtMost(1.0)
            if (score > bestScore) {
                bestScore = score
                bestIntent = intent
            }
        }

        return if (bestIntent != null && bestScore >= 0.42) {
            IntentPrediction(bestIntent, bestScore)
        } else {
            null
        }
    }

    @Synchronized
    fun learn(rawText: String, intentId: String, argument: String? = null, saveAlias: Boolean = false) {
        val norm = normalize(rawText)
        if (norm.isBlank()) return
        val count = (intentCounts[intentId] ?: 0) + 1
        intentCounts[intentId] = count
        updatePrototype(norm, intentId, weight = 0.35)
        if (saveAlias) {
            val packed = if (argument.isNullOrBlank()) intentId else "$intentId|$argument"
            aliasMap[norm] = packed
        }
        save()
    }

    @Synchronized
    fun learnedCommandCount(): Int = intentCounts.values.sum()

    @Synchronized
    fun resetLearnedData() {
        prototypes.clear()
        intentCounts.clear()
        aliasMap.clear()
        seedDefaults()
        save()
    }

    private fun updatePrototype(normalized: String, intentId: String, weight: Double) {
        val vec = extractFeatures(normalized)
        if (vec.isEmpty()) return
        val proto = prototypes.getOrPut(intentId) { mutableMapOf() }
        for ((k, v) in vec) {
            proto[k] = (proto[k] ?: 0.0) + v * weight
        }
        normalizeVector(proto)
    }

    private fun extractFeatures(norm: String): Map<String, Double> {
        val feats = mutableMapOf<String, Double>()
        val tokens = norm.split(" ").filter { it.isNotBlank() }
        for (t in tokens) {
            feats["w:$t"] = (feats["w:$t"] ?: 0.0) + 1.4
            val padded = "^$t$"
            for (i in 0..padded.length - 3) {
                val tri = padded.substring(i, i + 3)
                feats["c:$tri"] = (feats["c:$tri"] ?: 0.0) + 0.7
            }
        }
        for (i in 0 until tokens.size - 1) {
            val bi = "${tokens[i]}_${tokens[i + 1]}"
            feats["b:$bi"] = (feats["b:$bi"] ?: 0.0) + 1.8
        }
        normalizeVector(feats)
        return feats
    }

    private fun normalizeVector(vec: MutableMap<String, Double>) {
        var sumSq = 0.0
        for (v in vec.values) sumSq += v * v
        if (sumSq <= 1e-12) return
        val inv = 1.0 / sqrt(sumSq)
        for (k in vec.keys.toList()) {
            vec[k] = vec[k]!! * inv
        }
    }

    private fun cosine(a: Map<String, Double>, b: Map<String, Double>): Double {
        if (a.isEmpty() || b.isEmpty()) return 0.0
        val (small, large) = if (a.size <= b.size) a to b else b to a
        var dot = 0.0
        for ((k, v) in small) {
            val bv = large[k] ?: continue
            dot += v * bv
        }
        return dot
    }

    private fun save() {
        try {
            val root = JSONObject()
            val protosObj = JSONObject()
            for ((intent, vec) in prototypes) {
                val vecObj = JSONObject()
                for ((k, v) in vec) vecObj.put(k, v)
                protosObj.put(intent, vecObj)
            }
            val countsObj = JSONObject()
            for ((k, v) in intentCounts) countsObj.put(k, v)
            val aliasesObj = JSONObject()
            for ((k, v) in aliasMap) aliasesObj.put(k, v)
            root.put("prototypes", protosObj)
            root.put("counts", countsObj)
            root.put("aliases", aliasesObj)
            modelFile.writeText(root.toString())
        } catch (_: Exception) {
        }
    }

    companion object {
        fun normalize(text: String): String =
            text.lowercase()
                .replace("whats app", "whatsapp")
                .replace("what's up", "whatsapp")
                .replace("what app", "whatsapp")
                .replace("you tube", "youtube")
                .replace("u tube", "youtube")
                .replace("open tube", "open youtube")
                .replace("g mail", "gmail")
                .replace("e mail", "email")
                .replace("kholo", "open")
                .replace("chalu karo", "open")
                .replace("band karo", "close")
                .replace(Regex("[^a-z0-9\\s]"), " ")
                .replace(Regex("\\s+"), " ")
                .trim()
    }
}
