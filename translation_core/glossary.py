"""Enterprise Glossary Enforcer with SQLite persistence."""

from __future__ import annotations

import os
import re
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Iterable

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from shared_contracts import GlossaryRule


DEFAULT_DB_PATH = "data/module15.db"

_DEFAULT_RULES: tuple[GlossaryRule, ...] = (
    GlossaryRule(
        id="gloss-dnt-sap-gui",
        source_term="SAP GUI",
        target_lang="*",
        target_term="",
        rule_type="DNT",
        domain="enterprise",
        active=True,
    ),
    GlossaryRule(
        id="gloss-dnt-acme-corp",
        source_term="ACME Corp",
        target_lang="*",
        target_term="",
        rule_type="DNT",
        domain="enterprise",
        active=True,
    ),
    GlossaryRule(
        id="gloss-forced-po-es",
        source_term="Purchase Order",
        target_lang="es",
        target_term="Orden de Compra",
        rule_type="FORCED",
        domain="procurement",
        active=True,
    ),
    GlossaryRule(
        id="gloss-forced-po-de",
        source_term="Purchase Order",
        target_lang="de",
        target_term="Bestellung",
        rule_type="FORCED",
        domain="procurement",
        active=True,
    ),
    GlossaryRule(
        id="gloss-forced-po-fr",
        source_term="Purchase Order",
        target_lang="fr",
        target_term="Bon de commande",
        rule_type="FORCED",
        domain="procurement",
        active=True,
    ),
)


