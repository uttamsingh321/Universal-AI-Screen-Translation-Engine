"""Local dictionary & compositional NMT fallback lookup (CC-CEDICT JSONL) for translation_core."""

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
_PLACEHOLDER_SPLIT_RE = re.compile(r"(\{\{(?:PII|GLOSS)_\d+\}\})")
_TOKEN_RE = re.compile(r"[A-Za-z0-9']+")


def _normalize_en(text: str) -> str:
    cleaned = _PAREN_RE.sub(" ", text).strip()
    cleaned = _PREFIX_NOISE_RE.sub("", cleaned).strip()
    return re.sub(r"\s+", " ", cleaned).lower()


class LocalDictionaryLookup:
    """Lazy-loaded local dictionary cache with compositional n-gram fallback."""

    def __init__(self, dict_path: Path | str | None = None) -> None:
        self._dict_path = Path(dict_path) if dict_path else self._find_default_path()
        self._lock = threading.RLock()
        self._loaded = False
        # norm_en -> (zh_cn, zh_tw, score)
        self._en_zh: dict[str, tuple[str, str, float]] = {}

    @staticmethod
    def _find_default_path() -> Path | None:
        for candidate in _DEFAULT_DICT_CANDIDATES:
            if candidate.exists():
                return candidate
        return None

    @staticmethod
    def _score_gloss(raw_gloss: str, zh: str) -> float:
        score = 10.0
        if "(" in raw_gloss or "[" in raw_gloss:
            score -= 2.0
        if "variant of" in raw_gloss.lower() or "see " in raw_gloss.lower():
            score -= 5.0
        if 1 <= len(zh) <= 4:
            score += 2.0
        elif len(zh) > 8:
            score -= 0.2 * (len(zh) - 8)
        return score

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
                            raw_g = str(gloss)
                            norm = _normalize_en(raw_g)
                            if not norm:
                                continue
                            sc = self._score_gloss(raw_g, zh_cn)
                            prev = self._en_zh.get(norm)
                            if prev is None or sc > prev[2]:
                                self._en_zh[norm] = (zh_cn, zh_tw, sc)
            self._loaded = True

    def lookup(self, text: str, target_lang: str) -> str | None:
        """Return an exact or compositional local dictionary translation, or None."""
        norm_lang = target_lang.strip().lower().replace("_", "-")
        if not norm_lang.startswith("zh"):
            return None
        is_tw = any(tag in norm_lang for tag in ("tw", "hk", "mo", "hant"))
        idx = 1 if is_tw else 0

        self._ensure_loaded()
        norm_text = _normalize_en(text)
        if not norm_text:
            return None

        # 1. Exact phrase match
        exact = self._en_zh.get(norm_text)
        if exact is not None:
            return exact[idx]

        # 2. Compositional longest n-gram match (preserving {{PII_n}} / {{GLOSS_n}})
        segments = _PLACEHOLDER_SPLIT_RE.split(text)
        out_segments: list[str] = []
        any_matched = False

        for seg in segments:
            if not seg:
                continue
            if _PLACEHOLDER_SPLIT_RE.fullmatch(seg):
                out_segments.append(seg)
                continue
            tokens = [t.lower() for t in _TOKEN_RE.findall(seg)]
            if not tokens:
                continue
            parts: list[str] = []
            i = 0
            while i < len(tokens):
                found: str | None = None
                step = 1
                for span in range(min(3, len(tokens) - i), 0, -1):
                    ngram = " ".join(tokens[i : i + span])
                    hit = self._en_zh.get(ngram)
                    if hit is not None:
                        found = hit[idx]
                        step = span
                        any_matched = True
                        break
                parts.append(found if found is not None else tokens[i])
                i += step
            out_segments.append("".join(parts))

        if not any_matched:
            return None
        return " ".join(out_segments)
