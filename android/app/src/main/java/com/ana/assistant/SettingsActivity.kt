package com.ana.assistant

import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.provider.Settings
import android.view.Gravity
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.SeekBar
import android.widget.Switch
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity

/**
 * Local settings for offline Hey Ana model, Double-Clap parameters,
 * battery optimization guidance, ML command learner stats, and optional LAN PC sync.
 */
class SettingsActivity : AppCompatActivity() {
    private lateinit var prefs: AnaPreferences
    private lateinit var modelManager: VoskModelManager
    private lateinit var learner: AdaptiveIntentLearner

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = AnaPreferences(this)
        modelManager = VoskModelManager(this)
        learner = AdaptiveIntentLearner(this)
        buildUi()
    }

    private fun buildUi() {
        val scroll = ScrollView(this).apply { setBackgroundColor(Color.rgb(8, 10, 25)) }
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(36, 48, 36, 36)
        }

        val title = TextView(this).apply {
            text = "ANA SETTINGS & OFFLINE MODELS"
            textSize = 18f
            gravity = Gravity.CENTER
            setTextColor(0xffe8e3ff.toInt())
            setPadding(0, 0, 0, 20)
        }

        // Offline Vosk Model
        val modelStatus = TextView(this).apply {
            text = "Active Speech Model: ${modelManager.activeModelLabel()}"
            textSize = 13f
            setTextColor(0xff9feaff.toInt())
        }
        val downloadBtn = Button(this).apply {
            text = if (modelManager.isSmallModelReady()) "Re-download Fast Model (40 MB)" else "Download Fast Offline Model (~40 MB)"
            setOnClickListener {
                isEnabled = false
                modelManager.downloadAndInstall(
                    accurate = false,
                    onProgress = { pct, msg ->
                        runOnUiThread { modelStatus.text = "$msg ($pct%)" }
                    },
                    onFinished = { ok, msg ->
                        runOnUiThread {
                            isEnabled = true
                            modelStatus.text = msg
                            if (ok) AnaForegroundService.syncService(this@SettingsActivity)
                        }
                    }
                )
            }
        }
        val downloadAccBtn = Button(this).apply {
            text = if (modelManager.isAccurateModelReady()) "Re-download High-Accuracy Model (128 MB)" else "Download High-Accuracy Model (~128 MB, Better Recognition)"
            setOnClickListener {
                isEnabled = false
                modelManager.downloadAndInstall(
                    accurate = true,
                    onProgress = { pct, msg ->
                        runOnUiThread { modelStatus.text = "$msg ($pct%)" }
                    },
                    onFinished = { ok, msg ->
                        runOnUiThread {
                            isEnabled = true
                            modelStatus.text = msg
                            if (ok) AnaForegroundService.syncService(this@SettingsActivity)
                        }
                    }
                )
            }
        }

        // Double-Clap Sensitivity & Interval
        val sensLabel = TextView(this).apply {
            text = "Double-clap sensitivity: ${(prefs.clapSensitivity * 100).toInt()}%"
            setTextColor(0xffe8e3ff.toInt())
            setPadding(0, 24, 0, 4)
        }
        val sensBar = SeekBar(this).apply {
            max = 90
            progress = ((prefs.clapSensitivity - 0.1f) * 100).toInt().coerceIn(0, 90)
            setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                override fun onProgressChanged(sb: SeekBar?, p: Int, fromUser: Boolean) {
                    val v = 0.1f + p / 100f
                    prefs.clapSensitivity = v
                    sensLabel.text = "Double-clap sensitivity: ${(v * 100).toInt()}%"
                }
                override fun onStartTrackingTouch(sb: SeekBar?) {}
                override fun onStopTrackingTouch(sb: SeekBar?) {}
            })
        }

        val intervalLabel = TextView(this).apply {
            text = "Max double-clap gap: ${prefs.clapIntervalMaxMs} ms"
            setTextColor(0xffe8e3ff.toInt())
            setPadding(0, 14, 0, 4)
        }
        val intervalBar = SeekBar(this).apply {
            max = 1200 // 400..1600ms
            progress = (prefs.clapIntervalMaxMs - 400L).toInt().coerceIn(0, 1200)
            setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                override fun onProgressChanged(sb: SeekBar?, p: Int, fromUser: Boolean) {
                    val ms = 400L + p
                    prefs.clapIntervalMaxMs = ms
                    intervalLabel.text = "Max double-clap gap: $ms ms"
                }
                override fun onStartTrackingTouch(sb: SeekBar?) {}
                override fun onStopTrackingTouch(sb: SeekBar?) {}
            })
        }

        // Adaptive ML Command Learner
        val mlLabel = TextView(this).apply {
            text = "Adaptive ML Command Memory: ${learner.learnedCommandCount()} reinforced patterns"
            setTextColor(0xff9feaff.toInt())
            setPadding(0, 24, 0, 8)
        }
        val resetMlBtn = Button(this).apply {
            text = "Reset Learned Command Aliases"
            setOnClickListener {
                learner.resetLearnedData()
                mlLabel.text = "Adaptive ML Command Memory reset (${learner.learnedCommandCount()} seeds)"
            }
        }

        // Battery optimization guidance
        val batteryNote = TextView(this).apply {
            text = "Android & Samsung Battery Tip: For reliable background Hey Ana / Double-Clap listening, set Battery usage to Unrestricted in App Info and keep Ana's notification active."
            textSize = 12f
            setTextColor(0xff9aa0c8.toInt())
            setPadding(0, 22, 0, 8)
        }
        val batteryBtn = Button(this).apply {
            text = "Open App Battery Settings"
            setOnClickListener {
                try {
                    startActivity(
                        Intent(
                            Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                            Uri.parse("package:$packageName")
                        )
                    )
                } catch (_: Exception) {
                }
            }
        }

        // Optional LAN PC Sync (Phase 9)
        val lanHeader = TextView(this).apply {
            text = "OPTIONAL LAN WINDOWS COMPANION"
            textSize = 13f
            setTextColor(0xffe8e3ff.toInt())
            setPadding(0, 24, 0, 6)
        }
        val lanSwitch = Switch(this).apply {
            text = "Enable local-network PC bridge"
            isChecked = prefs.lanSyncEnabled
            setTextColor(0xffe8e3ff.toInt())
            setOnCheckedChangeListener { _, checked -> prefs.lanSyncEnabled = checked }
        }
        val hostEdit = EditText(this).apply {
            hint = "Windows PC LAN IP (e.g. 192.168.1.42)"
            setText(prefs.lanPeerHost)
            setTextColor(Color.WHITE)
            setHintTextColor(0xff8e92b5.toInt())
        }
        val tokenEdit = EditText(this).apply {
            hint = "Shared pairing PIN/token"
            setText(prefs.lanPairingToken)
            setTextColor(Color.WHITE)
            setHintTextColor(0xff8e92b5.toInt())
        }
        val lanStatus = TextView(this).apply {
            text = ""
            setTextColor(0xff9feaff.toInt())
            textSize = 12f
        }
        val saveLanBtn = Button(this).apply {
            text = "Save & Ping PC Companion"
            setOnClickListener {
                prefs.lanPeerHost = hostEdit.text.toString().trim()
                prefs.lanPairingToken = tokenEdit.text.toString().trim()
                prefs.lanSyncEnabled = true
                lanSwitch.isChecked = true
                lanStatus.text = "Pinging ${prefs.lanPeerHost}:${prefs.lanPeerPort}…"
                LanSyncBridge.sendCommandToPeer(
                    prefs.lanPeerHost, prefs.lanPeerPort, prefs.lanPairingToken, "hello"
                ) { ok, reply ->
                    runOnUiThread { lanStatus.text = if (ok) "Connected: $reply" else reply }
                }
            }
        }

        val backBtn = Button(this).apply {
            text = "Save & Return"
            setOnClickListener {
                AnaForegroundService.syncService(this@SettingsActivity)
                finish()
            }
        }

        root.addView(title)
        root.addView(modelStatus)
        root.addView(downloadBtn)
        root.addView(downloadAccBtn)
        root.addView(sensLabel)
        root.addView(sensBar)
        root.addView(intervalLabel)
        root.addView(intervalBar)
        root.addView(mlLabel)
        root.addView(resetMlBtn)
        root.addView(batteryNote)
        root.addView(batteryBtn)
        root.addView(lanHeader)
        root.addView(lanSwitch)
        root.addView(hostEdit)
        root.addView(tokenEdit)
        root.addView(saveLanBtn)
        root.addView(lanStatus)
        root.addView(backBtn)

        scroll.addView(root)
        setContentView(scroll)
    }
}
