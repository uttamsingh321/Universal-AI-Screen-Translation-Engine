"""Deterministic PII Redactor for masking sensitive data before AI/TM calls."""

from __future__ import annotations

import re


class PIIRedactor:
    """Masks emails, phones, SSNs, credit cards, API tokens/keys, and numeric IDs."""

    # Ordered from most specific to least specific to prevent partial overlaps.
    _PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
        (
            "api_token",
            re.compile(
                r"(?:"
                r"Bearer\s+[A-Za-z0-9._\-]{16,}"
                r"|sk-[A-Za-z0-9_\-]{12,}"
                r"|pk_(?:live|test)_[A-Za-z0-9]{12,}"
                r"|ghp_[A-Za-z0-9]{16,}"
                r"|AKIA[0-9A-Z]{16}"
                r"|(?:api[_-]?key|secret|token)\s*[=:]\s*[A-Za-z0-9._\-]{8,}"
                r")",
                re.IGNORECASE,
            ),
        ),
        (
            "email",
            re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
        ),
        (
            "ssn",
            re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        ),
        (
            "credit_card",
            re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b"),
        ),
        (
            "numeric_id",
            re.compile(r"\b[A-Z]{2,6}[-_]\d{3,}(?:[-_]\d+)*\b"),
        ),
        (
            "phone",
            re.compile(
                r"(?<!\w)(?:\+\d{1,3}[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]?\d{3}[-.\s]?\d{4}(?!\w)"
            ),
        ),
    )

    def mask(self, text: str) -> tuple[str, dict[str, str], bool]:
        """Mask PII in ``text`` with deterministic ``{{PII_n}}`` placeholders.

        Returns:
            (masked_text, mapping, had_pii) where mapping is ``{placeholder: original}``.
        """
        if not text:
            return text, {}, False

        spans: list[tuple[int, int, str]] = []
        for _, pattern in self._PATTERNS:
            for match in pattern.finditer(text):
                start, end = match.span()
                if not self._overlaps(start, end, spans):
                    spans.append((start, end, match.group(0)))

        if not spans:
            return text, {}, False

        spans.sort(key=lambda item: item[0])

        mapping: dict[str, str] = {}
        value_to_placeholder: dict[str, str] = {}
        parts: list[str] = []
        cursor = 0
        counter = 0

        for start, end, original in spans:
            parts.append(text[cursor:start])
            placeholder = value_to_placeholder.get(original)
            if placeholder is None:
                placeholder = f"{{{{PII_{counter}}}}}"
                counter += 1
                value_to_placeholder[original] = placeholder
                mapping[placeholder] = original
            parts.append(placeholder)
            cursor = end

        parts.append(text[cursor:])
        return "".join(parts), mapping, True

    def unmask(self, text: str, mapping: dict[str, str]) -> str:
        """Restore ``{{PII_n}}`` placeholders using ``mapping``."""
        if not text or not mapping:
            return text
        result = text
        for placeholder, original in mapping.items():
            result = result.replace(placeholder, original)
        return result

    @staticmethod
    def _overlaps(start: int, end: int, spans: list[tuple[int, int, str]]) -> bool:
        for s_start, s_end, _ in spans:
            if start < s_end and end > s_start:
                return True
        return False
