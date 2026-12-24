package com.ana.assistant

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import kotlin.math.*

data class VoiceVerificationResult(
    val accepted: Boolean,
    val score: Double,
    val voicedFrames: Int,
    val reason: String
)

/**
 * Local speaker-embedding engine using 13 MFCCs + 13 delta MFCCs (mean & std = 52 dims)
 * with energy VAD and cepstral mean normalization.
 * Stores only mathematical speaker embeddings in app-private storage (never raw audio).
 */
class VoiceProfileManager(private val profileFile: File) {
    constructor(context: Context) : this(File(context.applicationContext.filesDir, "voice_profile.json"))
    private val sampleEmbeddings = mutableListOf<DoubleArray>()
    private var centroid: DoubleArray? = null

    init {
        load()
    }

    @Synchronized
    fun isEnrolled(): Boolean = centroid != null && sampleEmbeddings.isNotEmpty()

    @Synchronized
    fun enrolledSampleCount(): Int = sampleEmbeddings.size

    @Synchronized
    fun clearProfile() {
        sampleEmbeddings.clear()
        centroid = null
        if (profileFile.exists()) profileFile.delete()
    }

    @Synchronized
    fun enrollSamples(pcmSamplesList: List<ShortArray>): Boolean {
        val embeddings = pcmSamplesList.mapNotNull { extractEmbedding(it).first }
        if (embeddings.size < 2) return false
        sampleEmbeddings.clear()
        sampleEmbeddings.addAll(embeddings)
        centroid = computeCentroid(embeddings)
        save()
        return true
    }

    @Synchronized
    fun addSample(pcm: ShortArray): Pair<Boolean, Int> {
        val (emb, voiced) = extractEmbedding(pcm)
        if (emb == null) return false to voiced
        sampleEmbeddings.add(emb)
        centroid = computeCentroid(sampleEmbeddings)
        save()
        return true to voiced
    }

    @Synchronized
    fun verify(pcm: ShortArray, threshold: Float): VoiceVerificationResult {
        val c = centroid ?: return VoiceVerificationResult(false, 0.0, 0, "No enrolled voice profile.")
        val (emb, voiced) = extractEmbedding(pcm)
        if (emb == null) {
            return VoiceVerificationResult(
                false,
                0.0,
                voiced,
                "Speech sample too short ($voiced frames). Please speak a full phrase."
            )
        }
        val centroidSim = cosine(emb, c)
        val bestSampleSim = sampleEmbeddings.maxOfOrNull { cosine(emb, it) } ?: centroidSim
        val combined = 0.65 * centroidSim + 0.35 * bestSampleSim
        val accepted = combined >= threshold.toDouble()
        val msg = if (accepted) {
            "Voice verified (${(combined * 100).toInt()}%)"
        } else {
            "Voice confidence too low (${(combined * 100).toInt()}%). Use device authentication or retry."
        }
        return VoiceVerificationResult(accepted, combined, voiced, msg)
    }

