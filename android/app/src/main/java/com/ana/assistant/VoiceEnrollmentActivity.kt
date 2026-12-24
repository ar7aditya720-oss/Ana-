package com.ana.assistant

import android.Manifest
import android.annotation.SuppressLint
import android.content.pm.PackageManager
import android.graphics.Color
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Bundle
import android.view.Gravity
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.SeekBar
import android.widget.Switch
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Local voice enrollment & speaker verification test screen.
 * Captures 4 spoken phrases, extracts MFCC speaker embeddings into app-private storage,
 * and allows deleting or verifying with BiometricPrompt protection.
 */
class VoiceEnrollmentActivity : AppCompatActivity() {
    private lateinit var prefs: AnaPreferences
    private lateinit var voiceProfile: VoiceProfileManager
    private lateinit var statusText: TextView
    private lateinit var countText: TextView
    private lateinit var recordBtn: Button
    private lateinit var testBtn: Button
    private lateinit var enableSwitch: Switch

    private val prompts = listOf(
        "Hey Ana, open my assistant",
        "Hey Ana, what time is it",
        "Ana, check my battery status",
        "Ana, open phone settings"
    )
    private var recording = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = AnaPreferences(this)
        voiceProfile = VoiceProfileManager(this)
        buildUi()
        refreshLabels()
    }

    private fun buildUi() {
        val scroll = ScrollView(this).apply {
            setBackgroundColor(Color.rgb(8, 10, 25))
        }
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(36, 48, 36, 36)
        }

        val title = TextView(this).apply {
            text = "VOICE IDENTITY VERIFICATION"
            textSize = 18f
            gravity = Gravity.CENTER
            setTextColor(0xffe8e3ff.toInt())
        }
        val subtitle = TextView(this).apply {
            text = "Samples stay offline in app-private storage as mathematical MFCC embeddings. Sensitive actions still require Android Biometric / Device authentication."
            textSize = 12f
            gravity = Gravity.CENTER
            setTextColor(0xff9aa0c8.toInt())
            setPadding(0, 12, 0, 24)
        }
        countText = TextView(this).apply {
            textSize = 14f
            setTextColor(0xff9feaff.toInt())
            setPadding(0, 8, 0, 8)
        }
        statusText = TextView(this).apply {
            text = "Tap Record Sample and speak clearly for ~3 seconds."
            textSize = 13f
            gravity = Gravity.CENTER
            setTextColor(0xffe8e3ff.toInt())
            setPadding(0, 8, 0, 20)
        }

        recordBtn = Button(this).apply {
            text = "🎙 Record Enrollment Sample"
            setOnClickListener { captureSample(isTest = false) }
        }
        testBtn = Button(this).apply {
            text = "✓ Test Voice Verification"
            setOnClickListener { captureSample(isTest = true) }
        }

        enableSwitch = Switch(this).apply {
            text = "Require voice check on wake commands"
            isChecked = prefs.voiceVerificationEnabled
            setTextColor(0xffe8e3ff.toInt())
            setPadding(0, 20, 0, 12)
            setOnCheckedChangeListener { _, checked ->
                if (checked && !voiceProfile.isEnrolled()) {
                    isChecked = false
                    statusText.text = "Enroll at least 2 samples before enabling verification."
                } else {
                    prefs.voiceVerificationEnabled = checked
                }
            }
        }

        val threshLabel = TextView(this).apply {
            text = "Match threshold: ${(prefs.voiceVerifyThreshold * 100).toInt()}%"
            setTextColor(0xff9feaff.toInt())
            textSize = 12f
        }
        val threshBar = SeekBar(this).apply {
            max = 45 // 50%..95%
            progress = ((prefs.voiceVerifyThreshold - 0.50f) * 100).toInt().coerceIn(0, 45)
            setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                override fun onProgressChanged(sb: SeekBar?, p: Int, fromUser: Boolean) {
                    val v = 0.50f + p / 100f
                    prefs.voiceVerifyThreshold = v
                    threshLabel.text = "Match threshold: ${(v * 100).toInt()}%"
                }
                override fun onStartTrackingTouch(sb: SeekBar?) {}
                override fun onStopTrackingTouch(sb: SeekBar?) {}
            })
        }

        val deleteBtn = Button(this).apply {
            text = "Delete Enrolled Voice Profile"
            setOnClickListener { authenticateThenDelete() }
        }
        val backBtn = Button(this).apply {
            text = "Back to Ana"
            setOnClickListener { finish() }
        }

        root.addView(title)
        root.addView(subtitle)
        root.addView(countText)
        root.addView(statusText)
        root.addView(recordBtn)
        root.addView(testBtn)
        root.addView(enableSwitch)
        root.addView(threshLabel)
        root.addView(threshBar)
        root.addView(deleteBtn)
        root.addView(backBtn)
        scroll.addView(root)
        setContentView(scroll)
    }

    private fun refreshLabels() {
        val count = voiceProfile.enrolledSampleCount()
        val nextPrompt = prompts[count % prompts.size]
        countText.text = "Enrolled samples: $count (recommended: 4)"
        recordBtn.text = "🎙 Record Sample #${count + 1}"
        if (count < 4) {
            statusText.text = "Suggested phrase: \"$nextPrompt\""
        }
        testBtn.isEnabled = voiceProfile.isEnrolled()
    }

    @SuppressLint("MissingPermission")
    private fun captureSample(isTest: Boolean) {
        if (recording) return
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 201)
            return
        }
        recording = true
        recordBtn.isEnabled = false
        testBtn.isEnabled = false
        statusText.text = if (isTest) "Speak a phrase now (3s)…" else "Speak clearly now (3s)…"

        Thread {
            var rec: AudioRecord? = null
            try {
                val minBuf = AudioRecord.getMinBufferSize(
                    16000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
                ).coerceAtLeast(3200)
                rec = AudioRecord(
                    MediaRecorder.AudioSource.VOICE_RECOGNITION,
                    16000,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    minBuf * 2
                )
                rec.startRecording()
                val out = ByteArrayOutputStream()
                val buf = ByteArray(1280)
                val targetBytes = 16000 * 2 * 3 // 3 seconds
                while (out.size() < targetBytes) {
                    val n = rec.read(buf, 0, buf.size)
                    if (n > 0) out.write(buf, 0, n)
                }
                val bytes = out.toByteArray()
                val shorts = ShortArray(bytes.size / 2)
                ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().get(shorts)

                runOnUiThread {
                    if (isTest) {
                        val res = voiceProfile.verify(shorts, prefs.voiceVerifyThreshold)
                        statusText.text = res.reason
                    } else {
                        val (ok, voiced) = voiceProfile.addSample(shorts)
                        statusText.text = if (ok) {
                            "Sample saved ($voiced speech frames)."
                        } else {
                            "Not enough speech detected ($voiced frames). Please speak louder/longer."
                        }
                    }
                    refreshLabels()
                }
            } catch (e: Exception) {
                runOnUiThread { statusText.text = "Capture failed: ${e.message}" }
            } finally {
                try { rec?.stop() } catch (_: Exception) {}
                try { rec?.release() } catch (_: Exception) {}
                recording = false
                runOnUiThread {
                    recordBtn.isEnabled = true
                    testBtn.isEnabled = voiceProfile.isEnrolled()
                }
            }
        }.start()
    }

    private fun authenticateThenDelete() {
        val bm = BiometricManager.from(this)
        val authenticators = BiometricManager.Authenticators.BIOMETRIC_WEAK or
            BiometricManager.Authenticators.DEVICE_CREDENTIAL
        if (bm.canAuthenticate(authenticators) == BiometricManager.BIOMETRIC_SUCCESS) {
            val prompt = BiometricPrompt(
                this,
                ContextCompat.getMainExecutor(this),
                object : BiometricPrompt.AuthenticationCallback() {
                    override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                        voiceProfile.clearProfile()
                        prefs.voiceVerificationEnabled = false
                        enableSwitch.isChecked = false
                        statusText.text = "Enrolled voice profile deleted."
                        refreshLabels()
                    }

                    override fun onAuthenticationError(errorCode: Int, errString: CharSequence) {
                        statusText.text = "Authentication cancelled: $errString"
                    }
                }
            )
            val info = BiometricPrompt.PromptInfo.Builder()
                .setTitle("Confirm Voice Profile Deletion")
                .setSubtitle("Authenticate to delete your enrolled voice data")
                .setAllowedAuthenticators(authenticators)
                .build()
            prompt.authenticate(info)
        } else {
            voiceProfile.clearProfile()
            prefs.voiceVerificationEnabled = false
            enableSwitch.isChecked = false
            statusText.text = "Enrolled voice profile deleted."
            refreshLabels()
        }
    }
}
