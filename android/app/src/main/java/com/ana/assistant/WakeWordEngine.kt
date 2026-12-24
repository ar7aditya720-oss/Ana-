package com.ana.assistant

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import org.json.JSONObject
import org.vosk.Model
import org.vosk.Recognizer
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.sqrt

/**
 * Unified offline audio loop sharing a single 16 kHz AudioRecord stream across:
 *  1. DoubleClapDetector (DSP transient detection)
 *  2. Constrained-grammar Vosk wake-word detector ("hey" / "hey ana" / "ok hey")
 *  3. Full-vocabulary Vosk command recognizer with soft AGC gain boost + live RMS
 */
class WakeWordEngine(
    private val modelManager: VoskModelManager,
    private val prefs: AnaPreferences,
    private val onWakeDetected: () -> Unit,
    private val onDoubleClapDetected: () -> Unit,
    private val onOfflineCommandCaptured: (transcript: String, pcm: ShortArray) -> Unit,
    private val onEngineError: (String) -> Unit
) {
    private val running = AtomicBoolean(false)
    private val mutedForTts = AtomicBoolean(false)
    private val captureCommandMode = AtomicBoolean(false)
    private var muteUntilMs = 0L

    private var workerThread: Thread? = null
    private var voskModel: Model? = null
    private var wakeRecognizer: Recognizer? = null
    private var commandRecognizer: Recognizer? = null

    private val clapDetector = DoubleClapDetector(
        minIntervalMs = prefs.clapIntervalMinMs,
        maxIntervalMs = prefs.clapIntervalMaxMs,
        sensitivity = prefs.clapSensitivity,
        onDoubleClap = {
            if (!isMuted()) {
                onDoubleClapDetected()
            }
        }
    )

    @Volatile
    private var wakeEnabled = prefs.heyAnaEnabled

    @Volatile
    private var clapEnabled = prefs.doubleClapEnabled

    private var lastWakeAtMs = 0L
    private var lastMatchedPartial = ""

    fun refreshConfig() {
        wakeEnabled = prefs.heyAnaEnabled
        clapEnabled = prefs.doubleClapEnabled
        clapDetector.updateSettings(
            prefs.clapIntervalMinMs,
            prefs.clapIntervalMaxMs,
            prefs.clapSensitivity
        )
    }

    fun setMutedForSpeaking(muted: Boolean) {
        mutedForTts.set(muted)
        if (!muted) {
            muteUntilMs = System.currentTimeMillis() + 180L
        }
    }

    fun startCommandCaptureWindow() {
        captureCommandMode.set(true)
    }

    private fun isMuted(nowMs: Long = System.currentTimeMillis()): Boolean =
        mutedForTts.get() || nowMs < muteUntilMs

    fun isRunning(): Boolean = running.get()

    @SuppressLint("MissingPermission")
    fun start() {
        if (running.get()) return
        refreshConfig()
        if (!wakeEnabled && !clapEnabled) return

        running.set(true)
        workerThread = Thread({
            var recorder: AudioRecord? = null
            try {
                if (wakeEnabled && modelManager.isModelReady()) {
                    try {
                        val m = Model(modelManager.modelDir.absolutePath)
                        voskModel = m
                        wakeRecognizer = Recognizer(m, 16000.0f, WAKE_GRAMMAR_JSON)
                        commandRecognizer = Recognizer(m, 16000.0f)
                        AnaStateBus.update { it.copy(modelReady = true) }
                    } catch (e: Exception) {
                        onEngineError("Offline speech model failed to load: ${e.message}")
                    }
                }

                val minBuf = AudioRecord.getMinBufferSize(
                    16000,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT
                ).coerceAtLeast(3200)

                recorder = AudioRecord(
                    MediaRecorder.AudioSource.MIC,
                    16000,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    minBuf * 2
                )
                if (recorder.state != AudioRecord.STATE_INITIALIZED) {
                    onEngineError("Microphone AudioRecord initialization failed.")
                    running.set(false)
                    return@Thread
                }

                recorder.startRecording()
                val shortBuf = ShortArray(320) // 20 ms @ 16 kHz
                val boostedBuf = ShortArray(320)
                val byteBuf = ByteArray(640)
                val pcmCapture = ByteArrayOutputStream()
                var captureStartMs = 0L
                var lastPartialInCapture = ""
                var lastSpeechChangeMs = 0L
                var finalizedCaptureText = ""

                while (running.get()) {
                    val read = recorder.read(shortBuf, 0, shortBuf.size)
                    if (read <= 0) continue

                    val rms = computeRms(shortBuf, read)
                    val normLevel = (rms / 4500.0).toFloat().coerceIn(0f, 1f)
                    AnaStateBus.update { it.copy(micLevel = normLevel) }

                    val now = System.currentTimeMillis()
                    if (isMuted(now)) {
                        clapDetector.reset()
                        continue
                    }

                    if (clapEnabled && !captureCommandMode.get()) {
                        clapDetector.processFrame(shortBuf, read, now)
                    }

                    // Soft AGC boost for quiet phone microphones before Vosk decoding
                    applySoftAgc(shortBuf, boostedBuf, read, rms)
                    ByteBuffer.wrap(byteBuf).order(ByteOrder.LITTLE_ENDIAN)
                        .asShortBuffer().put(boostedBuf, 0, read)
                    val byteCount = read * 2

                    if (captureCommandMode.get()) {
                        val cmdRec = commandRecognizer ?: continue
                        if (captureStartMs == 0L) {
                            captureStartMs = now
                            lastSpeechChangeMs = now
                            lastPartialInCapture = ""
                            finalizedCaptureText = ""
                            pcmCapture.reset()
                            cmdRec.reset()
                        }
                        pcmCapture.write(byteBuf, 0, byteCount)

                        val isFinal = cmdRec.acceptWaveForm(byteBuf, byteCount)
                        if (isFinal) {
                            val segment = extractJsonField(cmdRec.result, "text")
                            if (segment.isNotBlank()) finalizedCaptureText = listOf(finalizedCaptureText, segment).filter { it.isNotBlank() }.joinToString(" ")
                            lastPartialInCapture = ""
                        } else {
                            val partial = extractJsonField(cmdRec.partialResult, "partial")
                            if (partial.isNotBlank() && partial != lastPartialInCapture) {
                                lastPartialInCapture = partial
                                lastSpeechChangeMs = now
                                AnaStateBus.update { it.copy(lastTranscript = partial) }
                            }
                        }

                        val elapsed = now - captureStartMs
                        if (rms >= 250.0) lastSpeechChangeMs = now
                        val silenceElapsed = now - lastSpeechChangeMs
                        if (elapsed > prefs.captureMaxDurationMs ||
                            ((lastPartialInCapture.isNotBlank() || finalizedCaptureText.isNotBlank()) && silenceElapsed >= prefs.captureSilenceMs)) {
                            val finalTail = extractJsonField(cmdRec.finalResult, "text").ifBlank { lastPartialInCapture }
                            val finalFallback = listOf(finalizedCaptureText, finalTail)
                                .filter { it.isNotBlank() }.joinToString(" ")
                            finishCapture(finalFallback, pcmCapture.toByteArray())
                            captureStartMs = 0L
                            finalizedCaptureText = ""
                        }
                    } else if (wakeEnabled) {
                        val wRec = wakeRecognizer ?: continue
                        val isFinal = wRec.acceptWaveForm(byteBuf, byteCount)
                        val candidate = if (isFinal) {
                            lastMatchedPartial = ""
                            extractJsonField(wRec.result, "text")
                        } else {
                            extractJsonField(wRec.partialResult, "partial")
                        }

                        // Accept on finalized match OR stabilized partial with real speech energy
                        val hasSpeechEnergy = rms >= 180.0
                        if (candidate.isNotBlank() && isWakePhrase(candidate) && (isFinal || hasSpeechEnergy)) {
                            val cooldownOk = (now - lastWakeAtMs) >= prefs.wakeCooldownMs
                            val notDuplicate = isFinal || candidate != lastMatchedPartial
                            if (cooldownOk && notDuplicate) {
                                lastWakeAtMs = now
                                lastMatchedPartial = candidate
                                wRec.reset()
                                onWakeDetected()
                            }
                        }
                    }
                }
            } catch (e: Exception) {
                onEngineError("Audio listener error: ${e.message}")
            } finally {
                AnaStateBus.update { it.copy(micLevel = 0f) }
                try { recorder?.stop() } catch (_: Exception) {}
                try { recorder?.release() } catch (_: Exception) {}
                try { wakeRecognizer?.close() } catch (_: Exception) {}
                try { commandRecognizer?.close() } catch (_: Exception) {}
                try { voskModel?.close() } catch (_: Exception) {}
                wakeRecognizer = null
                commandRecognizer = null
                voskModel = null
                running.set(false)
            }
        }, "HeyWakeAudioThread").apply {
            isDaemon = true
            start()
        }
    }

    private fun computeRms(buf: ShortArray, count: Int): Double {
        var sum = 0.0
        for (i in 0 until count) {
            val s = buf[i].toDouble()
            sum += s * s
        }
        return sqrt(sum / count)
    }

    private fun applySoftAgc(src: ShortArray, dst: ShortArray, count: Int, rms: Double) {
        val gain = if (rms in 120.0..1800.0) (2200.0 / rms).coerceAtMost(4.0) else 1.0
        if (gain <= 1.05) {
            System.arraycopy(src, 0, dst, 0, count)
            return
        }
        for (i in 0 until count) {
            val v = (src[i] * gain).toInt().coerceIn(-32767, 32767)
            dst[i] = v.toShort()
        }
    }

    private fun finishCapture(text: String, rawBytes: ByteArray) {
        captureCommandMode.set(false)
        val shortCount = rawBytes.size / 2
        val shorts = ShortArray(shortCount)
        ByteBuffer.wrap(rawBytes).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().get(shorts)
        onOfflineCommandCaptured(text.trim(), shorts)
    }

    fun stop() {
        running.set(false)
        captureCommandMode.set(false)
        workerThread?.interrupt()
        workerThread = null
    }

    private fun extractJsonField(jsonText: String, field: String): String {
        return try {
            JSONObject(jsonText).optString(field, "").trim()
        } catch (_: Exception) {
            ""
        }
    }

    companion object {
        // Include common filler/distractor words so "ok", "ah", "oh", "um" map to themselves instead of "hey"
        private const val WAKE_GRAMMAR_JSON =
            "[\"hey\", \"hey hey\", \"hey ana\", \"hey assistant\", \"ok\", \"okay\", \"oh\", \"ah\", \"uh\", \"um\", \"hi\", \"hello\", \"yes\", \"no\", \"yeah\", \"[unk]\"]"

        fun isWakePhrase(text: String): Boolean {
            val norm = AdaptiveIntentLearner.normalize(text)
            return norm == "hey ana" || norm == "hey assistant"
        }
    }
}