    /**
     * Extracts a 52-D L2-normalized MFCC+Delta mean/std speaker embedding from 16 kHz mono PCM.
     */
    fun extractEmbedding(pcm: ShortArray): Pair<DoubleArray?, Int> {
        if (pcm.size < 1600) return null to 0

        // 1. Normalize & Pre-emphasis
        val x = DoubleArray(pcm.size)
        var maxAbs = 1.0
        for (s in pcm) {
            val a = abs(s.toDouble())
            if (a > maxAbs) maxAbs = a
        }
        val normScale = if (maxAbs > 500.0) 1.0 / maxAbs else 1.0 / 32768.0
        x[0] = pcm[0] * normScale
        for (i in 1 until pcm.size) {
            x[i] = (pcm[i] - 0.97 * pcm[i - 1]) * normScale
        }

        val frameLen = 400 // 25 ms @ 16kHz
        val hop = 160      // 10 ms @ 16kHz
        val fftSize = 512
        val numFilters = 26
        val numCepstra = 13

        val hamming = DoubleArray(frameLen) { i ->
            0.54 - 0.46 * cos(2.0 * PI * i / (frameLen - 1))
        }
        val melBank = buildMelFilterBank(fftSize, 16000, numFilters)

        val frameEnergies = mutableListOf<Double>()
        val rawFrames = mutableListOf<DoubleArray>()

        var pos = 0
        while (pos + frameLen <= x.size) {
            val real = DoubleArray(fftSize)
            val imag = DoubleArray(fftSize)
            var energy = 0.0
            for (i in 0 until frameLen) {
                val v = x[pos + i] * hamming[i]
                real[i] = v
                energy += v * v
            }
            frameEnergies.add(energy / frameLen)
            fft(real, imag)

            val powerSpec = DoubleArray(fftSize / 2 + 1)
            for (k in powerSpec.indices) {
                powerSpec[k] = (real[k] * real[k] + imag[k] * imag[k]) / fftSize
            }

            val logMel = DoubleArray(numFilters)
            for (m in 0 until numFilters) {
                var sum = 1e-10
                val filter = melBank[m]
                for (k in powerSpec.indices) {
                    sum += powerSpec[k] * filter[k]
                }
                logMel[m] = ln(sum)
            }

            // DCT-II (c1..c13)
            val mfcc = DoubleArray(numCepstra)
            for (c in 1..numCepstra) {
                var s = 0.0
                for (m in 0 until numFilters) {
                    s += logMel[m] * cos(PI * c * (m + 0.5) / numFilters)
                }
                mfcc[c - 1] = s
            }
            rawFrames.add(mfcc)
            pos += hop
        }

        if (frameEnergies.isEmpty()) return null to 0
        val sortedE = frameEnergies.sorted()
        val noiseFloor = sortedE[(sortedE.size * 0.15).toInt().coerceIn(0, sortedE.lastIndex)]
        val peakE = sortedE.last()
        if (maxAbs < 350.0) return null to 0
        val vadThreshold = if (noiseFloor > peakE * 0.40) {
            peakE * 0.08
        } else {
            max(noiseFloor * 2.8, peakE * 0.03)
        }

        val voiced = mutableListOf<DoubleArray>()
        for (i in rawFrames.indices) {
            if (frameEnergies[i] >= vadThreshold) {
                voiced.add(rawFrames[i])
            }
        }
        if (voiced.size < 28) return null to voiced.size

        // Compute delta MFCCs + Mean/Std pooling on volume-invariant c1..c13 -> 52 dims
        val featDim = numCepstra * 2
        val combinedFrames = Array(voiced.size) { i ->
            val prev = voiced[(i - 1).coerceAtLeast(0)]
            val next = voiced[(i + 1).coerceAtMost(voiced.lastIndex)]
            DoubleArray(featDim) { d ->
                if (d < numCepstra) voiced[i][d]
                else abs(0.5 * (next[d - numCepstra] - prev[d - numCepstra]))
            }
        }

        val mean = DoubleArray(featDim)
        for (f in combinedFrames) {
            for (d in 0 until featDim) mean[d] += f[d]
        }
        for (d in 0 until featDim) mean[d] /= combinedFrames.size

        val std = DoubleArray(featDim)
        for (f in combinedFrames) {
            for (d in 0 until featDim) {
                val diff = f[d] - mean[d]
                std[d] += diff * diff
            }
        }
        for (d in 0 until featDim) std[d] = sqrt(std[d] / combinedFrames.size)

        val emb = DoubleArray(featDim * 2)
        for (d in 0 until featDim) {
            emb[d] = mean[d]
            emb[featDim + d] = std[d]
        }
        l2Normalize(emb)
        return emb to voiced.size
    }

    private fun computeCentroid(vectors: List<DoubleArray>): DoubleArray {
        val dim = vectors.first().size
        val c = DoubleArray(dim)
        for (v in vectors) {
            for (i in 0 until dim) c[i] += v[i]
        }
        l2Normalize(c)
        return c
    }

    private fun l2Normalize(v: DoubleArray) {
        var s = 0.0
        for (x in v) s += x * x
        if (s <= 1e-12) return
        val inv = 1.0 / sqrt(s)
        for (i in v.indices) v[i] *= inv
    }

