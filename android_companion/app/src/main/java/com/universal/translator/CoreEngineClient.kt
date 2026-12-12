package com.universal.translator

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL

data class ElementBounds(
    val x: Int,
    val y: Int,
    val w: Int,
    val h: Int
)

data class UnifiedElement(
    val id: String,
    val text: String,
    val bounds: ElementBounds,
    val source: String = "accessibility",
    val bgColor: String = "#FFFFFF",
    val textColor: String = "#1A1A1A",
    val direction: String = "LTR",
    val fontSize: Int = 14
)

data class UnifiedElementsRequest(
    val appId: String,
    val localeTarget: String,
    val sourceLocale: String = "en",
    val elements: List<UnifiedElement>
)

data class UnifiedTranslatedElement(
    val id: String,
    val sourceText: String,
    val translatedText: String,
    val bounds: ElementBounds,
    val source: String,
    val bgColor: String,
    val textColor: String,
    val direction: String,
    val sourceTier: String,
    val glossaryApplied: Boolean,
    val piiMasked: Boolean,
    val latencyMs: Double
)

data class UnifiedElementsResponse(
    val appId: String,
    val localeTarget: String,
    val normalizedLang: String,
    val elements: List<UnifiedTranslatedElement>,
    val totalLatencyMs: Double,
    val cacheHits: Int,
    val aiCalls: Int
)

/**
 * Lightweight HTTP client communicating with the Core Translation Engine's
 * unified endpoint: POST /api/v1/translate/elements.
 */
class CoreEngineClient(
    private val baseUrl: String = DEFAULT_BASE_URL,
    private val connectTimeoutMs: Int = 4000,
    private val readTimeoutMs: Int = 8000
) {
    companion object {
        // 10.0.2.2 routes from Android Emulator to the host machine's localhost.
        const val DEFAULT_BASE_URL = "http://10.0.2.2:8000"
        const val ENDPOINT_PATH = "/api/v1/translate/elements"
    }

    suspend fun translateElements(
        request: UnifiedElementsRequest
    ): Result<UnifiedElementsResponse> = withContext(Dispatchers.IO) {
        if (request.elements.isEmpty()) {
            return@withContext Result.success(
                UnifiedElementsResponse(
                    appId = request.appId,
                    localeTarget = request.localeTarget,
                    normalizedLang = request.localeTarget.substringBefore("-").lowercase(),
                    elements = emptyList(),
                    totalLatencyMs = 0.0,
                    cacheHits = 0,
                    aiCalls = 0
                )
            )
        }

        var connection: HttpURLConnection? = null
        try {
            val endpoint = baseUrl.trimEnd('/') + ENDPOINT_PATH
            val url = URL(endpoint)
            connection = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = connectTimeoutMs
                readTimeout = readTimeoutMs
                doOutput = true
                setRequestProperty("Content-Type", "application/json; charset=UTF-8")
                setRequestProperty("Accept", "application/json")
            }

            val payload = buildPayloadJson(request).toString()
            OutputStreamWriter(connection.outputStream, Charsets.UTF_8).use { writer ->
                writer.write(payload)
                writer.flush()
            }

            val statusCode = connection.responseCode
            val stream = if (statusCode in 200..299) {
                connection.inputStream
            } else {
                connection.errorStream ?: connection.inputStream
            }

            val responseBody = BufferedReader(InputStreamReader(stream, Charsets.UTF_8)).use {
                it.readText()
            }

            if (statusCode !in 200..299) {
                return@withContext Result.failure(
                    IllegalStateException("Core Engine HTTP $statusCode: $responseBody")
                )
            }

            Result.success(parseResponseJson(responseBody))
        } catch (e: Exception) {
            Result.failure(e)
        } finally {
            connection?.disconnect()
        }
    }

    internal fun buildPayloadJson(request: UnifiedElementsRequest): JSONObject {
        val elementsArray = JSONArray()
        for (el in request.elements) {
            val boundsJson = JSONObject().apply {
                put("x", el.bounds.x)
                put("y", el.bounds.y)
                put("w", el.bounds.w)
                put("h", el.bounds.h)
            }
            val elementJson = JSONObject().apply {
                put("id", el.id)
                put("text", el.text)
                put("bounds", boundsJson)
                put("source", el.source)
                put("bgColor", el.bgColor)
                put("textColor", el.textColor)
                put("direction", el.direction)
                put("fontSize", el.fontSize)
            }
            elementsArray.put(elementJson)
        }

        return JSONObject().apply {
            put("appId", request.appId)
            put("localeTarget", request.localeTarget)
            put("sourceLocale", request.sourceLocale)
            put("elements", elementsArray)
        }
    }

    internal fun parseResponseJson(jsonStr: String): UnifiedElementsResponse {
        val root = JSONObject(jsonStr)
        val rawElements = root.optJSONArray("elements") ?: JSONArray()
        val parsedElements = ArrayList<UnifiedTranslatedElement>(rawElements.length())

        for (i in 0 until rawElements.length()) {
            val item = rawElements.getJSONObject(i)
            val boundsObj = item.getJSONObject("bounds")
            parsedElements.add(
                UnifiedTranslatedElement(
                    id = item.getString("id"),
                    sourceText = item.optString("sourceText", ""),
                    translatedText = item.optString("translatedText", ""),
                    bounds = ElementBounds(
                        x = boundsObj.getInt("x"),
                        y = boundsObj.getInt("y"),
                        w = boundsObj.getInt("w"),
                        h = boundsObj.getInt("h")
                    ),
                    source = item.optString("source", "accessibility"),
                    bgColor = item.optString("bgColor", "#FFFFFF"),
                    textColor = item.optString("textColor", "#1A1A1A"),
                    direction = item.optString("direction", "LTR"),
                    sourceTier = item.optString("sourceTier", "AI"),
                    glossaryApplied = item.optBoolean("glossaryApplied", false),
                    piiMasked = item.optBoolean("piiMasked", false),
                    latencyMs = item.optDouble("latencyMs", 0.0)
                )
            )
        }

        return UnifiedElementsResponse(
            appId = root.optString("appId", ""),
            localeTarget = root.optString("localeTarget", ""),
            normalizedLang = root.optString("normalizedLang", ""),
            elements = parsedElements,
            totalLatencyMs = root.optDouble("totalLatencyMs", 0.0),
            cacheHits = root.optInt("cacheHits", 0),
            aiCalls = root.optInt("aiCalls", 0)
        )
    }
}
