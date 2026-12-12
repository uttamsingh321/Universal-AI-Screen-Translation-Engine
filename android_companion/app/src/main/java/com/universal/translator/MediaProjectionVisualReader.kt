package com.universal.translator

import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.Rect
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.Image
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Handler
import android.os.Looper
import android.util.DisplayMetrics
import android.view.WindowManager
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.latin.TextRecognizerOptions
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlin.coroutines.resume
import kotlin.math.abs

/**
 * Layer B ("Google Lens" Visual Reader):
 * Uses MediaProjection + ImageReader to capture frames, runs fast pixel frame-diffing
 * to skip unchanged frames, and performs on-device ML Kit OCR on changed frames.
 */
class MediaProjectionVisualReader(private val context: Context) {

    private var mediaProjection: MediaProjection? = null
    private var virtualDisplay: VirtualDisplay? = null
    private var imageReader: ImageReader? = null
    private var previousFrameSample: IntArray? = null

    private var screenWidth = 1080
    private var screenHeight = 1920
    private var screenDensity = DisplayMetrics.DENSITY_HIGH

    private val recognizer = TextRecognition.getClient(TextRecognizerOptions.DEFAULT_OPTIONS)
    private val mainHandler = Handler(Looper.getMainLooper())

    val isRunning: Boolean
        get() = mediaProjection != null && imageReader != null

