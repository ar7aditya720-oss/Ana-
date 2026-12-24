package com.ana.assistant

import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import kotlin.math.abs

/**
 * Siri-style transparent floating overlay showing ONLY the animated fluid orb
 * and a sleek glass caption pill (no square box), anchored at bottom-center by default.
 */
class FloatingOrbController(
    private val context: Context,
    private val prefs: AnaPreferences,
    private val onSpeakPressed: () -> Unit,
    private val onCommandSubmitted: (String) -> Unit,
    private val onHidePressed: () -> Unit
) {
    private val wm = context.getSystemService(Context.WINDOW_SERVICE) as WindowManager
    private val mainHandler = Handler(Looper.getMainLooper())
    private val density = context.resources.displayMetrics.density

    private var rootContainer: LinearLayout? = null
    private var siriOrb: SiriOrbView? = null
    private var captionPill: LinearLayout? = null
    private var panelStatus: TextView? = null
    private var panelTranscript: TextView? = null
    private var controlsRow: LinearLayout? = null
    private var inputRow: LinearLayout? = null
    private var layoutParams: WindowManager.LayoutParams? = null
    private var controlsExpanded = false
    private var autoHideRunnable: Runnable? = null

    private val stateListener = object : AnaStateBus.Listener {
        override fun onSnapshotChanged(snapshot: AnaUiSnapshot) {
            mainHandler.post { applySnapshot(snapshot) }
        }
    }

    fun isShowing(): Boolean = rootContainer != null

    fun show(autoHideAfterMs: Long = 0L): Boolean {
        if (!Settings.canDrawOverlays(context)) return false
        cancelAutoHide()
        if (rootContainer != null) {
            if (autoHideAfterMs > 0L) scheduleAutoHide(autoHideAfterMs)
            return true
        }

        val dp = { v: Int -> (v * density).toInt() }
        val dm = context.resources.displayMetrics

        val container = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setBackgroundColor(Color.TRANSPARENT)
        }

        val orb = SiriOrbView(context).apply {
            layoutParams = LinearLayout.LayoutParams(dp(144), dp(144))
            contentDescription = "Hey floating orb. Tap to speak or expand, drag to move."
        }
        siriOrb = orb

        val pillBg = GradientDrawable().apply {
            setColor(Color.argb(228, 12, 15, 24))
            cornerRadius = dp(20).toFloat()
            setStroke(dp(1), Color.argb(60, 56, 189, 248))
        }

        val pill = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            background = pillBg
            setPadding(dp(16), dp(10), dp(16), dp(10))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                topMargin = dp(2)
            }
        }

        val statusView = TextView(context).apply {
            text = AnaStateBus.current.statusMessage
            textSize = 13f
            gravity = Gravity.CENTER
            setTextColor(Color.rgb(224, 242, 254))
            maxWidth = dp(280)
        }
        panelStatus = statusView

        val transcriptView = TextView(context).apply {
            text = ""
            textSize = 11f
            gravity = Gravity.CENTER
            setTextColor(Color.rgb(148, 163, 184))
            visibility = View.GONE
            maxWidth = dp(280)
        }
        panelTranscript = transcriptView

        val inRow = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            visibility = View.GONE
            setPadding(0, dp(8), 0, dp(4))
        }
        val edit = EditText(context).apply {
            hint = "Ask Hey…"
            textSize = 13f
            setTextColor(Color.WHITE)
            setHintTextColor(0xff94a3b8.toInt())
            setBackgroundColor(Color.rgb(20, 24, 38))
            setPadding(dp(10), dp(6), dp(10), dp(6))
            layoutParams = LinearLayout.LayoutParams(dp(170), LinearLayout.LayoutParams.WRAP_CONTENT)
        }
        val sendBtn = Button(context).apply {
            text = "Go"
            textSize = 12f
            setOnClickListener {
                val txt = edit.text.toString().trim()
                if (txt.isNotEmpty()) {
                    edit.setText("")
                    onCommandSubmitted(txt)
                }
            }
        }
        inRow.addView(edit)
        inRow.addView(sendBtn)
        inputRow = inRow

        val btnRow = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            visibility = View.GONE
            setPadding(0, dp(4), 0, 0)
        }
        val speakBtn = Button(context).apply {
            text = "🎙 Speak"
            textSize = 11f
            setOnClickListener { onSpeakPressed() }
        }
        val openBtn = Button(context).apply {
            text = "App"
            textSize = 11f
            setOnClickListener {
                context.startActivity(Intent(context, MainActivity::class.java).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                })
            }
        }
        val hideBtn = Button(context).apply {
            text = "Close"
            textSize = 11f
            setOnClickListener {
                collapseControls()
                onHidePressed()
            }
        }
        btnRow.addView(speakBtn)
        btnRow.addView(openBtn)
        btnRow.addView(hideBtn)
        controlsRow = btnRow

        pill.addView(statusView)
        pill.addView(transcriptView)
        pill.addView(inRow)
        pill.addView(btnRow)
        captionPill = pill

        container.addView(orb)
        container.addView(pill)

        val defaultX = ((dm.widthPixels - dp(220)) / 2).coerceAtLeast(dp(16))
        val defaultY = (dm.heightPixels - dp(250)).coerceAtLeast(dp(80))

        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = if (prefs.orbX > 0) prefs.orbX else defaultX
            y = if (prefs.orbY > 0) prefs.orbY else defaultY
        }
        clampParamsToScreen(params)
        attachDragAndTapListener(orb, params, container)

        return try {
            wm.addView(container, params)
            rootContainer = container
            layoutParams = params
            AnaStateBus.addListener(stateListener)
            AnaStateBus.update { it.copy(overlayShowing = true) }
            if (autoHideAfterMs > 0L) scheduleAutoHide(autoHideAfterMs)
            true
        } catch (_: Exception) {
            rootContainer = null
            false
        }
    }

    fun scheduleAutoHide(delayMs: Long) {
        cancelAutoHide()
        val r = Runnable {
            if (!controlsExpanded) {
                hide()
            }
        }
        autoHideRunnable = r
        mainHandler.postDelayed(r, delayMs)
    }

    fun cancelAutoHide() {
        autoHideRunnable?.let { mainHandler.removeCallbacks(it) }
        autoHideRunnable = null
    }

    private fun attachDragAndTapListener(
        target: View,
        params: WindowManager.LayoutParams,
        container: View
    ) {
        var initialX = 0
        var initialY = 0
        var touchX = 0f
        var touchY = 0f
        var dragged = false
        val slop = 8f * density

        target.setOnTouchListener { _, event ->
            when (event.action) {
                MotionEvent.ACTION_DOWN -> {
                    cancelAutoHide()
                    initialX = params.x
                    initialY = params.y
                    touchX = event.rawX
                    touchY = event.rawY
                    dragged = false
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = event.rawX - touchX
                    val dy = event.rawY - touchY
                    if (abs(dx) > slop || abs(dy) > slop) {
                        dragged = true
                        params.x = initialX + dx.toInt()
                        params.y = initialY + dy.toInt()
                        clampParamsToScreen(params)
                        try { wm.updateViewLayout(container, params) } catch (_: Exception) {}
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (dragged) {
                        prefs.orbX = params.x
                        prefs.orbY = params.y
                    } else {
                        toggleControls()
                    }
                    true
                }
                else -> false
            }
        }
    }

    fun expandPanel() {
        mainHandler.post {
            cancelAutoHide()
            if (!controlsExpanded) toggleControls()
        }
    }

    private fun collapseControls() {
        if (controlsExpanded) toggleControls()
    }

    private fun toggleControls() {
        val container = rootContainer ?: return
        val params = layoutParams ?: return
        controlsExpanded = !controlsExpanded
        inputRow?.visibility = if (controlsExpanded) View.VISIBLE else View.GONE
        controlsRow?.visibility = if (controlsExpanded) View.VISIBLE else View.GONE
        params.flags = if (controlsExpanded) {
            WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
        } else {
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
        }
        clampParamsToScreen(params)
        try { wm.updateViewLayout(container, params) } catch (_: Exception) {}
    }

    fun onScreenConfigurationChanged() {
        val container = rootContainer ?: return
        val params = layoutParams ?: return
        clampParamsToScreen(params)
        try { wm.updateViewLayout(container, params) } catch (_: Exception) {}
    }

    private fun clampParamsToScreen(params: WindowManager.LayoutParams) {
        val dm = context.resources.displayMetrics
        val margin = (8 * density).toInt()
        val maxW = (dm.widthPixels - (150 * density).toInt()).coerceAtLeast(margin)
        val maxH = (dm.heightPixels - (190 * density).toInt()).coerceAtLeast(margin)
        params.x = params.x.coerceIn(margin, maxW)
        params.y = params.y.coerceIn(margin, maxH)
    }

    private fun applySnapshot(snapshot: AnaUiSnapshot) {
        siriOrb?.updateState(snapshot.state, snapshot.micLevel)
        panelStatus?.text = snapshot.statusMessage
        if (snapshot.lastTranscript.isNotBlank()) {
            panelTranscript?.text = "\"${snapshot.lastTranscript}\""
            panelTranscript?.visibility = View.VISIBLE
        } else {
            panelTranscript?.visibility = View.GONE
        }
    }

    fun hide() {
        cancelAutoHide()
        AnaStateBus.removeListener(stateListener)
        val container = rootContainer ?: return
        try { wm.removeView(container) } catch (_: Exception) {}
        rootContainer = null
        siriOrb = null
        layoutParams = null
        controlsExpanded = false
        AnaStateBus.update { it.copy(overlayShowing = false) }
    }
}
