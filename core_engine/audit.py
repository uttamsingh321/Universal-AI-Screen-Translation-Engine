"""Audit logging and observability SQLite store for Module 15."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from shared_contracts import AuditEvent


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ensure_parent_dir(db_path: str) -> None:
    if db_path == ":memory:" or db_path.startswith("file:"):
        return
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent:
        os.makedirs(parent, exist_ok=True)


class _SQLiteBase:
    """Thread-safe SQLite helper and schema initializer."""

    def __init__(self, db_path: str = "data/module15.db") -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        _ensure_parent_dir(db_path)
        self._memory_conn: sqlite3.Connection | None = None
        if db_path == ":memory:":
            self._memory_conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._memory_conn.row_factory = sqlite3.Row
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._memory_conn is not None:
                yield self._memory_conn
                self._memory_conn.commit()
            else:
                conn = sqlite3.connect(self.db_path, check_same_thread=False)
                conn.row_factory = sqlite3.Row
                try:
                    yield conn
                    conn.commit()
                finally:
                    conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    role TEXT NOT NULL,
                    action TEXT NOT NULL,
                    resource_type TEXT NOT NULL,
                    resource_id TEXT NOT NULL,
                    details TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_audit_timestamp
                    ON audit_events(timestamp DESC);

                CREATE TABLE IF NOT EXISTS error_logs (
                    id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    level TEXT NOT NULL,
                    source TEXT NOT NULL,
                    message TEXT NOT NULL,
                    details TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_logs_timestamp
                    ON error_logs(timestamp DESC);

                CREATE TABLE IF NOT EXISTS agent_heartbeats (
                    agent_id TEXT PRIMARY KEY,
                    app_name TEXT NOT NULL DEFAULT '',
                    process_name TEXT NOT NULL DEFAULT '',
                    platform TEXT NOT NULL DEFAULT 'windows',
                    status TEXT NOT NULL DEFAULT 'online',
                    last_seen TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS language_config (
                    lang_code TEXT PRIMARY KEY,
                    lang_name TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    is_rtl INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS model_config (
                    model_id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    is_default INTEGER NOT NULL DEFAULT 0,
                    config_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS translation_metrics (
                    id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    window_id TEXT NOT NULL,
                    app_name TEXT NOT NULL DEFAULT '',
                    target_lang TEXT NOT NULL,
                    block_count INTEGER NOT NULL DEFAULT 0,
                    cache_hits INTEGER NOT NULL DEFAULT 0,
                    ai_calls INTEGER NOT NULL DEFAULT 0,
                    total_latency_ms REAL NOT NULL DEFAULT 0.0,
                    source_tiers_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS idx_metrics_timestamp
                    ON translation_metrics(timestamp DESC);
                """
            )


