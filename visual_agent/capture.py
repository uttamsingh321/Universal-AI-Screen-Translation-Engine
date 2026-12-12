"""Screen capture utility with interactive Windows support and headless fallback."""

from __future__ import annotations

import io
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageGrab

from shared_contracts import WindowContext

try:
    import pyautogui  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    pyautogui = None

try:
    import pygetwindow as gw  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    gw = None


class ScreenCapturer:
    """Captures desktop or window frames, falling back safely to synthetic frames."""

    def __init__(
        self,
        default_width: int = 1280,
        default_height: int = 720,
        force_headless: bool = False,
    ) -> None:
        self.default_width = default_width
        self.default_height = default_height
        self.force_headless = force_headless

    def is_display_available(self) -> bool:
        """Return True if an interactive display can be grabbed."""
        if self.force_headless:
            return False
        try:
            ImageGrab.grab(bbox=(0, 0, 1, 1))
            return True
        except Exception:
            return False

    def _get_window_bbox(self, window: WindowContext) -> tuple[int, int, int, int] | None:
        """Look up a window's bounding box via pygetwindow if available."""
        if gw is None or not window.title:
            return None
        try:
            matches = gw.getWindowsWithTitle(window.title)
            if not matches:
                return None
            win = matches[0]
            if win.width > 0 and win.height > 0:
                return (win.left, win.top, win.left + win.width, win.top + win.height)
        except Exception:
            return None
        return None

    def capture_frame(self, window: WindowContext | None = None) -> Image.Image:
        """Capture the target window (or full screen), falling back to a synthetic frame."""
        if not self.force_headless:
            try:
                bbox = self._get_window_bbox(window) if window is not None else None
                if bbox is not None:
                    img = ImageGrab.grab(bbox=bbox)
                    return img.convert("RGB")
                img = ImageGrab.grab()
                return img.convert("RGB")
            except Exception:
                if pyautogui is not None:
                    try:
                        img = pyautogui.screenshot()
                        return img.convert("RGB")
                    except Exception:
                        pass

        return self.generate_synthetic_frame(window=window)

    def capture_bytes(
        self, window: WindowContext | None = None, fmt: str = "PNG"
    ) -> bytes:
        """Capture a frame and encode it as image bytes."""
        img = self.capture_frame(window=window)
        buf = io.BytesIO()
        img.save(buf, format=fmt)
        return buf.getvalue()

    def get_active_window(self) -> WindowContext:
        """Return the active desktop window context, or a synthetic headless context."""
        if not self.force_headless and gw is not None:
            try:
                active: Any = gw.getActiveWindow()
                if active is not None and getattr(active, "title", ""):
                    return WindowContext(
                        window_id=f"win_{abs(hash(active.title)) % 100000}",
                        app_name=active.title.split(" - ")[-1][:40],
                        process_name="desktop.exe",
                        title=active.title,
                        dpi_scale=1.0,
                        adapter_type="visual",
                    )
            except Exception:
                pass

        return WindowContext(
            window_id="win_headless_1",
            app_name="SyntheticDashboard",
            process_name="synthetic_app.exe",
            title="Synthetic Dashboard - Headless",
            dpi_scale=1.0,
            adapter_type="visual",
        )

    def generate_synthetic_frame(
        self,
        window: WindowContext | None = None,
        show_popup: bool = False,
    ) -> Image.Image:
        """Generate a deterministic synthetic UI dashboard frame for headless/test use."""
        w, h = self.default_width, self.default_height
        img = Image.new("RGB", (w, h), color=(244, 246, 250))
        draw = ImageDraw.Draw(img)
        font = ImageFont.load_default()

        # Top header bar
        draw.rectangle([0, 0, w, 56], fill=(24, 34, 56))
        title = window.title if window else "Universal AI Screen Translation"
        draw.text((24, 20), title, fill=(255, 255, 255), font=font)

        # Left sidebar
        draw.rectangle([0, 56, 220, h], fill=(35, 48, 74))
        for idx, item in enumerate(["Dashboard", "Analytics", "Translation Memory", "Settings"]):
            draw.text((24, 90 + idx * 42), item, fill=(215, 224, 240), font=font)

        # Main content cards
        draw.rectangle([250, 86, 720, 260], fill=(255, 255, 255), outline=(210, 216, 226))
        draw.text((274, 110), "Quarterly Revenue Summary", fill=(20, 24, 32), font=font)
        draw.text((274, 150), "Total Active Users: 48,920", fill=(55, 65, 81), font=font)

        draw.rectangle([750, 86, 1240, 260], fill=(255, 255, 255), outline=(210, 216, 226))
        draw.text((774, 110), "System Health Status", fill=(20, 24, 32), font=font)
        draw.text((774, 150), "All translation pipelines operational", fill=(22, 128, 60), font=font)

        if show_popup:
            px1, py1, px2, py2 = 420, 240, 860, 480
            draw.rectangle([px1 + 6, py1 + 6, px2 + 6, py2 + 6], fill=(180, 186, 196))
            draw.rectangle([px1, py1, px2, py2], fill=(255, 255, 255), outline=(37, 99, 235), width=2)
            draw.rectangle([px1, py1, px2, py1 + 44], fill=(37, 99, 235))
            draw.text((px1 + 20, py1 + 15), "Confirm Deployment", fill=(255, 255, 255), font=font)
            draw.text(
                (px1 + 20, py1 + 84),
                "Deploy translation policy v2.4 to production?",
                fill=(17, 24, 39),
                font=font,
            )
            draw.rectangle([px1 + 20, py2 - 58, px1 + 140, py2 - 20], fill=(37, 99, 235))
            draw.text((px1 + 52, py2 - 44), "Confirm", fill=(255, 255, 255), font=font)

        return img
