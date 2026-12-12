package com.universal.translator

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.RectF
import android.os.Build
import android.os.IBinder
import android.text.Layout
import android.text.StaticLayout
import android.text.TextDirectionHeuristics
import android.text.TextPaint
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import androidx.core.app.NotificationCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Draws a transparent, click-through TYPE_APPLICATION_OVERLAY window above target APKs.
 * Masks source text using each element's bgColor and renders translated text at exact bounds
 * with RTL/LTR support. Also hosts Layer B MediaProjectionVisualReader when granted.
 */
class ClickThroughOverlayService : Service() {

    companion object {
        const val ACTION_START_OVERLAY = "com.universal.translator.ACTION_START_OVERLAY"
        const val ACTION_START_PROJECTION = "com.universal.translator.ACTION_START_PROJECTION"
        const val ACTION_CLEAR_OVERLAY = "com.universal.translator.ACTION_CLEAR_OVERLAY"
        const val ACTION_STOP_SERVICE = "com.universal.translator.ACTION_STOP_SERVICE"

        const val EXTRA_RESULT_CODE = "extra_result_code"
        const val EXTRA_RESULT_DATA = "extra_result_data"

        private const val CHANNEL_ID = "universal_overlay_channel"
        private const val NOTIFICATION_ID = 1001

        @Volatile
        private var instance: ClickThroughOverlayService? = null

        fun updateTranslatedElements(elements: List<UnifiedTranslatedElement>) {
            instance?.renderElements(elements)
        }

        fun clearOverlay() {
            instance?.renderElements(emptyList())
        }

        fun triggerLayerBOcrFallback(appId: String) {
            instance?.runOcrFallback(appId)
        }
    }

    private lateinit var windowManager: WindowManager
    private var overlayView: OverlayCanvasView? = null
    private var visualReader: MediaProjectionVisualReader? = null
    private var projectionLoopJob: Job? = null

    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private lateinit var prefs: TranslatorPrefs