class AuditLogger(_SQLiteBase):
    """Stores and queries AuditEvent records in SQLite."""

    def log_event(self, event: AuditEvent) -> AuditEvent:
        """Persist an AuditEvent to SQLite."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO audit_events
                    (id, timestamp, actor, role, action, resource_type, resource_id, details)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.id,
                    event.timestamp,
                    event.actor,
                    event.role,
                    event.action,
                    event.resource_type,
                    event.resource_id,
                    event.details,
                ),
            )
        return event

    def record(
        self,
        actor: str,
        role: str,
        action: str,
        resource_type: str,
        resource_id: str,
        details: str = "",
    ) -> AuditEvent:
        """Create and persist a new AuditEvent with auto-generated ID and UTC timestamp."""
        event = AuditEvent(
            id=str(uuid.uuid4()),
            timestamp=_utc_now_iso(),
            actor=actor,
            role=role,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            details=details,
        )
        return self.log_event(event)

    def list_events(
        self,
        limit: int = 100,
        actor: str | None = None,
        action: str | None = None,
        resource_type: str | None = None,
    ) -> list[AuditEvent]:
        """Query recent AuditEvents ordered newest-first."""
        clauses: list[str] = []
        params: list[Any] = []
        if actor:
            clauses.append("actor = ?")
            params.append(actor)
        if action:
            clauses.append("action = ?")
            params.append(action)
        if resource_type:
            clauses.append("resource_type = ?")
            params.append(resource_type)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, timestamp, actor, role, action, resource_type, resource_id, details
                FROM audit_events
                {where_sql}
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                params,
            ).fetchall()

        return [AuditEvent(**dict(row)) for row in rows]


class ObservabilityStore(_SQLiteBase):
    """Stores error logs, agent heartbeats, language/model configs, and latency/cache metrics."""

    def __init__(self, db_path: str = "data/module15.db") -> None:
        super().__init__(db_path=db_path)
        self._seed_defaults()

    def _seed_defaults(self) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            lang_count = conn.execute("SELECT COUNT(*) FROM language_config").fetchone()[0]
            if lang_count == 0:
                default_langs = [
                    ("en", "English", 1, 0, now),
                    ("es", "Spanish", 1, 0, now),
                    ("fr", "French", 1, 0, now),
                    ("de", "German", 1, 0, now),
                    ("ja", "Japanese", 1, 0, now),
                    ("zh-CN", "Chinese (Simplified)", 1, 0, now),
                    ("hi", "Hindi", 1, 0, now),
                    ("ar", "Arabic", 1, 1, now),
                ]
                conn.executemany(
                    """
                    INSERT INTO language_config (lang_code, lang_name, enabled, is_rtl, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    default_langs,
                )

            model_count = conn.execute("SELECT COUNT(*) FROM model_config").fetchone()[0]
            if model_count == 0:
                default_models = [
                    (
                        "local-nmt-fast",
                        "local",
                        "Local NMT / Dictionary Fast Path",
                        1,
                        1,
                        json.dumps({"max_batch": 32, "timeout_ms": 500}),
                        now,
                    ),
                    (
                        "gemini-2.5-flash",
                        "google",
                        "Gemini 2.5 Flash",
                        1,
                        0,
                        json.dumps({"temperature": 0.1, "timeout_ms": 2500}),
                        now,
                    ),
                ]
                conn.executemany(
                    """
                    INSERT INTO model_config
                        (model_id, provider, model_name, enabled, is_default, config_json, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    default_models,
                )

    # --- Error / System Logs ---

    def log_error(
        self,
        level: str,
        source: str,
        message: str,
        details: str = "",
    ) -> dict[str, Any]:
        entry = {
            "id": str(uuid.uuid4()),
            "timestamp": _utc_now_iso(),
            "level": level.upper(),
            "source": source,
            "message": message,
            "details": details,
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO error_logs (id, timestamp, level, source, message, details)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    entry["id"],
                    entry["timestamp"],
                    entry["level"],
                    entry["source"],
                    entry["message"],
                    entry["details"],
                ),
            )
        return entry

    def list_logs(self, limit: int = 100, level: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if level:
            clauses.append("level = ?")
            params.append(level.upper())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, timestamp, level, source, message, details
                FROM error_logs
                {where_sql}
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    # --- Connected Agent Heartbeats ---

    def record_heartbeat(
        self,
        agent_id: str,
        app_name: str = "",
        process_name: str = "",
        platform: str = "windows",
        status: str = "online",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        last_seen = _utc_now_iso()
        meta_json = json.dumps(metadata or {})
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO agent_heartbeats
                    (agent_id, app_name, process_name, platform, status, last_seen, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (agent_id, app_name, process_name, platform, status, last_seen, meta_json),
            )
        return {
            "agent_id": agent_id,
            "app_name": app_name,
            "process_name": process_name,
            "platform": platform,
            "status": status,
            "last_seen": last_seen,
            "metadata": metadata or {},
        }

    def list_agents(self, stale_after_seconds: int = 60) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT agent_id, app_name, process_name, platform, status, last_seen, metadata_json
                FROM agent_heartbeats
                ORDER BY last_seen DESC
                """
            ).fetchall()

        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
            except Exception:
                item["metadata"] = {}
            try:
                seen_dt = datetime.fromisoformat(item["last_seen"])
                age_sec = (now - seen_dt).total_seconds()
                item["is_online"] = age_sec <= stale_after_seconds and item["status"] != "offline"
            except Exception:
                item["is_online"] = False
            results.append(item)
        return results

    # --- Language Config ---

    def list_languages(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT lang_code, lang_name, enabled, is_rtl, updated_at
                FROM language_config
                ORDER BY lang_code ASC
                """
            ).fetchall()
        return [
            {
                "lang_code": row["lang_code"],
                "lang_name": row["lang_name"],
                "enabled": bool(row["enabled"]),
                "is_rtl": bool(row["is_rtl"]),
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def upsert_language(
        self,
        lang_code: str,
        lang_name: str,
        enabled: bool = True,
        is_rtl: bool = False,
    ) -> dict[str, Any]:
        updated_at = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO language_config
                    (lang_code, lang_name, enabled, is_rtl, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (lang_code, lang_name, int(bool(enabled)), int(bool(is_rtl)), updated_at),
            )
        return {
            "lang_code": lang_code,
            "lang_name": lang_name,
            "enabled": bool(enabled),
            "is_rtl": bool(is_rtl),
            "updated_at": updated_at,
        }

    # --- Model Config ---

    def list_models(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT model_id, provider, model_name, enabled, is_default, config_json, updated_at
                FROM model_config
                ORDER BY is_default DESC, model_id ASC
                """
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            try:
                cfg = json.loads(row["config_json"] or "{}")
            except Exception:
                cfg = {}
            results.append(
                {
                    "model_id": row["model_id"],
                    "provider": row["provider"],
                    "model_name": row["model_name"],
                    "enabled": bool(row["enabled"]),
                    "is_default": bool(row["is_default"]),
                    "config": cfg,
                    "updated_at": row["updated_at"],
                }
            )
        return results

    def upsert_model(
        self,
        model_id: str,
        provider: str,
        model_name: str,
        enabled: bool = True,
        is_default: bool = False,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        updated_at = _utc_now_iso()
        cfg_json = json.dumps(config or {})
        with self._connect() as conn:
            if is_default:
                conn.execute("UPDATE model_config SET is_default = 0")
            conn.execute(
                """
                INSERT OR REPLACE INTO model_config
                    (model_id, provider, model_name, enabled, is_default, config_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    model_id,
                    provider,
                    model_name,
                    int(bool(enabled)),
                    int(bool(is_default)),
                    cfg_json,
                    updated_at,
                ),
            )
        return {
            "model_id": model_id,
            "provider": provider,
            "model_name": model_name,
            "enabled": bool(enabled),
            "is_default": bool(is_default),
            "config": config or {},
            "updated_at": updated_at,
        }

    # --- Latency & Cache Metrics ---

    def record_metric(
        self,
        window_id: str,
        target_lang: str,
        block_count: int,
        cache_hits: int,
        ai_calls: int,
        total_latency_ms: float,
        app_name: str = "",
        source_tiers: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        entry = {
            "id": str(uuid.uuid4()),
            "timestamp": _utc_now_iso(),
            "window_id": window_id,
            "app_name": app_name,
            "target_lang": target_lang,
            "block_count": int(block_count),
            "cache_hits": int(cache_hits),
            "ai_calls": int(ai_calls),
            "total_latency_ms": float(total_latency_ms),
            "source_tiers": source_tiers or {},
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO translation_metrics
                    (id, timestamp, window_id, app_name, target_lang, block_count,
                     cache_hits, ai_calls, total_latency_ms, source_tiers_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry["id"],
                    entry["timestamp"],
                    entry["window_id"],
                    entry["app_name"],
                    entry["target_lang"],
                    entry["block_count"],
                    entry["cache_hits"],
                    entry["ai_calls"],
                    entry["total_latency_ms"],
                    json.dumps(entry["source_tiers"]),
                ),
            )
        return entry

    def get_metrics_summary(self, recent_limit: int = 50) -> dict[str, Any]:
        with self._connect() as conn:
            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_requests,
                    COALESCE(SUM(block_count), 0) AS total_blocks,
                    COALESCE(SUM(cache_hits), 0) AS total_cache_hits,
                    COALESCE(SUM(ai_calls), 0) AS total_ai_calls,
                    COALESCE(AVG(total_latency_ms), 0.0) AS avg_latency_ms
                FROM translation_metrics
                """
            ).fetchone()

            latencies = [
                float(r[0])
                for r in conn.execute(
                    "SELECT total_latency_ms FROM translation_metrics ORDER BY total_latency_ms ASC"
                ).fetchall()
            ]

            recent_rows = conn.execute(
                """
                SELECT id, timestamp, window_id, app_name, target_lang, block_count,
                       cache_hits, ai_calls, total_latency_ms, source_tiers_json
                FROM translation_metrics
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                (max(1, int(recent_limit)),),
            ).fetchall()

        total_blocks = int(agg["total_blocks"])
        total_cache_hits = int(agg["total_cache_hits"])
        cache_hit_rate = (total_cache_hits / total_blocks) if total_blocks > 0 else 0.0

        p95_latency_ms = 0.0
        if latencies:
            idx = min(len(latencies) - 1, max(0, int(0.95 * (len(latencies) - 1))))
            p95_latency_ms = latencies[idx]

        recent: list[dict[str, Any]] = []
        for row in recent_rows:
            item = dict(row)
            try:
                item["source_tiers"] = json.loads(item.pop("source_tiers_json") or "{}")
            except Exception:
                item["source_tiers"] = {}
            recent.append(item)

        return {
            "total_requests": int(agg["total_requests"]),
            "total_blocks": total_blocks,
            "total_cache_hits": total_cache_hits,
            "total_ai_calls": int(agg["total_ai_calls"]),
            "cache_hit_rate": round(cache_hit_rate, 4),
            "avg_latency_ms": round(float(agg["avg_latency_ms"]), 2),
            "p95_latency_ms": round(p95_latency_ms, 2),
            "recent": recent,
        }
