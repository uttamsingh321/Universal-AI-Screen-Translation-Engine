"""UAT script for Member 10: Translation Admin & Reviewer User.

Executes realistic end-to-end Admin & Reviewer workflows against the live
Module 15 Core Service & Admin Portal at http://127.0.0.1:8015.
"""

from __future__ import annotations

import csv
import io
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

BASE_URL = "http://127.0.0.1:8015"


def http_request(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    token: str | None = None,
) -> tuple[int, dict[str, str], bytes]:
    url = f"{BASE_URL}{path}"
    headers: dict[str, str] = {}
    data: bytes | None = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def main() -> int:
    findings: list[str] = []
    failures: list[str] = []

    def check(cond: bool, msg: str) -> None:
        if cond:
            findings.append(f"[PASS] {msg}")
        else:
            failures.append(f"[FAIL] {msg}")

    # 1. Log in as Admin & verify Admin Portal static assets
    status, _, raw = http_request(
        "POST",
        "/api/v1/auth/login",
        {"username": "uat-admin", "role": "Admin"},
    )
    login_data = json.loads(raw.decode("utf-8")) if raw else {}
    token = login_data.get("token", "")
    check(status == 200 and bool(token), f"Admin login returned {status}, token issued={bool(token)}")

    for asset, expected_fragment in [
        ("/", "<html"),
        ("/app.js", "fetch"),
        ("/styles.css", "body"),
    ]:
        st, hdrs, body_bytes = http_request("GET", asset)
        text = body_bytes.decode("utf-8", errors="replace")
        ct = hdrs.get("Content-Type", "")
        check(
            st == 200 and expected_fragment.lower() in text.lower(),
            f"Admin Portal asset {asset} -> {st} (Content-Type: {ct}, {len(body_bytes)} bytes)",
        )

    # 2. Check Languages & Locales, toggle/update a language, and verify persistence
    st, _, raw = http_request("GET", "/api/v1/languages")
    langs = json.loads(raw.decode("utf-8")) if st == 200 else []
    check(st == 200 and isinstance(langs, list) and len(langs) > 0, f"GET /api/v1/languages -> {st}, count={len(langs)}")

    if langs:
        target_lang = next((l for l in langs if l.get("lang_code") != "en"), langs[0])
        orig_enabled = bool(target_lang.get("enabled", True))
        toggled_enabled = not orig_enabled
        st_up, _, raw_up = http_request(
            "POST",
            "/api/v1/languages",
            {
                "lang_code": target_lang["lang_code"],
                "lang_name": target_lang["lang_name"],
                "enabled": toggled_enabled,
                "is_rtl": bool(target_lang.get("is_rtl", False)),
            },
            token=token,
        )
        check(
            st_up == 201,
            f"POST /api/v1/languages ({target_lang['lang_code']} enabled={toggled_enabled}) -> {st_up}",
        )

        # Verify persistence
        st_chk, _, raw_chk = http_request("GET", "/api/v1/languages")
        langs_after = json.loads(raw_chk.decode("utf-8")) if st_chk == 200 else []
        updated_lang = next((l for l in langs_after if l.get("lang_code") == target_lang["lang_code"]), None)
        check(
            updated_lang is not None and bool(updated_lang.get("enabled")) == toggled_enabled,
            f"Language {target_lang['lang_code']} persisted enabled={updated_lang.get('enabled') if updated_lang else None}",
        )

        # Restore original enabled state to keep environment clean
        http_request(
            "POST",
            "/api/v1/languages",
            {
                "lang_code": target_lang["lang_code"],
                "lang_name": target_lang["lang_name"],
                "enabled": orig_enabled,
                "is_rtl": bool(target_lang.get("is_rtl", False)),
            },
            token=token,
        )

    # 3. Add a new company-specific glossary rule ("Quality Gate" -> DNT) & verify in GET /api/v1/glossary
    glossary_payload = {
        "source_term": "Quality Gate",
        "target_lang": "es",
        "target_term": "Quality Gate",
        "rule_type": "DNT",
        "domain": "engineering",
        "active": True,
    }
    st_g_post, _, raw_g_post = http_request("POST", "/api/v1/glossary", glossary_payload, token=token)
    created_rule = json.loads(raw_g_post.decode("utf-8")) if raw_g_post else {}
    rule_id = created_rule.get("id")
    check(
        st_g_post == 201 and bool(rule_id),
        f"POST /api/v1/glossary ('Quality Gate' DNT) -> {st_g_post}, id={rule_id}",
    )

    st_g_get, _, raw_g_get = http_request("GET", "/api/v1/glossary")
    glossary_list = json.loads(raw_g_get.decode("utf-8")) if st_g_get == 200 else []
    found_rule = any(
        r.get("id") == rule_id and r.get("source_term") == "Quality Gate"
        for r in glossary_list
    )
    check(
        st_g_get == 200 and found_rule,
        f"GET /api/v1/glossary -> {st_g_get}, total={len(glossary_list)}, found 'Quality Gate'={found_rule}",
    )

    # 4. List TM entries, approve and lock a translation, and export TM CSV
    st_tm, _, raw_tm = http_request("GET", "/api/v1/tm")
    tm_entries = json.loads(raw_tm.decode("utf-8")) if st_tm == 200 else []
    check(st_tm == 200 and isinstance(tm_entries, list), f"GET /api/v1/tm -> {st_tm}, count={len(tm_entries)}")

    seeded_tm = False
    if not tm_entries:
        # Seed a realistic UI string via /api/v1/translate/delta if TM is empty
        st_tr, _, _ = http_request(
            "POST",
            "/api/v1/translate/delta",
            {
                "app_context": "UAT-Desktop-App",
                "source_lang": "en",
                "target_lang": "es",
                "nodes": [{"id": "n1", "text": "Submit Quality Gate Review"}],
            },
            token=token,
        )
        seeded_tm = st_tr == 200
        st_tm, _, raw_tm = http_request("GET", "/api/v1/tm")
        tm_entries = json.loads(raw_tm.decode("utf-8")) if st_tm == 200 else []
        findings.append(f"[INFO] TM was empty; seeded via /api/v1/translate/delta (status={st_tr}), new count={len(tm_entries)}")

    if tm_entries:
        # Log in as Reviewer to simulate Reviewer workflow for TM approval/locking
        st_rev, _, raw_rev = http_request(
            "POST",
            "/api/v1/auth/login",
            {"username": "uat-reviewer", "role": "Reviewer"},
        )
        rev_token = json.loads(raw_rev.decode("utf-8")).get("token", "") if st_rev == 200 else token
        check(st_rev == 200 and bool(rev_token), f"Reviewer login -> {st_rev}")

        target_tm = tm_entries[0]
        tm_id = target_tm["id"]

        st_app, _, raw_app = http_request(
            "POST",
            f"/api/v1/tm/{urllib.parse.quote(tm_id)}/status",
            {"status": "Approved"},
            token=rev_token,
        )
        app_data = json.loads(raw_app.decode("utf-8")) if raw_app else {}
        check(
            st_app == 200 and app_data.get("status") == "Approved",
            f"POST /api/v1/tm/{tm_id}/status -> Approved ({st_app})",
        )

        st_lock, _, raw_lock = http_request(
            "POST",
            f"/api/v1/tm/{urllib.parse.quote(tm_id)}/status",
            {"status": "Locked"},
            token=rev_token,
        )
        lock_data = json.loads(raw_lock.decode("utf-8")) if raw_lock else {}
        check(
            st_lock == 200 and lock_data.get("status") == "Locked",
            f"POST /api/v1/tm/{tm_id}/status -> Locked ({st_lock})",
        )
    else:
        failures.append("[FAIL] No TM entries available to test Approved -> Locked workflow")

    st_exp, hdrs_exp, raw_exp = http_request("GET", "/api/v1/tm/export?format=csv")
    csv_text = raw_exp.decode("utf-8", errors="replace")
    csv_rows = list(csv.DictReader(io.StringIO(csv_text))) if st_exp == 200 else []
    check(
        st_exp == 200 and "source_text" in csv_text and len(csv_rows) >= len(tm_entries),
        f"GET /api/v1/tm/export?format=csv -> {st_exp}, rows={len(csv_rows)}, Content-Type={hdrs_exp.get('Content-Type', '')}",
    )

    # 5. Check AI Models, Connected Agents, Metrics, Error Logs, and Audit History
    st_mod, _, raw_mod = http_request("GET", "/api/v1/models")
    models = json.loads(raw_mod.decode("utf-8")) if st_mod == 200 else []
    check(st_mod == 200 and isinstance(models, list), f"GET /api/v1/models -> {st_mod}, count={len(models)}")

    st_ag, _, raw_ag = http_request("GET", "/api/v1/agents")
    agents = json.loads(raw_ag.decode("utf-8")) if st_ag == 200 else []
    check(st_ag == 200 and isinstance(agents, list), f"GET /api/v1/agents -> {st_ag}, count={len(agents)}")

    st_met, _, raw_met = http_request("GET", "/api/v1/metrics")
    metrics = json.loads(raw_met.decode("utf-8")) if st_met == 200 else {}
    check(st_met == 200 and isinstance(metrics, dict), f"GET /api/v1/metrics -> {st_met}, keys={list(metrics.keys())}")

    st_log, _, raw_log = http_request("GET", "/api/v1/logs")
    logs = json.loads(raw_log.decode("utf-8")) if st_log == 200 else []
    check(st_log == 200 and isinstance(logs, list), f"GET /api/v1/logs -> {st_log}, count={len(logs)}")

    st_aud, _, raw_aud = http_request("GET", "/api/v1/audit?limit=50")
    audit_events = json.loads(raw_aud.decode("utf-8")) if st_aud == 200 else []
    actions = [e.get("action") for e in audit_events]
    has_glossary_audit = any(
        e.get("action") == "GLOSSARY_UPSERT" and e.get("resource_id") == rule_id
        for e in audit_events
    )
    has_tm_audit = any(
        e.get("action") == "TM_STATUS_UPDATE" and "Locked" in str(e.get("details", ""))
        for e in audit_events
    )
    has_lang_audit = any(e.get("action") == "LANGUAGE_UPSERT" for e in audit_events)
    check(
        st_aud == 200 and has_glossary_audit and has_tm_audit and has_lang_audit,
        f"GET /api/v1/audit -> {st_aud}, total={len(audit_events)}, glossary={has_glossary_audit}, tm={has_tm_audit}, lang={has_lang_audit}",
    )

    print("=== UAT Admin & Reviewer Summary ===")
    for item in findings:
        print(item)
    for item in failures:
        print(item)
    print(f"Passed: {len(findings)}, Failed: {len(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
