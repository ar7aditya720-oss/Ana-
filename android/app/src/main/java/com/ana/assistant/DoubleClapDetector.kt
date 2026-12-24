package com.ana.assistant

import kotlin.math.abs
import kotlin.math.max
import kotlin.math.sqrt

/**
 * Local DSP double-clap detector for 16 kHz mono PCM frames.
 * Uses adaptive noise floor estimation, high-frequency transient energy ratio,
 * crest factor, and configurable dual-clap interval + anti-retrigger cooldown.
 */
class DoubleClapDetector(
    private var minIntervalMs: Long = 150L,
    private var maxIntervalMs: Long = 900L,
    private var sensitivity: Float = 0.55f,
    private val cooldownMs: Long = 2200L,
    private val onDoubleClap: () -> Unit
) {
    private var noiseFloorRms = 180.0
    private var lastClapTimeMs = 0L
    private var awaitingSecondClap = false
    private var firstClapTimeMs = 0L
    private var cooldownUntilMs = 0L
    private var activeClapFrames = 0
    private var inRefractoryUntilMs = 0L

    fun updateSettings(minMs: Long, maxMs: Long, sens: Float) {
        minIntervalMs = minMs.coerceIn(80L, 500L)
        maxIntervalMs = max(minIntervalMs + 150L, maxMs.coerceIn(300L, 1800L))
        sensitivity = sens.coerceIn(0.1f, 1.0f)
    }

    fun reset() {
        awaitingSecondClap = false
        activeClapFrames = 0
        lastClapTimeMs = 0L
    }

    /**
     * Feeds a 16 kHz mono PCM frame (recommended 160–320 samples / 10–20 ms).
     */
    fun processFrame(samples: ShortArray, count: Int = samples.size, nowMs: Long = System.currentTimeMillis()) {
        if (count < 64) return
        if (nowMs < cooldownUntilMs) {
            awaitingSecondClap = false
            return
        }

        var sumSq = 0.0
        var diffSumSq = 0.0
        var peak = 0
        var prev = samples[0].toInt()
        for (i in 0 until count) {
            val s = samples[i].toInt()
            val absS = abs(s)
            if (absS > peak) peak = absS
            sumSq += s.toDouble() * s.toDouble()
            if (i > 0) {
                val d = s - prev
                diffSumSq += d.toDouble() * d.toDouble()
                prev = s
            }
        }

        val rms = sqrt(sumSq / count)
        val highFreqRms = sqrt(diffSumSq / (count - 1))
        val highRatio = if (rms > 1e-6) highFreqRms / rms else 0.0
        val crestFactor = if (rms > 1e-6) peak / rms else 0.0

        // Sensitivity maps 0.1 (strict) .. 1.0 (sensitive)
        val minPeakThreshold = 2400.0 - (sensitivity * 1100.0)
        val peakSnrMultiplier = 5.6 - (sensitivity * 2.2)
        val requiredPeak = max(noiseFloorRms * peakSnrMultiplier, minPeakThreshold)

        val isSharpTransient =
            peak >= requiredPeak &&
            highRatio >= 0.32 &&
            crestFactor >= 1.70

        if (!isSharpTransient) {
            // Update noise floor slowly during quiet/ambient frames
            val alpha = if (rms < noiseFloorRms * 2.0) 0.04 else 0.005
            noiseFloorRms = (1.0 - alpha) * noiseFloorRms + alpha * max(rms, 60.0)
            activeClapFrames = 0

            // Expire waiting window if second clap never arrived
            if (awaitingSecondClap && (nowMs - firstClapTimeMs) > maxIntervalMs) {
                awaitingSecondClap = false
            }
            return
        }

        // Reject sustained sounds (speech/music lasting > ~180 ms / 9 frames)
        activeClapFrames++
        if (activeClapFrames > 9) {
            awaitingSecondClap = false
            return
        }

        if (nowMs < inRefractoryUntilMs) return
        inRefractoryUntilMs = nowMs + 110L // Prevent same single clap echoing across adjacent frames

        if (!awaitingSecondClap) {
            awaitingSecondClap = true
            firstClapTimeMs = nowMs
            lastClapTimeMs = nowMs
        } else {
            val delta = nowMs - firstClapTimeMs
            if (delta in minIntervalMs..maxIntervalMs) {
                awaitingSecondClap = false
                cooldownUntilMs = nowMs + cooldownMs
                lastClapTimeMs = nowMs
                onDoubleClap()
            } else if (delta > maxIntervalMs) {
                // Treat this clap as a fresh first clap
                firstClapTimeMs = nowMs
                lastClapTimeMs = nowMs
            }
        }
    }
}
