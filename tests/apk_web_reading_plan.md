# Plan: How the Engine Reads Android APKs & Web Dashboards

This focused plan explains **how the Universal Translation Engine reads every visible element** on both your **Android APKs** and **Web Dashboards**, without requiring you to rebuild your existing software.

---

## 1. The Core Reading Pipeline (Same for Both)

Whether the text comes from an Android APK or a Web Dashboard, the reading pipeline follows 5 steps:

```mermaid
flowchart LR
    A["1. Capture / Read\n(UI Tree + Visual Frame)"] --> B["2. Delta Filter\n(Only Changed Regions)"]
    B --> C["3. Normalize & Mask PII\n(Dates, IDs, Secrets)"]
    C --> D["4. Glossary & Central TM\n(Instant Reuse)"]
    D -->|Cache Miss| E["5. AI Translate\n+ Render Overlay"]
    D -->|Cache Hit| E
```

---

## 2. How It Reads Android APKs (Zero-Code Companion App)

To read **any installed `.apk`** without modifying or rebuilding it, the **Universal Android Translation Companion App** uses a **two-layer hybrid reader**:

### Layer A: Fast UI Tree Reading (`AccessibilityService`)
- **How it reads:** Android's `AccessibilityService` inspects the live screen's view hierarchy (`AccessibilityNodeInfo`).
- **What it extracts:** Exact text strings (`TextView`, `Button`, `EditText` hints, `RecyclerView` rows, tabs, menus) and their exact pixel coordinates (`getBoundsInScreen()`).
- **Why use it first:** 100% accurate text (no OCR typos) and near-zero CPU/battery cost.

### Layer B: "Google Lens" Visual Reading (`MediaProjection` + OCR)
- **When it triggers:** Whenever an APK uses custom-drawn screens, WebViews, charts, scanned PDFs, or images where `AccessibilityNodeInfo` returns empty text.
- **How it reads:**
  1. Captures the screen frame via Android's `MediaProjection` API.
  2. Runs **frame-diffing** against the previous frame so only newly changed screen areas are processed.
  3. Runs fast **OCR** on the changed regions to extract text, bounding boxes, font size, and background color.

### How It Detects Changes & Renders Overlays on APKs
- **Change Detection:** Listens to `TYPE_WINDOW_CONTENT_CHANGED`, `TYPE_VIEW_SCROLLED`, and `TYPE_WINDOW_STATE_CHANGED` events, plus periodic frame-diffing for animations/charts.
- **Overlay Rendering:** Draws a transparent, click-through `TYPE_APPLICATION_OVERLAY` layer above the APK, masking the source text with its sampled background color and drawing the translated text at the exact bounding box.
- **Touch Passthrough:** Overlay flags (`FLAG_NOT_TOUCHABLE | FLAG_NOT_FOCUSABLE`) ensure all taps, swipes, and typing go straight through to your APK.

---

## 3. How It Reads Web Dashboards (Browser Extension or 1-Line Script)

For your **Web Dashboards** (React, Angular, Vue, Next.js, or plain HTML), the reader also uses a **two-layer hybrid approach**:

### Layer A: Live DOM Reading (`TreeWalker` + `MutationObserver`)
- **How it reads:**
  - Uses `document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)` to find every visible text node on the page.
  - Also reads UI attributes: `placeholder`, `aria-label`, `title`, and `<input type="button|submit">` values.
  - Skips hidden elements (`display: none`, `visibility: hidden`, zero-size boxes) and `<script>`/`<style>` tags.
- **What it extracts:** Exact text + `getBoundingClientRect()` coordinates + element context (e.g., table header, button, sidebar).

### Layer B: Visual Reading for Charts, Canvas & Images
- **When it triggers:** Dashboards often have `<canvas>` charts, `<svg>` diagrams, embedded PDFs, or images.
- **How it reads:** Captures the `<canvas>`/`<img>` region as an image bitmap and sends only that region to the OCR engine.

### How It Detects Changes & Renders on Web Dashboards
- **Change Detection:**
  - `MutationObserver` watches for newly added/updated DOM nodes (e.g., live KPI updates, modals, dropdowns, table pagination).
  - `IntersectionObserver` + `scroll` listener translates off-screen dashboard sections only when the user scrolls them into view.
- **Rendering:**
  - **DOM text:** Can update text cleanly in-place (preserving CSS styling and responsiveness) or show a synchronized overlay.
  - **Canvas/Image text:** Renders a crisp, positioned overlay layer aligned to the chart/image bounding box.

---

## 4. Unified Data Contract (What Both Readers Send)

Both the Android APK reader and the Web Dashboard reader send the exact same JSON/gRPC payload to the Core Translation Engine:

```json
{
  "appId": "erp-mobile-apk",
  "localeTarget": "hi-IN",
  "elements": [
    {
      "id": "btn_view_doc",
      "text": "View Document",
      "bounds": { "x": 120, "y": 440, "w": 180, "h": 42 },
      "source": "accessibility",
      "bgColor": "#FFFFFF",
      "textColor": "#1A1A1A"
    }
  ]
}
```

Because both send the same format to the **same Core Engine**, `"View Document"` translated once on your Web Dashboard is immediately reused by your Android APK.

---

## 5. Focused 4-Step Execution Plan

1. **Step 1 – Core Translation API & Central TM/Glossary**
   - Stand up the Core Engine endpoint accepting normalized `elements[]`, checking **Enterprise Glossary** + **Central TM**, and translating misses via AI.
2. **Step 2 – Web Dashboard Reader**
   - Build the Browser Extension / 1-line `<script>` with `TreeWalker`, `MutationObserver`, and `<canvas>` OCR fallback.
3. **Step 3 – Android APK Reader**
   - Build the Android Companion App with `AccessibilityService` + `MediaProjection` frame-diff/OCR + click-through `TYPE_APPLICATION_OVERLAY`.
4. **Step 4 – Cross-App Verification**
   - Test both on your live Web Dashboards and APKs to verify shared TM reuse, scroll/popup responsiveness, and glossary accuracy.