    override fun onCreate() {
        super.onCreate()
        instance = this
        prefs = TranslatorPrefs(this)
        windowManager = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        visualReader = MediaProjectionVisualReader(this)
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START_PROJECTION -> {
                startForegroundWithType(isProjection = true)
                ensureOverlayAttached()
                val resultCode = intent.getIntExtra(EXTRA_RESULT_CODE, Activity.RESULT_CANCELED)
                @Suppress("DEPRECATION")
                val data: Intent? = intent.getParcelableExtra(EXTRA_RESULT_DATA)
                if (resultCode == Activity.RESULT_OK && data != null) {
                    visualReader?.start(resultCode, data)
                    startPeriodicFrameDiffLoop()
                }
            }
            ACTION_CLEAR_OVERLAY -> {
                renderElements(emptyList())
            }
            ACTION_STOP_SERVICE -> {
                stopSelf()
            }
            else -> {
                startForegroundWithType(isProjection = false)
                ensureOverlayAttached()
            }
        }
        return START_STICKY
    }

    private fun startForegroundWithType(isProjection: Boolean) {
        val notification = buildNotification()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val serviceType = if (isProjection && Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION
            } else if (isProjection) {
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION
            } else {
                0
            }
            if (serviceType != 0) {
                startForeground(NOTIFICATION_ID, notification, serviceType)
                return
            }
        }
        startForeground(NOTIFICATION_ID, notification)
    }

    private fun ensureOverlayAttached() {
        if (overlayView != null) return

        val view = OverlayCanvasView(this)
        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or
                WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.TOP or Gravity.START
        }

        windowManager.addView(view, params)
        overlayView = view
    }

    private fun renderElements(elements: List<UnifiedTranslatedElement>) {
        overlayView?.post {
            overlayView?.updateElements(elements)
        }
    }

    private fun startPeriodicFrameDiffLoop() {
        projectionLoopJob?.cancel()
        projectionLoopJob = serviceScope.launch(Dispatchers.Default) {
            while (isActive) {
                delay(900L)
                val reader = visualReader ?: continue
                if (!reader.isRunning) continue
                val ocrElements = reader.captureAndExtractIfChanged(force = false)
                if (ocrElements.isNotEmpty()) {
                    translateAndRenderOcr("visual-frame", ocrElements)
                }
            }
        }
    }

    private fun runOcrFallback(appId: String) {
        val reader = visualReader ?: return
        if (!reader.isRunning) return

        serviceScope.launch(Dispatchers.Default) {
            val ocrElements = reader.captureAndExtractIfChanged(force = true)
            if (ocrElements.isNotEmpty()) {
                translateAndRenderOcr(appId, ocrElements)
            }
        }
    }

    private suspend fun translateAndRenderOcr(
        appId: String,
        ocrElements: List<UnifiedElement>
    ) {
        val client = CoreEngineClient(baseUrl = prefs.engineBaseUrl)
        val request = UnifiedElementsRequest(
            appId = appId,
            localeTarget = prefs.targetLocale,
            elements = ocrElements
        )
        client.translateElements(request).onSuccess { response ->
            renderElements(response.elements)
        }
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val manager = getSystemService(NotificationManager::class.java)
            val channel = NotificationChannel(
                CHANNEL_ID,
                getString(R.string.notification_channel_name),
                NotificationManager.IMPORTANCE_LOW
            )
            manager.createNotificationChannel(channel)
        }
    }

    private fun buildNotification(): Notification {
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle(getString(R.string.app_name))
            .setContentText("Click-through translation overlay active")
            .setSmallIcon(android.R.drawable.ic_menu_edit)
            .setOngoing(true)
            .build()
    }

    override fun onDestroy() {
        instance = null
        projectionLoopJob?.cancel()
        visualReader?.stop()
        overlayView?.let { view ->
            runCatching { windowManager.removeView(view) }
        }
        overlayView = null
        serviceScope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    /**
     * Custom transparent Canvas view that masks original text with bgColor
     * and draws translated text inside the exact bounding box with RTL/LTR support.
     */
    private class OverlayCanvasView(context: Context) : View(context) {
        private var elements: List<UnifiedTranslatedElement> = emptyList()

        private val maskPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.FILL
        }

        private val textPaint = TextPaint(Paint.ANTI_ALIAS_FLAG)
        private val rectBuffer = RectF()

        fun updateElements(newElements: List<UnifiedTranslatedElement>) {
            elements = newElements
            invalidate()
        }

        override fun onDraw(canvas: Canvas) {
            super.onDraw(canvas)
            if (elements.isEmpty()) return

            for (el in elements) {
                val b = el.bounds
                if (b.w <= 0 || b.h <= 0 || el.translatedText.isBlank()) continue

                rectBuffer.set(
                    b.x.toFloat(),
                    b.y.toFloat(),
                    (b.x + b.w).toFloat(),
                    (b.y + b.h).toFloat()
                )

                // 1. Mask original source text with sampled/reported background color
                maskPaint.color = safeParseColor(el.bgColor, Color.WHITE)
                canvas.drawRoundRect(rectBuffer, 6f, 6f, maskPaint)

                // 2. Render translated text with RTL/LTR directionality and auto-fit sizing
                textPaint.color = safeParseColor(el.textColor, Color.parseColor("#1A1A1A"))
                val layout = buildFittedLayout(el.translatedText, el.direction, b.w, b.h)

                canvas.save()
                val verticalOffset = ((b.h - layout.height) / 2f).coerceAtLeast(0f)
                canvas.translate(b.x.toFloat(), b.y.toFloat() + verticalOffset)
                layout.draw(canvas)
                canvas.restore()
            }
        }

        private fun buildFittedLayout(
            text: String,
            direction: String,
            boxWidth: Int,
            boxHeight: Int
        ): StaticLayout {
            val maxTextWidth = boxWidth.coerceAtLeast(1)
            val heuristic = if (direction.equals("RTL", ignoreCase = true)) {
                TextDirectionHeuristics.RTL
            } else {
                TextDirectionHeuristics.FIRSTSTRONG_LTR
            }

            var sizePx = (boxHeight * 0.62f).coerceIn(22f, 52f)
            while (sizePx > 16f) {
                textPaint.textSize = sizePx
                val candidate = StaticLayout.Builder.obtain(text, 0, text.length, textPaint, maxTextWidth)
                    .setAlignment(Layout.Alignment.ALIGN_NORMAL)
                    .setTextDirection(heuristic)
                    .setIncludePad(false)
                    .build()
                if (candidate.height <= boxHeight) {
                    return candidate
                }
                sizePx -= 3f
            }

            textPaint.textSize = sizePx
            return StaticLayout.Builder.obtain(text, 0, text.length, textPaint, maxTextWidth)
                .setAlignment(Layout.Alignment.ALIGN_NORMAL)
                .setTextDirection(heuristic)
                .setIncludePad(false)
                .build()
        }

        private fun safeParseColor(hex: String, fallback: Int): Int {
            return try {
                Color.parseColor(hex)
            } catch (_: IllegalArgumentException) {
                fallback
            }
        }
    }
}