class GlossaryEnforcer:
    """Enforces Do-Not-Translate (DNT) and Forced-Term glossary rules."""

    def __init__(self, db_path: str = DEFAULT_DB_PATH, seed_defaults: bool = True) -> None:
        self.db_path = db_path
        if db_path != ":memory:":
            parent = os.path.dirname(os.path.abspath(db_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._rules_cache: dict[tuple[str | None, bool], list[GlossaryRule]] = {}
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()
        if seed_defaults:
            self._seed_defaults()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS glossary_rules (
                    id TEXT PRIMARY KEY,
                    source_term TEXT NOT NULL,
                    target_lang TEXT NOT NULL,
                    target_term TEXT NOT NULL DEFAULT '',
                    rule_type TEXT NOT NULL CHECK (rule_type IN ('DNT', 'FORCED')),
                    domain TEXT NOT NULL DEFAULT 'general',
                    active INTEGER NOT NULL DEFAULT 1
                )
                """
            )

    def _seed_defaults(self) -> None:
        row = self._conn.execute("SELECT COUNT(*) AS cnt FROM glossary_rules").fetchone()
        if row and row["cnt"] == 0:
            self.seed_rules(_DEFAULT_RULES)

    def seed_rules(self, rules: Iterable[GlossaryRule]) -> None:
        with self._lock:
            with self._conn:
                for rule in rules:
                    self._conn.execute(
                        """
                        INSERT OR IGNORE INTO glossary_rules
                            (id, source_term, target_lang, target_term, rule_type, domain, active)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            rule.id,
                            rule.source_term,
                            rule.target_lang,
                            rule.target_term,
                            rule.rule_type,
                            rule.domain,
                            1 if rule.active else 0,
                        ),
                    )
            self._rules_cache.clear()

    def add_rule(self, rule: GlossaryRule) -> GlossaryRule:
        with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO glossary_rules
                        (id, source_term, target_lang, target_term, rule_type, domain, active)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rule.id,
                        rule.source_term,
                        rule.target_lang,
                        rule.target_term,
                        rule.rule_type,
                        rule.domain,
                        1 if rule.active else 0,
                    ),
                )
            self._rules_cache.clear()
        return rule

    def delete_rule(self, rule_id: str) -> bool:
        with self._lock:
            with self._conn:
                cur = self._conn.execute("DELETE FROM glossary_rules WHERE id = ?", (rule_id,))
            self._rules_cache.clear()
            return cur.rowcount > 0

    def toggle_rule(self, rule_id: str, active: bool) -> bool:
        with self._lock:
            with self._conn:
                cur = self._conn.execute(
                    "UPDATE glossary_rules SET active = ? WHERE id = ?",
                    (1 if active else 0, rule_id),
                )
            self._rules_cache.clear()
            return cur.rowcount > 0

    def list_rules(
        self, target_lang: str | None = None, active_only: bool = True
    ) -> list[GlossaryRule]:
        cache_key = (target_lang, active_only)
        with self._lock:
            cached = self._rules_cache.get(cache_key)
            if cached is not None:
                return cached
            query = "SELECT id, source_term, target_lang, target_term, rule_type, domain, active FROM glossary_rules"
            clauses: list[str] = []
            params: list[object] = []

            if active_only:
                clauses.append("active = 1")
            if target_lang is not None:
                clauses.append("(target_lang = ? OR target_lang IN ('*', 'all'))")
                params.append(target_lang)

            if clauses:
                query += " WHERE " + " AND ".join(clauses)
            query += " ORDER BY LENGTH(source_term) DESC, id ASC"

            rows = self._conn.execute(query, params).fetchall()
            result = [
                GlossaryRule(
                    id=row["id"],
                    source_term=row["source_term"],
                    target_lang=row["target_lang"],
                    target_term=row["target_term"],
                    rule_type=row["rule_type"],
                    domain=row["domain"],
                    active=bool(row["active"]),
                )
                for row in rows
            ]
            self._rules_cache[cache_key] = result
            return result

    def apply_pre_translation(
        self, text: str, target_lang: str
    ) -> tuple[str, dict[str, str], list[str]]:
        """Replace matching DNT/FORCED terms with ``{{GLOSS_n}}`` placeholders.

        Returns:
            (masked_text, placeholder_map, applied_rule_ids)
        """
        if not text:
            return text, {}, []

        rules = self.list_rules(target_lang=target_lang, active_only=True)
        if not rules:
            return text, {}, []

        # Collect non-overlapping matches; longest source_term first (already sorted).
        matches: list[tuple[int, int, str, GlossaryRule]] = []
        for rule in rules:
            pattern = self._compile_term_pattern(rule.source_term)
            for match in pattern.finditer(text):
                start, end = match.span()
                if not self._overlaps(start, end, matches):
                    matches.append((start, end, match.group(0), rule))

        if not matches:
            return text, {}, []

        matches.sort(key=lambda item: item[0])

        placeholder_map: dict[str, str] = {}
        applied_rule_ids: list[str] = []
        parts: list[str] = []
        cursor = 0

        for idx, (start, end, matched_text, rule) in enumerate(matches):
            parts.append(text[cursor:start])
            placeholder = f"{{{{GLOSS_{idx}}}}}"
            replacement = (
                matched_text if rule.rule_type == "DNT" else (rule.target_term or matched_text)
            )
            placeholder_map[placeholder] = replacement
            if rule.id not in applied_rule_ids:
                applied_rule_ids.append(rule.id)
            parts.append(placeholder)
            cursor = end

        parts.append(text[cursor:])
        return "".join(parts), placeholder_map, applied_rule_ids

    def apply_post_translation(self, text: str, placeholder_map: dict[str, str]) -> str:
        """Restore ``{{GLOSS_n}}`` placeholders to their DNT or FORCED terms."""
        if not text or not placeholder_map:
            return text
        result = text
        for placeholder, target_text in placeholder_map.items():
            result = result.replace(placeholder, target_text)
        return result

    def close(self) -> None:
        self._conn.close()

    @staticmethod
    def _compile_term_pattern(term: str) -> re.Pattern[str]:
        escaped = re.escape(term)
        prefix = r"\b" if term and term[0].isalnum() else ""
        suffix = r"\b" if term and term[-1].isalnum() else ""
        return re.compile(f"{prefix}{escaped}{suffix}", re.IGNORECASE)

    @staticmethod
    def _overlaps(
        start: int, end: int, matches: list[tuple[int, int, str, GlossaryRule]]
    ) -> bool:
        for m_start, m_end, _, _ in matches:
            if start < m_end and end > m_start:
                return True
        return False
