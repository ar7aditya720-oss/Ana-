package com.ana.assistant

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.DashPathEffect
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RadialGradient
import android.graphics.Shader
import android.view.View
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.sin

/**
 * Transparent native Canvas view rendering the 3-layer harmonic fluid Siri-style orb.
 */
class SiriOrbView(context: Context) : View(context) {
    private var state: AssistantState = AssistantState.LISTENING
    private var micLevel: Float = 0f
    private var phase: Float = 0f
    private var smoothRadius: Float = 44f
    private var smoothWave: Float = 4f
    private var r1 = 34f; private var g1 = 211f; private var b1 = 238f
    private var r2 = 59f; private var g2 = 130f; private var b2 = 246f

    private val fillPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val strokePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val orbitPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 2f
        pathEffect = DashPathEffect(floatArrayOf(8f, 16f), 0f)
    }
    private val path = Path()

    fun updateState(newState: AssistantState, newMicLevel: Float) {
        state = newState
        micLevel = newMicLevel.coerceIn(0f, 1f)
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val cx = width / 2f
        val cy = height / 2f
        val density = resources.displayMetrics.density
        val base = (minOf(width, height) * 0.27f).coerceAtLeast(32f * density)

        val rgb = when (state) {
            AssistantState.IDLE, AssistantState.DISABLED -> floatArrayOf(56f, 189f, 248f, 99f, 102f, 241f)
            AssistantState.WAKE_DETECTED -> floatArrayOf(129f, 140f, 248f, 56f, 189f, 248f)
            AssistantState.LISTENING -> floatArrayOf(34f, 211f, 238f, 59f, 130f, 246f)
            AssistantState.PROCESSING, AssistantState.SPEAKING -> floatArrayOf(52f, 211f, 153f, 16f, 185f, 129f)
            AssistantState.PERMISSION_REQUIRED -> floatArrayOf(251f, 191f, 36f, 56f, 189f, 248f)
            AssistantState.ERROR -> floatArrayOf(244f, 63f, 94f, 225f, 29f, 72f)
        }
        val tr1 = rgb[0]; val tg1 = rgb[1]; val tb1 = rgb[2]
        val tr2 = rgb[3]; val tg2 = rgb[4]; val tb2 = rgb[5]

        r1 += (tr1 - r1) * 0.1f; g1 += (tg1 - g1) * 0.1f; b1 += (tb1 - b1) * 0.1f
        r2 += (tr2 - r2) * 0.1f; g2 += (tg2 - g2) * 0.1f; b2 += (tb2 - b2) * 0.1f

        val targetRadius = when (state) {
            AssistantState.LISTENING -> base * (1.05f + micLevel * 0.30f)
            AssistantState.WAKE_DETECTED -> base * 1.14f
            AssistantState.PROCESSING, AssistantState.SPEAKING -> base * 1.08f
            else -> base * (0.94f + sin(phase * 0.8f) * 0.04f)
        }
        val targetWave = when (state) {
            AssistantState.LISTENING -> (5f + micLevel * 18f) * density
            AssistantState.WAKE_DETECTED -> 9f * density
            AssistantState.PROCESSING, AssistantState.SPEAKING -> 6f * density
            else -> (2.2f + micLevel * 10f) * density
        }
        val speed = if (state == AssistantState.LISTENING || state == AssistantState.WAKE_DETECTED) 0.045f else 0.022f

        smoothRadius += (targetRadius - smoothRadius) * 0.14f
        smoothWave += (targetWave - smoothWave) * 0.16f
        phase += speed

        val c1 = Color.rgb(r1.toInt(), g1.toInt(), b1.toInt())
        val c2 = Color.rgb(r2.toInt(), g2.toInt(), b2.toInt())

        // Outer radial halo
        fillPaint.shader = RadialGradient(
            cx, cy, smoothRadius * 1.85f,
            intArrayOf(
                Color.argb(82, r1.toInt(), g1.toInt(), b1.toInt()),
                Color.argb(24, r2.toInt(), g2.toInt(), b2.toInt()),
                Color.TRANSPARENT
            ),
            floatArrayOf(0f, 0.58f, 1f),
            Shader.TileMode.CLAMP
        )
        canvas.drawCircle(cx, cy, smoothRadius * 1.85f, fillPaint)
        fillPaint.shader = null

        // Dotted orbital ring
        canvas.save()
        canvas.rotate((phase * 25f) % 360f, cx, cy)
        orbitPaint.color = Color.argb(50, r1.toInt(), g1.toInt(), b1.toInt())
        canvas.drawCircle(cx, cy, smoothRadius + 14f * density, orbitPaint)
        canvas.restore()

        // 3 Harmonic fluid rings
        val points = 72
        for (layer in 0 until 3) {
            path.reset()
            val layerOffset = layer * 2.1f
            val layerR = smoothRadius - layer * 3.5f * density
            for (i in 0..points) {
                val angle = (i.toFloat() / points) * (2.0 * PI).toFloat()
                val w1 = sin(angle * 3f + phase * 2f + layerOffset) * smoothWave
                val w2 = cos(angle * 5f - phase * 1.5f + layerOffset) * (smoothWave * 0.55f)
                val rr = layerR + w1 + w2
                val x = cx + cos(angle) * rr
                val y = cy + sin(angle) * rr
                if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
            }
            path.close()
            if (layer == 0) {
                fillPaint.shader = LinearGradient(
                    cx - smoothRadius, cy - smoothRadius,
                    cx + smoothRadius, cy + smoothRadius,
                    Color.argb(95, r1.toInt(), g1.toInt(), b1.toInt()),
                    Color.argb(65, r2.toInt(), g2.toInt(), b2.toInt()),
                    Shader.TileMode.CLAMP
                )
                canvas.drawPath(path, fillPaint)
                fillPaint.shader = null
                strokePaint.color = Color.argb(205, r1.toInt(), g1.toInt(), b1.toInt())
                strokePaint.strokeWidth = 1.8f * density
                canvas.drawPath(path, strokePaint)
            } else {
                strokePaint.color = Color.argb((115 - layer * 25), Color.red(if (layer == 1) c2 else c1), Color.green(if (layer == 1) c2 else c1), Color.blue(if (layer == 1) c2 else c1))
                strokePaint.strokeWidth = 1.2f * density
                canvas.drawPath(path, strokePaint)
            }
        }

        // Inner luminous nucleus
        fillPaint.shader = RadialGradient(
            cx, cy, smoothRadius * 0.52f,
            intArrayOf(Color.argb(225, 255, 255, 255), Color.argb(120, r1.toInt(), g1.toInt(), b1.toInt()), Color.TRANSPARENT),
            floatArrayOf(0f, 0.42f, 1f),
            Shader.TileMode.CLAMP
        )
        canvas.drawCircle(cx, cy, smoothRadius * 0.52f, fillPaint)
        fillPaint.shader = null

        postInvalidateOnAnimation()
    }
}
