"""Adapter registry and platform adapter selection for Module 15."""

from __future__ import annotations

from typing import Dict

from shared_contracts import PlatformAdapter, TextBlock, WindowContext


class FallbackVisualAdapter(PlatformAdapter):
    """Graceful fallback visual adapter when visual_agent is not yet loaded."""

    @property
    def adapter_name(self) -> str:
        return "universal_visual"

    def supports_window(self, window: WindowContext) -> bool:
        return True

    def extract_blocks(
        self, window: WindowContext, frame_bytes: bytes | None = None
    ) -> list[TextBlock]:
        return []


class AdapterRegistry:
    """Registry for PlatformAdapter instances with fallback to universal_visual."""

    FALLBACK_ADAPTER_NAME = "universal_visual"

    def __init__(self) -> None:
        self._adapters: Dict[str, PlatformAdapter] = {}

    def register(self, adapter: PlatformAdapter) -> None:
        """Register or replace a PlatformAdapter by its adapter_name."""
        if not isinstance(adapter, PlatformAdapter):
            raise TypeError("adapter must be an instance of PlatformAdapter")
        self._adapters[adapter.adapter_name] = adapter

    def unregister(self, adapter_name: str) -> bool:
        """Remove an adapter by name. Returns True if removed."""
        return self._adapters.pop(adapter_name, None) is not None

    def get(self, adapter_name: str) -> PlatformAdapter | None:
        """Return a registered adapter by name, or None."""
        return self._adapters.get(adapter_name)

    def list_adapters(self) -> list[str]:
        """Return registered adapter names."""
        return list(self._adapters.keys())

    def select_adapter(self, window: WindowContext) -> PlatformAdapter:
        """Select the best PlatformAdapter for the given WindowContext.

        Specialized accelerators (non-universal_visual) are checked first when
        window.adapter_type != "visual" or when they explicitly support the window.
        Falls back to `universal_visual` if no specialized adapter matches.
        """
        # Prefer an adapter matching window.adapter_type if non-visual
        if window.adapter_type != "visual":
            for name, adapter in self._adapters.items():
                if name == self.FALLBACK_ADAPTER_NAME:
                    continue
                if window.adapter_type in name.lower() and adapter.supports_window(window):
                    return adapter

        # Otherwise check any specialized adapter that supports this window
        for name, adapter in self._adapters.items():
            if name == self.FALLBACK_ADAPTER_NAME:
                continue
            if adapter.supports_window(window):
                return adapter

        # Fall back to universal_visual
        fallback = self._adapters.get(self.FALLBACK_ADAPTER_NAME)
        if fallback is not None:
            return fallback

        raise LookupError(
            f"No suitable adapter found for window '{window.window_id}' "
            f"and '{self.FALLBACK_ADAPTER_NAME}' is not registered."
        )

    def extract_blocks(
        self, window: WindowContext, frame_bytes: bytes | None = None
    ) -> list[TextBlock]:
        """Select the right adapter for the window and extract TextBlocks."""
        adapter = self.select_adapter(window)
        return adapter.extract_blocks(window, frame_bytes)


def create_default_registry() -> AdapterRegistry:
    """Create an AdapterRegistry pre-populated with visual_agent adapters if available."""
    registry = AdapterRegistry()
    try:
        from visual_agent import (  # type: ignore
            DOMAcceleratorAdapter,
            OSAccessibilityAdapter,
            UniversalVisualAdapter,
        )

        registry.register(UniversalVisualAdapter())
        registry.register(DOMAcceleratorAdapter())
        registry.register(OSAccessibilityAdapter())
    except Exception:
        try:
            from visual_agent.visual_adapter import UniversalVisualAdapter  # type: ignore

            registry.register(UniversalVisualAdapter())
        except Exception:
            registry.register(FallbackVisualAdapter())
    return registry
