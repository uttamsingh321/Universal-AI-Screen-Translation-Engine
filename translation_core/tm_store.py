"""3-Tier Central Translation Memory (TM) Store: L1 LRU -> L2 Shared -> L3 SQLite."""

from __future__ import annotations

import csv
import difflib
import hashlib
import io
import os
import sqlite3
import sys
import threading
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from shared_contracts import TMEntry


DEFAULT_DB_PATH = "data/module15.db"
TMStatus = Literal["Auto-Translated", "Pending Review", "Approved", "Locked"]
TMTier = Literal["L1", "L2", "L3"]


def normalize_text(text: str) -> str:
    """Normalize source text for deterministic TM hashing and fuzzy matching."""
    return " ".join(text.strip().lower().split())


def text_hash(normalized: str) -> str:
    """Compute SHA-256 hash of normalized text."""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class CentralTMStore:
    """3-tier Translation Memory store with L1 LRU, L2 distributed simulation, and L3 SQLite."""

    def __init__(
        self,
        db_path: str = DEFAULT_DB_PATH,
        l1_max_size: int = 2000,
        l2_cache: dict[str, TMEntry] | None = None,
        fuzzy_threshold: float = 0.88,
    ) -> None:
        self.db_path = db_path
        self.l1_max_size = l1_max_size
        self.fuzzy_threshold = fuzzy_threshold

        self._l1_cache: OrderedDict[str, TMEntry] = OrderedDict()
        self._l2_cache: dict[str, TMEntry] = l2_cache if l2_cache is not None else {}

        self.l1_hits: int = 0
        self.l2_hits: int = 0
        self.l3_hits: int = 0
        self.misses: int = 0

        if db_path != ":memory:":
            parent = os.path.dirname(os.path.abspath(db_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tm_entries (
                    id TEXT PRIMARY KEY,
                    source_text TEXT NOT NULL,
                    normalized_text TEXT NOT NULL,
                    text_hash TEXT NOT NULL,
                    source_lang TEXT NOT NULL DEFAULT 'en',
                    target_lang TEXT NOT NULL,
                    translated_text TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Auto-Translated'
                        CHECK (status IN ('Auto-Translated', 'Pending Review', 'Approved', 'Locked')),
                    app_context TEXT NOT NULL DEFAULT 'global',
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_tm_unique_lookup
                ON tm_entries (text_hash, target_lang, app_context)
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_tm_lang_ctx
                ON tm_entries (target_lang, app_context)
                """
            )

    @staticmethod
    def _cache_key(norm_hash: str, target_lang: str, app_context: str) -> str:
        return f"{norm_hash}::{target_lang}::{app_context}"

    def _put_l1(self, key: str, entry: TMEntry) -> None:
        if key in self._l1_cache:
            self._l1_cache.move_to_end(key)
        self._l1_cache[key] = entry
        while len(self._l1_cache) > self.l1_max_size:
            self._l1_cache.popitem(last=False)

    def _put_caches(self, entry: TMEntry) -> None:
        key = self._cache_key(text_hash(entry.normalized_text), entry.target_lang, entry.app_context)
        self._l2_cache[key] = entry
        self._put_l1(key, entry)

    def _record_hit(self, entry: TMEntry, persist: bool = True) -> TMEntry:
        updated = entry.model_copy(update={"hit_count": entry.hit_count + 1})
        if persist:
            with self._lock:
                with self._conn:
                    self._conn.execute(
                        "UPDATE tm_entries SET hit_count = hit_count + 1 WHERE id = ?",
                        (entry.id,),
                    )
        self._put_caches(updated)
        return updated

    def lookup(
        self,
        source_text: str,
        target_lang: str,
        app_context: str = "global",
    ) -> tuple[TMEntry | None, TMTier | None]:
        """Look up ``source_text`` across L1 -> L2 -> L3 (exact hash, then fuzzy >= 0.88).

        Checks ``app_context`` first, falling back to ``"global"`` if different.
        """
        norm = normalize_text(source_text)
        if not norm:
            self.misses += 1
            return None, None

        t_hash = text_hash(norm)
        contexts = [app_context] if app_context == "global" else [app_context, "global"]

        with self._lock:
            # L1 lookup
            for ctx in contexts:
                key = self._cache_key(t_hash, target_lang, ctx)
                if key in self._l1_cache:
                    self._l1_cache.move_to_end(key)
                    self.l1_hits += 1
                    entry = self._record_hit(self._l1_cache[key], persist=False)
                    return entry, "L1"

            # L2 lookup
            for ctx in contexts:
                key = self._cache_key(t_hash, target_lang, ctx)
                if key in self._l2_cache:
                    self.l2_hits += 1
                    entry = self._record_hit(self._l2_cache[key], persist=False)
                    return entry, "L2"

            # L3 exact hash lookup
            for ctx in contexts:
                row = self._conn.execute(
                    """
                    SELECT * FROM tm_entries
                    WHERE text_hash = ? AND target_lang = ? AND app_context = ?
                    LIMIT 1
                    """,
                    (t_hash, target_lang, ctx),
                ).fetchone()
                if row is not None:
                    self.l3_hits += 1
                    entry = self._record_hit(self._row_to_entry(row), persist=True)
                    return entry, "L3"

            # L3 fuzzy match lookup (SequenceMatcher >= fuzzy_threshold)
            best_entry: TMEntry | None = None
            best_ratio = 0.0
            for ctx in contexts:
                rows = self._conn.execute(
                    "SELECT * FROM tm_entries WHERE target_lang = ? AND app_context = ?",
                    (target_lang, ctx),
                ).fetchall()
                for row in rows:
                    ratio = difflib.SequenceMatcher(None, norm, row["normalized_text"]).ratio()
                    if ratio >= self.fuzzy_threshold and ratio > best_ratio:
                        best_ratio = ratio
                        best_entry = self._row_to_entry(row)
                if best_entry is not None:
                    break

            if best_entry is not None:
                self.l3_hits += 1
                entry = self._record_hit(best_entry, persist=True)
                return entry, "L3"

            self.misses += 1
            return None, None

    def store(
        self,
        source_text: str,
        target_lang: str,
        translated_text: str,
        source_lang: str = "en",
        status: TMStatus = "Auto-Translated",
        app_context: str = "global",
        from_ai: bool = True,
        entry_id: str | None = None,
    ) -> TMEntry:
        """Store or update a TM entry across L3, L2, and L1.

        Locked entries cannot be overwritten when ``from_ai=True``.
        """
        with self._lock:
            norm = normalize_text(source_text)
            t_hash = text_hash(norm)
            now = datetime.now(timezone.utc).isoformat()

            existing = self._conn.execute(
                """
                SELECT * FROM tm_entries
                WHERE text_hash = ? AND target_lang = ? AND app_context = ?
                LIMIT 1
                """,
                (t_hash, target_lang, app_context),
            ).fetchone()

            if existing is not None:
                if existing["status"] == "Locked" and from_ai:
                    locked_entry = self._row_to_entry(existing)
                    self._put_caches(locked_entry)
                    return locked_entry

                with self._conn:
                    self._conn.execute(
                        """
                        UPDATE tm_entries
                        SET source_text = ?,
                            source_lang = ?,
                            translated_text = ?,
                            status = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            source_text,
                            source_lang,
                            translated_text,
                            status,
                            now,
                            existing["id"],
                        ),
                    )
                updated_row = self._conn.execute(
                    "SELECT * FROM tm_entries WHERE id = ?", (existing["id"],)
                ).fetchone()
                entry = self._row_to_entry(updated_row)
                self._put_caches(entry)
                return entry

            new_id = entry_id or f"tm-{uuid.uuid4().hex[:12]}"
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO tm_entries (
                        id, source_text, normalized_text, text_hash, source_lang,
                        target_lang, translated_text, status, app_context, hit_count, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        new_id,
                        source_text,
                        norm,
                        t_hash,
                        source_lang,
                        target_lang,
                        translated_text,
                        status,
                        app_context,
                        now,
                    ),
                )
            entry = TMEntry(
                id=new_id,
                source_text=source_text,
                normalized_text=norm,
                source_lang=source_lang,
                target_lang=target_lang,
                translated_text=translated_text,
                status=status,
                app_context=app_context,
                hit_count=0,
                updated_at=now,
            )
            self._put_caches(entry)
            return entry

    def list_entries(
        self,
        target_lang: str | None = None,
        status: TMStatus | None = None,
        app_context: str | None = None,
        limit: int = 500,
    ) -> list[TMEntry]:
        query = "SELECT * FROM tm_entries"
        clauses: list[str] = []
        params: list[object] = []

        if target_lang is not None:
            clauses.append("target_lang = ?")
            params.append(target_lang)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if app_context is not None:
            clauses.append("app_context = ?")
            params.append(app_context)

        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(limit)

        rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_entry(row) for row in rows]

    def update_status(self, entry_id: str, status: TMStatus) -> TMEntry | None:
        now = datetime.now(timezone.utc).isoformat()
        with self._conn:
            cur = self._conn.execute(
                "UPDATE tm_entries SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, entry_id),
            )
        if cur.rowcount == 0:
            return None
        row = self._conn.execute("SELECT * FROM tm_entries WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            return None
        entry = self._row_to_entry(row)
        self._put_caches(entry)
        return entry

    def export_csv(self) -> str:
        """Export all TM entries to CSV text."""
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "id",
                "source_text",
                "source_lang",
                "target_lang",
                "translated_text",
                "status",
                "app_context",
                "hit_count",
                "updated_at",
            ]
        )
        for entry in self.list_entries(limit=100_000):
            writer.writerow(
                [
                    entry.id,
                    entry.source_text,
                    entry.source_lang,
                    entry.target_lang,
                    entry.translated_text,
                    entry.status,
                    entry.app_context,
                    entry.hit_count,
                    entry.updated_at,
                ]
            )
        return output.getvalue()

    def import_csv(self, csv_text: str) -> int:
        """Import TM entries from CSV text. Returns count of imported/updated rows."""
        reader = csv.DictReader(io.StringIO(csv_text))
        count = 0
        for row in reader:
            source_text = (row.get("source_text") or "").strip()
            target_lang = (row.get("target_lang") or "").strip()
            translated_text = (row.get("translated_text") or "").strip()
            if not source_text or not target_lang or not translated_text:
                continue
            status_val = row.get("status") or "Approved"
            if status_val not in ("Auto-Translated", "Pending Review", "Approved", "Locked"):
                status_val = "Approved"
            self.store(
                source_text=source_text,
                target_lang=target_lang,
                translated_text=translated_text,
                source_lang=(row.get("source_lang") or "en").strip(),
                status=status_val,  # type: ignore[arg-type]
                app_context=(row.get("app_context") or "global").strip(),
                from_ai=False,
                entry_id=(row.get("id") or None),
            )
            count += 1
        return count

    def clear_l1(self) -> None:
        """Clear L1 cache (useful for testing L2/L3 promotion)."""
        self._l1_cache.clear()

    def clear_l1_and_l2(self) -> None:
        """Clear L1 and L2 caches (useful for testing L3 persistence)."""
        self._l1_cache.clear()
        self._l2_cache.clear()

    def get_stats(self) -> dict[str, int]:
        row = self._conn.execute("SELECT COUNT(*) AS cnt FROM tm_entries").fetchone()
        l3_size = int(row["cnt"]) if row else 0
        return {
            "l1_hits": self.l1_hits,
            "l2_hits": self.l2_hits,
            "l3_hits": self.l3_hits,
            "misses": self.misses,
            "l1_size": len(self._l1_cache),
            "l2_size": len(self._l2_cache),
            "l3_size": l3_size,
        }

    def close(self) -> None:
        self._conn.close()

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> TMEntry:
        return TMEntry(
            id=row["id"],
            source_text=row["source_text"],
            normalized_text=row["normalized_text"],
            source_lang=row["source_lang"],
            target_lang=row["target_lang"],
            translated_text=row["translated_text"],
            status=row["status"],
            app_context=row["app_context"],
            hit_count=row["hit_count"],
            updated_at=row["updated_at"],
        )