    private fun cosine(a: DoubleArray, b: DoubleArray): Double {
        var dot = 0.0
        for (i in a.indices) dot += a[i] * b[i]
        return dot.coerceIn(-1.0, 1.0)
    }

    private fun buildMelFilterBank(fftSize: Int, sampleRate: Int, numFilters: Int): Array<DoubleArray> {
        fun hzToMel(hz: Double) = 2595.0 * log10(1.0 + hz / 700.0)
        fun melToHz(mel: Double) = 700.0 * (10.0.pow(mel / 2595.0) - 1.0)

        val lowMel = hzToMel(80.0)
        val highMel = hzToMel(sampleRate / 2.0 - 400.0)
        val melPoints = DoubleArray(numFilters + 2) { i ->
            lowMel + (highMel - lowMel) * i / (numFilters + 1)
        }
        val bins = IntArray(numFilters + 2) { i ->
            floor((fftSize + 1) * melToHz(melPoints[i]) / sampleRate).toInt().coerceIn(0, fftSize / 2)
        }
        return Array(numFilters) { m ->
            val bank = DoubleArray(fftSize / 2 + 1)
            val left = bins[m]
            val center = bins[m + 1]
            val right = bins[m + 2]
            if (center > left) {
                for (k in left until center) bank[k] = (k - left).toDouble() / (center - left)
            }
            if (right > center) {
                for (k in center..right) bank[k] = (right - k).toDouble() / (right - center)
            }
            bank
        }
    }

    private fun fft(real: DoubleArray, imag: DoubleArray) {
        val n = real.size
        var j = 0
        for (i in 1 until n) {
            var bit = n shr 1
            while (j and bit != 0) {
                j = j xor bit
                bit = bit shr 1
            }
            j = j xor bit
            if (i < j) {
                val tr = real[i]; real[i] = real[j]; real[j] = tr
                val ti = imag[i]; imag[i] = imag[j]; imag[j] = ti
            }
        }
        var len = 2
        while (len <= n) {
            val ang = -2.0 * PI / len
            val wLenR = cos(ang)
            val wLenI = sin(ang)
            var i = 0
            while (i < n) {
                var wR = 1.0
                var wI = 0.0
                for (k in 0 until len / 2) {
                    val uR = real[i + k]
                    val uI = imag[i + k]
                    val vR = real[i + k + len / 2] * wR - imag[i + k + len / 2] * wI
                    val vI = real[i + k + len / 2] * wI + imag[i + k + len / 2] * wR
                    real[i + k] = uR + vR
                    imag[i + k] = uI + vI
                    real[i + k + len / 2] = uR - vR
                    imag[i + k + len / 2] = uI - vI
                    val nextWR = wR * wLenR - wI * wLenI
                    wI = wR * wLenI + wI * wLenR
                    wR = nextWR
                }
                i += len
            }
            len = len shl 1
        }
    }

    private fun save() {
        try {
            val root = JSONObject()
            val samplesArr = JSONArray()
            for (emb in sampleEmbeddings) {
                val vecArr = JSONArray()
                for (v in emb) vecArr.put(v)
                samplesArr.put(vecArr)
            }
            root.put("samples", samplesArr)
            profileFile.writeText(root.toString())
        } catch (_: Exception) {
        }
    }

    private fun load() {
        if (!profileFile.exists()) return
        try {
            val root = JSONObject(profileFile.readText())
            val samplesArr = root.optJSONArray("samples") ?: return
            sampleEmbeddings.clear()
            for (i in 0 until samplesArr.length()) {
                val vecArr = samplesArr.getJSONArray(i)
                val emb = DoubleArray(vecArr.length()) { j -> vecArr.getDouble(j) }
                sampleEmbeddings.add(emb)
            }
            if (sampleEmbeddings.isNotEmpty()) {
                centroid = computeCentroid(sampleEmbeddings)
            }
        } catch (_: Exception) {
            sampleEmbeddings.clear()
            centroid = null
        }
    }
}
