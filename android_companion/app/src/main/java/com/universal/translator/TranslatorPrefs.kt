package com.universal.translator

import android.content.Context

class TranslatorPrefs(context: Context) {
    private val prefs = context.getSharedPreferences("universal_translator_prefs", Context.MODE_PRIVATE)

    var engineBaseUrl: String
        get() = prefs.getString(KEY_ENGINE_URL, CoreEngineClient.DEFAULT_BASE_URL)
            ?: CoreEngineClient.DEFAULT_BASE_URL
        set(value) {
            prefs.edit().putString(KEY_ENGINE_URL, value.trim()).apply()
        }

    var targetLocale: String
        get() = prefs.getString(KEY_TARGET_LOCALE, "hi-IN") ?: "hi-IN"
        set(value) {
            prefs.edit().putString(KEY_TARGET_LOCALE, value.trim()).apply()
        }

    companion object {
        private const val KEY_ENGINE_URL = "engine_base_url"
        private const val KEY_TARGET_LOCALE = "target_locale"
    }
}
