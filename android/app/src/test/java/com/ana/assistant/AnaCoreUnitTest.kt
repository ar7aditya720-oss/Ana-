package com.ana.assistant

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.sin

class AnaCoreUnitTest {

    @Test
    fun doubleClapDetector_triggersOnTwoClapsWithinInterval_andEnforcesCooldown() {
        var triggers = 0
        val detector = DoubleClapDetector(
            minIntervalMs = 150L,
            maxIntervalMs = 900L,
            sensitivity = 0.6f,
            cooldownMs = 2000L,
            onDoubleClap = { triggers++ }
        )

        val quiet = ShortArray(320) { 20 }
        // Warm up noise floor
        for (i in 0 until 20) {
            detector.processFrame(quiet, nowMs = 1000L + i * 20L)
        }

        // Sharp alternating-sign wideband clap impulse
        val clap = ShortArray(320) { idx ->
            if (idx < 60) (if (idx % 2 == 0) 14000 else -14000).toShort() else 30
        }

        // Clap 1 at 2000 ms
        detector.processFrame(clap, nowMs = 2000L)
        assertEquals(0, triggers)

        // Quiet gap
        for (i in 1..15) {
            detector.processFrame(quiet, nowMs = 2000L + i * 20L)
        }

        // Clap 2 at 2400 ms (400 ms gap -> inside [150, 900])
        detector.processFrame(clap, nowMs = 2400L)
        assertEquals(1, triggers)

        // Immediate extra claps inside cooldown should not retrigger
        detector.processFrame(clap, nowMs = 2700L)
        detector.processFrame(clap, nowMs = 3100L)
        assertEquals(1, triggers)
    }

    @Test
    fun doubleClapDetector_rejectsSustainedSpeechLikeTone() {
        var triggers = 0
        val detector = DoubleClapDetector(onDoubleClap = { triggers++ })
        // Low-frequency sustained sine wave (200 Hz vowel-like)
        val vowel = ShortArray(320) { idx ->
            (8000.0 * sin(2.0 * PI * 200.0 * idx / 16000.0)).toInt().toShort()
        }
        for (i in 0 until 40) {
            detector.processFrame(vowel, nowMs = 5000L + i * 20L)
        }
        assertEquals(0, triggers)
    }

    @Test
    fun wakePhraseMatcher_detectsHeyAnaVariantsAndIgnoresUnrelated() {
        assertFalse(WakeWordEngine.isWakePhrase("hey"))
        assertFalse(WakeWordEngine.isWakePhrase("hey hey"))
        assertTrue(WakeWordEngine.isWakePhrase("hey ana"))
        assertTrue(WakeWordEngine.isWakePhrase("hey assistant"))
        assertFalse(WakeWordEngine.isWakePhrase("ok"))
        assertFalse(WakeWordEngine.isWakePhrase("oh"))
        assertFalse(WakeWordEngine.isWakePhrase("ah"))
        assertFalse(WakeWordEngine.isWakePhrase("open youtube"))
        assertFalse(WakeWordEngine.isWakePhrase("banana bread"))
    }

    @Test
    fun intentLearnerNormalizer_cleansPunctuationAndCase() {
        assertEquals("open whatsapp", AdaptiveIntentLearner.normalize("  Open, WhatsApp!! "))
        assertEquals("search google for internship", AdaptiveIntentLearner.normalize("Search Google for internship?"))
    }

    @Test
    fun voiceEmbedding_extractsDistinctVectorsForDifferentSpectralFormants() {
        // Build two distinct synthetic harmonic speakers (male-like 130 Hz vs female-like 240 Hz formants)
        fun synthVoice(f0: Double, formant1: Double, formant2: Double): ShortArray {
            return ShortArray(16000 * 2) { i ->
                val t = i / 16000.0
                val sig = 0.45 * sin(2 * PI * f0 * t) +
                    0.35 * sin(2 * PI * formant1 * t) +
                    0.20 * sin(2 * PI * formant2 * t)
                (sig * 12000.0).toInt().coerceIn(-32767, 32767).toShort()
            }
        }

        val speakerA1 = synthVoice(130.0, 520.0, 1400.0)
        val speakerA2 = synthVoice(133.0, 535.0, 1420.0)
        val speakerB = synthVoice(245.0, 820.0, 2350.0)

        val tmpFile = java.io.File.createTempFile("vp_test", ".json")
        tmpFile.delete()
        val mgr = VoiceProfileManager(tmpFile)
        val (eA1, framesA1) = mgr.extractEmbedding(speakerA1)
        val (eA2, _) = mgr.extractEmbedding(speakerA2)
        val (eB, _) = mgr.extractEmbedding(speakerB)
        assertNotNull(eA1)
        assertNotNull(eA2)
        assertNotNull(eB)
        assertTrue(framesA1 >= 28)

        fun dot(a: DoubleArray, b: DoubleArray): Double {
            var s = 0.0
            for (i in a.indices) s += a[i] * b[i]
            return s
        }
        val sameScore = dot(eA1!!, eA2!!)
        val diffScore = dot(eA1, eB!!)
        assertTrue("Expected same speaker ($sameScore) > different ($diffScore)", sameScore > diffScore + 0.15)

        val silence = ShortArray(16000) { 5 }
        val (eSil, _) = mgr.extractEmbedding(silence)
        assertNull(eSil)
    }
}
