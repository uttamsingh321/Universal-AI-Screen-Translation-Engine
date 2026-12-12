"""Windows click-through transparent overlay window helper with headless fallback."""

from __future__ import annotations

import ctypes
import sys
from typing import Any, Sequence

from overlay_engine.renderer import build_overlay_commands
from shared_contracts import TranslatedBlock

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008


class ClickThroughOverlay:
    """Transparent, click-through Windows overlay using tkinter + Win32 extended styles.

    Automatically operates in clean no-op mode when ``headless=True`` or when no
    graphical display is available.
    """

    def __init__(
        self,
        width: int = 1920,
        height: int = 1080,
        x: int = 0,
        y: int = 0,
        headless: bool = False,
        transparent_color: str = "#00FF01",
    ) -> None:
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.x = int(x)
        self.y = int(y)
        self.headless = bool(headless)
        self.transparent_color = transparent_color

        self._root: Any = None
        self._canvas: Any = None
        self._active: bool = False
        self.last_commands: list[dict[str, Any]] = []

    @property
    def is_active(self) -> bool:
        """Return True if a live tkinter overlay window is active."""
        return self._active and not self.headless

    def start(self) -> bool:
        """Initialize the click-through overlay window; returns True if live GUI started."""
        if self.headless:
            self._active = False
            return False

        try:
            import tkinter as tk

            root = tk.Tk()
            root.overrideredirect(True)
            root.geometry(f"{self.width}x{self.height}+{self.x}+{self.y}")
            root.attributes("-topmost", True)
            root.configure(bg=self.transparent_color)
            if sys.platform == "win32":
                root.attributes("-transparentcolor", self.transparent_color)

            canvas = tk.Canvas(
                root,
                width=self.width,
                height=self.height,
                bg=self.transparent_color,
                highlightthickness=0,
            )
            canvas.pack(fill="both", expand=True)
            root.update_idletasks()

            if sys.platform == "win32":
                self._apply_win32_click_through(root.winfo_id())

            self._root = root
            self._canvas = canvas
            self._active = True
            return True
        except Exception:
            # Clean fallback to headless no-op mode when display/Tk is unavailable.
            self._root = None
            self._canvas = None
            self._active = False
            return False

    def _apply_win32_click_through(self, hwnd: int) -> None:
        """Apply WS_EX_LAYERED | WS_EX_TRANSPARENT to a Win32 window handle."""
        user32 = ctypes.windll.user32
        current_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        new_style = current_style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)

    def update_commands(self, commands: Sequence[dict[str, Any]]) -> None:
        """Render structured overlay commands onto the canvas (or record in headless mode)."""
        self.last_commands = [dict(cmd) for cmd in commands]
        if not self.is_active or self._canvas is None or self._root is None:
            return

        self._canvas.delete("all")
        for cmd in self.last_commands:
            x = int(cmd.get("x", 0))
            y = int(cmd.get("y", 0))
            w = int(cmd.get("width", 0))
            h = int(cmd.get("height", 0))
            bg_color = str(cmd.get("bg_color", "#FFFFFF"))
            text_color = str(cmd.get("text_color", "#111111"))
            text = str(cmd.get("text", ""))
            font_size = max(6, int(cmd.get("font_size", 12)))
            alignment = cmd.get("alignment", "left")

            self._canvas.create_rectangle(
                x, y, x + w, y + h, fill=bg_color, outline=bg_color
            )
            anchor = "ne" if alignment == "right" else "nw"
            text_x = (x + w - 2) if alignment == "right" else (x + 2)
            self._canvas.create_text(
                text_x,
                y + 2,
                text=text,
                fill=text_color,
                anchor=anchor,
                width=max(1, w - 4),
                font=("Segoe UI", font_size),
            )
        self._root.update_idletasks()
        self._root.update()

    def update_from_blocks(
        self, blocks: Sequence[TranslatedBlock], dpi_scale: float = 1.0
    ) -> list[dict[str, Any]]:
        """Build overlay commands from TranslatedBlocks and apply them."""
        commands = build_overlay_commands(blocks, dpi_scale=dpi_scale)
        self.update_commands(commands)
        return commands

    def clear(self) -> None:
        """Clear all rendered overlay items."""
        self.last_commands = []
        if self.is_active and self._canvas is not None and self._root is not None:
            self._canvas.delete("all")
            self._root.update_idletasks()

    def close(self) -> None:
        """Destroy the overlay window if active."""
        if self._root is not None:
            try:
                self._root.destroy()
            except Exception:
                pass
        self._root = None
        self._canvas = None
        self._active = False
