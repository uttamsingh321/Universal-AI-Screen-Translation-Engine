package com.universal.translator

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Bundle
import android.provider.Settings
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.core.content.ContextCompat

/**
 * Lightweight setup Activity for the Universal Android Translation Companion App.
 * Allows configuring the Core Engine URL / target locale and granting Overlay,
 * AccessibilityService, and MediaProjection permissions.
 */
class MainActivity : Activity() {

    companion object {
        private const val REQUEST_OVERLAY_PERMISSION = 2001
        private const val REQUEST_MEDIA_PROJECTION = 2002
    }

    private lateinit var prefs: TranslatorPrefs
    private lateinit var engineUrlInput: EditText
    private lateinit var localeInput: EditText
    private lateinit var statusView: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = TranslatorPrefs(this)

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(48, 48, 48, 48)
        }

        val title = TextView(this).apply {
            text = getString(R.string.app_name)
            textSize = 20f
        }
        root.addView(title)

        statusView = TextView(this).apply {
            setPadding(0, 16, 0, 24)
        }
        root.addView(statusView)

        root.addView(TextView(this).apply { text = "Core Engine Base URL" })
        engineUrlInput = EditText(this).apply {
            setText(prefs.engineBaseUrl)
            hint = CoreEngineClient.DEFAULT_BASE_URL
        }
        root.addView(engineUrlInput)

        root.addView(TextView(this).apply {
            text = "Target Locale (e.g., hi-IN, es-ES, ar-SA)"
            setPadding(0, 16, 0, 0)
        })
        localeInput = EditText(this).apply {
            setText(prefs.targetLocale)
            hint = "hi-IN"
        }
        root.addView(localeInput)

        root.addView(Button(this).apply {
            text = "1. Save Engine Config"
            setOnClickListener {
                prefs.engineBaseUrl = engineUrlInput.text.toString()
                prefs.targetLocale = localeInput.text.toString()
                Toast.makeText(this@MainActivity, "Configuration saved", Toast.LENGTH_SHORT).show()
                refreshStatus()
            }
        })

        root.addView(Button(this).apply {
            text = "2. Grant Draw Over Apps Permission"
            setOnClickListener { requestOverlayPermission() }
        })

        root.addView(Button(this).apply {
            text = "3. Enable Accessibility Service (Layer A)"
            setOnClickListener {
                startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
            }
        })

        root.addView(Button(this).apply {
            text = "4. Start Overlay + Visual OCR (Layer B)"
            setOnClickListener { startOverlayAndProjection() }
        })

        root.addView(Button(this).apply {
            text = "Stop Overlay Service"
            setOnClickListener {
                val stopIntent = Intent(this@MainActivity, ClickThroughOverlayService::class.java).apply {
                    action = ClickThroughOverlayService.ACTION_STOP_SERVICE
                }
                startService(stopIntent)
            }
        })

        setContentView(ScrollView(this).apply { addView(root) })
        refreshStatus()
    }

    override fun onResume() {
        super.onResume()
        refreshStatus()
    }

    private fun refreshStatus() {
        val overlayGranted = Settings.canDrawOverlays(this)
        statusView.text = buildString {
            append("Overlay Permission: ${if (overlayGranted) "GRANTED" else "MISSING"}\n")
            append("Target Locale: ${prefs.targetLocale}\n")
            append("Engine: ${prefs.engineBaseUrl}")
        }
    }

    private fun requestOverlayPermission() {
        if (Settings.canDrawOverlays(this)) {
            Toast.makeText(this, "Overlay permission already granted", Toast.LENGTH_SHORT).show()
            return
        }
        val intent = Intent(
            Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
            Uri.parse("package:$packageName")
        )
        @Suppress("DEPRECATION")
        startActivityForResult(intent, REQUEST_OVERLAY_PERMISSION)
    }

    private fun startOverlayAndProjection() {
        if (!Settings.canDrawOverlays(this)) {
            requestOverlayPermission()
            return
        }
        prefs.engineBaseUrl = engineUrlInput.text.toString()
        prefs.targetLocale = localeInput.text.toString()

        val projectionManager =
            getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        @Suppress("DEPRECATION")
        startActivityForResult(
            projectionManager.createScreenCaptureIntent(),
            REQUEST_MEDIA_PROJECTION
        )
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == REQUEST_OVERLAY_PERMISSION) {
            refreshStatus()
        } else if (requestCode == REQUEST_MEDIA_PROJECTION) {
            if (resultCode == RESULT_OK && data != null) {
                val serviceIntent = Intent(this, ClickThroughOverlayService::class.java).apply {
                    action = ClickThroughOverlayService.ACTION_START_PROJECTION
                    putExtra(ClickThroughOverlayService.EXTRA_RESULT_CODE, resultCode)
                    putExtra(ClickThroughOverlayService.EXTRA_RESULT_DATA, data)
                }
                ContextCompat.startForegroundService(this, serviceIntent)
                Toast.makeText(this, "Overlay & Layer B Visual Reader started", Toast.LENGTH_SHORT).show()
            } else {
                // Start Layer A overlay even if MediaProjection was declined
                val serviceIntent = Intent(this, ClickThroughOverlayService::class.java).apply {
                    action = ClickThroughOverlayService.ACTION_START_OVERLAY
                }
                ContextCompat.startForegroundService(this, serviceIntent)
                Toast.makeText(this, "Overlay started (Layer A only)", Toast.LENGTH_SHORT).show()
            }
        }
    }
}
