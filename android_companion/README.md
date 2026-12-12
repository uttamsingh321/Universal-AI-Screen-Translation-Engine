# Universal Android Translation Companion App

Zero-code Android Companion App implementing **Step 3** of `apk_web_reading_plan.md`. Reads visible UI text from any installed `.apk` without modifying or rebuilding the target APK, sends unified payloads to the Core Translation Engine (`POST /api/v1/translate/elements`), and renders a transparent click-through translation overlay.

## Architecture

1. **Layer A (`UniversalAccessibilityService.kt`)**:
   - Traverses `AccessibilityNodeInfo` (`TextView`, `Button`, `EditText` hints, `RecyclerView`, tabs) with `getBoundsInScreen()`.
   - Listens to `TYPE_WINDOW_CONTENT_CHANGED`, `TYPE_VIEW_SCROLLED`, and `TYPE_WINDOW_STATE_CHANGED` (with 140ms debounce).
   - Automatically triggers Layer B fallback when `AccessibilityNodeInfo` returns empty text (custom-drawn views, `WebView`, charts, `SurfaceView`).
2. **Layer B (`MediaProjectionVisualReader.kt`)**:
   - Uses `MediaProjection` + `ImageReader` (`RGBA_8888`) with downsampled 32x32 pixel frame-diffing to skip unchanged frames.
   - Runs on-device ML Kit Text Recognition (`com.google.mlkit:text-recognition`) on changed frames and samples `bgColor` / `textColor` per bounding box.
3. **Overlay Renderer (`ClickThroughOverlayService.kt`)**:
   - Draws a transparent `TYPE_APPLICATION_OVERLAY` window with `FLAG_NOT_TOUCHABLE | FLAG_NOT_FOCUSABLE` so all taps, swipes, and typing pass through to the underlying APK.
   - Masks source text using `bgColor` and draws translated text at `bounds` with RTL/LTR `StaticLayout` support.
4. **Core Engine Client (`CoreEngineClient.kt`)**:
   - Zero-bloat `HttpURLConnection` + `org.json` client posting `UnifiedElementsRequest` to `POST /api/v1/translate/elements` and parsing `UnifiedElementsResponse`.

## Prerequisites

- Android SDK 34 (API 34) & JDK 17
- Gradle 8.x (or Android Studio Hedgehog / Iguana+)
- Running Core Translation Engine (default `http://10.0.2.2:8000` for Android Emulator, or your host LAN IP for physical devices)

## Build & Install

```bash
cd android_companion
gradle assembleDebug
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

*(If using a physical device over USB, forward the Core Engine port so `http://127.0.0.1:8000` works directly on-device:)*

```bash
adb reverse tcp:8000 tcp:8000
```

## ADB Permission & Service Setup

You can grant permissions via the app UI (`MainActivity`) or directly via ADB:

```bash
# 1. Grant Draw Over Other Apps permission
adb shell appops set com.universal.translator SYSTEM_ALERT_WINDOW allow

# 2. Enable UniversalAccessibilityService (Layer A)
adb shell settings put secure enabled_accessibility_services com.universal.translator/com.universal.translator.UniversalAccessibilityService
adb shell settings put secure accessibility_enabled 1

# 3. Launch the Companion App to start Overlay + MediaProjection (Layer B)
adb shell am start -n com.universal.translator/.MainActivity
```
