package com.universal.translator

import android.accessibilityservice.AccessibilityService
import android.graphics.Rect
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * Layer A (Fast UI Tree Reader):
 * Inspects the live AccessibilityNodeInfo hierarchy for TextView, Button, EditText hints,
 * RecyclerView items, and tabs, extracting exact screen bounds and triggering Layer B
 * MediaProjection OCR fallback when custom-drawn views/WebViews return empty text.
 */
class UniversalAccessibilityService : AccessibilityService() {

    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var debounceJob: Job? = null
    private lateinit var prefs: TranslatorPrefs

    override fun onServiceConnected() {
        super.onServiceConnected()
        prefs = TranslatorPrefs(this)
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event == null) return

        val eventType = event.eventType
        if (eventType != AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED &&
            eventType != AccessibilityEvent.TYPE_VIEW_SCROLLED &&
            eventType != AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED
        ) {
            return
        }

        val sourcePackage = event.packageName?.toString() ?: return
        // Ignore our own overlay/companion UI to prevent feedback loops
        if (sourcePackage == packageName || sourcePackage == "com.android.systemui") {
            return
        }

        debounceJob?.cancel()
        debounceJob = serviceScope.launch {
            delay(140L)
            processActiveWindow(sourcePackage)
        }
    }

    private suspend fun processActiveWindow(appId: String) {
        val root = rootInActiveWindow ?: return
        val extracted = ArrayList<UnifiedElement>()
        var hasVisualSurfaceWithoutText = false

        try {
            val state = TraversalState()
            traverseNodeTree(root, extracted, state)
            hasVisualSurfaceWithoutText = state.sawVisualSurface && extracted.isEmpty()
        } finally {
            @Suppress("DEPRECATION")
            root.recycle()
        }

        // Layer B Fallback: Trigger MediaProjection OCR when AccessibilityNodeInfo yields no text
        // (e.g., WebViews, Canvas charts, custom-drawn views, scanned PDFs, or games).
        if (extracted.isEmpty() || hasVisualSurfaceWithoutText) {
            ClickThroughOverlayService.triggerLayerBOcrFallback(appId)
            return
        }

        val client = CoreEngineClient(baseUrl = prefs.engineBaseUrl)
        val request = UnifiedElementsRequest(
            appId = appId,
            localeTarget = prefs.targetLocale,
            elements = extracted
        )

        client.translateElements(request).onSuccess { response ->
            ClickThroughOverlayService.updateTranslatedElements(response.elements)
        }
    }

    private fun traverseNodeTree(
        node: AccessibilityNodeInfo?,
        out: MutableList<UnifiedElement>,
        state: TraversalState
    ) {
        if (node == null || !node.isVisibleToUser) return

        val className = node.className?.toString() ?: ""
        if (isVisualSurfaceClass(className)) {
            state.sawVisualSurface = true
        }

        val extractedText = extractNodeText(node, className)
        if (!extractedText.isNullOrBlank()) {
            val rect = Rect()
            node.getBoundsInScreen(rect)
            if (rect.width() > 4 && rect.height() > 4) {
                val id = buildNodeId(node, className, rect, state.nextIndex++)
                val fontSize = (rect.height() * 0.45f).toInt().coerceIn(12, 32)
                out.add(
                    UnifiedElement(
                        id = id,
                        text = extractedText.trim(),
                        bounds = ElementBounds(
                            x = rect.left,
                            y = rect.top,
                            w = rect.width(),
                            h = rect.height()
                        ),
                        source = "accessibility",
                        bgColor = "#FFFFFF",
                        textColor = "#1A1A1A",
                        direction = detectDirection(extractedText),
                        fontSize = fontSize
                    )
                )
            }
        }

        val childCount = node.childCount
        for (i in 0 until childCount) {
            val child = node.getChild(i) ?: continue
            try {
                traverseNodeTree(child, out, state)
            } finally {
                @Suppress("DEPRECATION")
                child.recycle()
            }
        }
    }

    private fun extractNodeText(node: AccessibilityNodeInfo, className: String): String? {
        val text = node.text?.toString()?.trim()
        if (!text.isNullOrEmpty()) return text

        // EditText hints
        val hint = node.hintText?.toString()?.trim()
        if (!hint.isNullOrEmpty() && className.contains("EditText", ignoreCase = true)) {
            return hint
        }

        // Tabs, Buttons, ImageButtons, or RecyclerView items using contentDescription
        val desc = node.contentDescription?.toString()?.trim()
        if (!desc.isNullOrEmpty() && (node.isClickable || className.contains("Tab", ignoreCase = true))) {
            return desc
        }

        return null
    }

    private fun isVisualSurfaceClass(className: String): Boolean {
        return className.contains("WebView", ignoreCase = true) ||
            className.contains("SurfaceView", ignoreCase = true) ||
            className.contains("TextureView", ignoreCase = true) ||
            className.contains("Canvas", ignoreCase = true)
    }

    private fun buildNodeId(
        node: AccessibilityNodeInfo,
        className: String,
        rect: Rect,
        index: Int
    ): String {
        val viewId = node.viewIdResourceName
        if (!viewId.isNullOrBlank()) {
            return "${viewId}_$index"
        }
        val simpleClass = className.substringAfterLast('.').ifBlank { "Node" }
        return "${simpleClass}_${index}_${rect.left}_${rect.top}"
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

    override fun onInterrupt() {
        ClickThroughOverlayService.clearOverlay()
    }

    override fun onDestroy() {
        debounceJob?.cancel()
        serviceScope.cancel()
        super.onDestroy()
    }

    private class TraversalState {
        var nextIndex: Int = 0
        var sawVisualSurface: Boolean = false
    }
}