    fun start(resultCode: Int, data: Intent) {
        stop()

        val wm = context.getSystemService(Context.WINDOW_SERVICE) as WindowManager
        val metrics = DisplayMetrics()
        @Suppress("DEPRECATION")
        wm.defaultDisplay.getRealMetrics(metrics)
        screenWidth = metrics.widthPixels
        screenHeight = metrics.heightPixels
        screenDensity = metrics.densityDpi

        val projectionManager =
            context.getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val projection = projectionManager.getMediaProjection(resultCode, data) ?: return
        projection.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                stop()
            }
        }, mainHandler)

        val reader = ImageReader.newInstance(
            screenWidth,
            screenHeight,
            PixelFormat.RGBA_8888,
            2
        )

        val display = projection.createVirtualDisplay(
            "UniversalVisualReader",
            screenWidth,
            screenHeight,
            screenDensity,
            DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
            reader.surface,
            null,
            mainHandler
        )

        mediaProjection = projection
        imageReader = reader
        virtualDisplay = display
        previousFrameSample = null
    }

    /**
     * Captures the latest frame, checks pixel delta against the previous frame,
     * and runs OCR if the frame changed (or if [force] is true).
     */
    suspend fun captureAndExtractIfChanged(force: Boolean = false): List<UnifiedElement> {
        val reader = imageReader ?: return emptyList()
        val image = reader.acquireLatestImage() ?: return emptyList()

        val bitmap = try {
            imageToBitmap(image)
        } finally {
            image.close()
        } ?: return emptyList()

        return try {
            if (!force && !hasFrameChanged(bitmap)) {
                emptyList()
            } else {
                runOcr(bitmap)
            }
        } finally {
            bitmap.recycle()
        }
    }

    private fun imageToBitmap(image: Image): Bitmap? {
        val plane = image.planes.firstOrNull() ?: return null
        val buffer = plane.buffer
        val pixelStride = plane.pixelStride
        val rowStride = plane.rowStride
        val rowPadding = rowStride - pixelStride * screenWidth

        val paddedWidth = screenWidth + rowPadding / pixelStride
        val paddedBitmap = Bitmap.createBitmap(
            paddedWidth,
            screenHeight,
            Bitmap.Config.ARGB_8888
        )
        paddedBitmap.copyPixelsFromBuffer(buffer)

        return if (paddedWidth == screenWidth) {
            paddedBitmap
        } else {
            val cropped = Bitmap.createBitmap(paddedBitmap, 0, 0, screenWidth, screenHeight)
            paddedBitmap.recycle()
            cropped
        }
    }

    /**
     * Downsampled 32x32 grid pixel-diffing to avoid running OCR on static frames.
     */
    private fun hasFrameChanged(bitmap: Bitmap): Boolean {
        val gridSize = 32
        val sample = IntArray(gridSize * gridSize)
        val stepX = (bitmap.width / gridSize).coerceAtLeast(1)
        val stepY = (bitmap.height / gridSize).coerceAtLeast(1)

        var idx = 0
        for (gy in 0 until gridSize) {
            val y = (gy * stepY).coerceAtMost(bitmap.height - 1)
            for (gx in 0 until gridSize) {
                val x = (gx * stepX).coerceAtMost(bitmap.width - 1)
                sample[idx++] = bitmap.getPixel(x, y)
            }
        }

        val prev = previousFrameSample
        previousFrameSample = sample
        if (prev == null || prev.size != sample.size) return true

        var changedPixels = 0
        val channelDiffThreshold = 18
        for (i in sample.indices) {
            val c1 = prev[i]
            val c2 = sample[i]
            val dr = abs(Color.red(c1) - Color.red(c2))
            val dg = abs(Color.green(c1) - Color.green(c2))
            val db = abs(Color.blue(c1) - Color.blue(c2))
            if (dr + dg + db > channelDiffThreshold * 3) {
                changedPixels++
            }
        }

        // Trigger OCR if >1.5% of sampled grid pixels changed
        return changedPixels > (sample.size * 0.015)
    }

    private suspend fun runOcr(bitmap: Bitmap): List<UnifiedElement> =
        suspendCancellableCoroutine { cont ->
            val inputImage = InputImage.fromBitmap(bitmap, 0)
            recognizer.process(inputImage)
                .addOnSuccessListener { visionText ->
                    val elements = ArrayList<UnifiedElement>()
                    var lineIndex = 0
                    for (block in visionText.textBlocks) {
                        for (line in block.lines) {
                            val text = line.text.trim()
                            val box = line.boundingBox ?: continue
                            if (text.isEmpty() || box.width() <= 0 || box.height() <= 0) continue

                            val (bgHex, fgHex) = sampleBgAndTextColors(bitmap, box)
                            val fontSize = (box.height() * 0.65f).toInt().coerceIn(10, 48)
                            elements.add(
                                UnifiedElement(
                                    id = "ocr_${lineIndex++}_${box.left}_${box.top}",
                                    text = text,
                                    bounds = ElementBounds(
                                        x = box.left,
                                        y = box.top,
                                        w = box.width(),
                                        h = box.height()
                                    ),
                                    source = "ocr",
                                    bgColor = bgHex,
                                    textColor = fgHex,
                                    direction = detectDirection(text),
                                    fontSize = fontSize
                                )
                            )
                        }
                    }
                    if (cont.isActive) cont.resume(elements)
                }
                .addOnFailureListener {
                    if (cont.isActive) cont.resume(emptyList())
                }
        }

    private fun sampleBgAndTextColors(bitmap: Bitmap, box: Rect): Pair<String, String> {
        val safeLeft = box.left.coerceIn(0, bitmap.width - 1)
        val safeTop = box.top.coerceIn(0, bitmap.height - 1)
        val safeRight = (box.right - 1).coerceIn(safeLeft, bitmap.width - 1)
        val safeBottom = (box.bottom - 1).coerceIn(safeTop, bitmap.height - 1)

        // Sample top-left corner for background and center for foreground contrast
        val bgPixel = bitmap.getPixel(safeLeft, safeTop)
        val centerX = (safeLeft + safeRight) / 2
        val centerY = (safeTop + safeBottom) / 2
        val centerPixel = bitmap.getPixel(centerX, centerY)

        val bgLuma = luminance(bgPixel)
        val fgPixel = if (abs(bgLuma - luminance(centerPixel)) > 40) {
            centerPixel
        } else if (bgLuma > 128) {
            Color.parseColor("#1A1A1A")
        } else {
            Color.WHITE
        }

        return toHexColor(bgPixel) to toHexColor(fgPixel)
    }

    private fun luminance(color: Int): Double {
        return 0.299 * Color.red(color) + 0.587 * Color.green(color) + 0.114 * Color.blue(color)
    }

    private fun toHexColor(color: Int): String {
        return String.format("#%06X", 0xFFFFFF and color)
    }

    private fun detectDirection(text: String): String {
        for (ch in text) {
            val dir = Character.getDirectionality(ch)
            if (dir == Character.DIRECTIONALITY_RIGHT_TO_LEFT ||
                dir == Character.DIRECTIONALITY_RIGHT_TO_LEFT_ARABIC
            ) {
                return "RTL"
            }
        }
        return "LTR"
    }

    fun stop() {
        virtualDisplay?.release()
        virtualDisplay = null
        imageReader?.close()
        imageReader = null
        mediaProjection?.stop()
        mediaProjection = null
        previousFrameSample = null
    }
}
