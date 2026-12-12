"""Local dictionary & NMT fallback lookup (CC-CEDICT JSONL) for translation_core."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

_WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_DICT_CANDIDATES = (
    _WORKSPACE_ROOT / "en_zh_dictionary.jsonl",
    _WORKSPACE_ROOT / "data" / "dictionary" / "en_zh_dictionary.jsonl",
)

_PAREN_RE = re.compile(r"\([^)]*\)")
_PREFIX_NOISE_RE = re.compile(r"^(?:to\s+|a\s+|an\s+|the\s+|lit\.\s*|fig\.\s*)+", re.IGNORECASE)


def _normalize_en(text: str) -> str:
    cleaned = _PAREN_RE.sub(" ", text).strip()
    cleaned = _PREFIX_NOISE_RE.sub("", cleaned).strip()
    return re.sub(r"\s+", " ", cleaned).lower()


class LocalDictionaryLookup:
    """Lazy-loaded local dictionary cache (Glossary -> TM -> Local Dict/NMT -> AI)."""

    def __init__(self, dict_path: Path | str | None = None) -> None:
        self._dict_path = Path(dict_path) if dict_path else self._find_default_path()
        self._lock = threading.RLock()
        self._loaded = False
        self._en_zh: dict[str, tuple[str, str]] = {}

    @staticmethod
    def _find_default_path() -> Path | None:
        for candidate in _DEFAULT_DICT_CANDIDATES:
            if candidate.exists():
                return candidate
        return None

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            if self._dict_path and self._dict_path.exists():
                with self._dict_path.open("r", encoding="utf-8") as fh:
                    for line in fh:
                        if not line.strip():
                            continue
                        row = json.loads(line)
                        zh_cn = str(row.get("zh_cn", "")).strip()
                        zh_tw = str(row.get("zh_tw", zh_cn)).strip()
                        if not zh_cn:
                            continue
                        for gloss in row.get("en", []):
                            norm = _normalize_en(str(gloss))
                            if norm and norm not in self._en_zh:
                                self._en_zh[norm] = (zh_cn, zh_tw)
            self._loaded = True

    def lookup(self, text: str, target_lang: str) -> str | None:
        """Return a local dictionary translation if available, else None."""
        norm_lang = target_lang.strip().lower().replace("_", "-")
        if not norm_lang.startswith("zh"):
            return None
        norm_text = _normalize_en(text)
        if not norm_text:
            return None
        self._ensure_loaded()
        hit = self._en_zh.get(norm_text)
        if hit is None:
            return None
        is_tw = any(tag in norm_lang for tag in ("tw", "hk", "mo", "hant"))
        return hit[1] if is_tw else hit[0]
