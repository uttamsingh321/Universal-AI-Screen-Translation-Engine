"""Cross-App UAT Script (Members 9 & 10): Web Dashboard + Android APK + Admin Portal.

Verifies Step 4 of `tests/apk_web_reading_plan.md` against http://127.0.0.1:8015:
1. Web Dashboard Reader (appId="web-ops-dashboard", source="dom", localeTarget="es-ES")
2. Android APK Reader (appId="erp-mobile-apk", source="accessibility", localeTarget="es-ES")
   - Verifies instant cross-app Central TM reuse (sourceTier in L1/L2/L3, cacheHits >= 3, aiCalls == 0).
3. Admin Portal Verification (Admin login, GET /api/v1/tm, lock entry, GET /api/v1/metrics, GET /api/v1/audit).
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

BASE_URL = "http://127.0.0.1:8015"


def http_json(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    token: str | None = None,
    timeout: float = 30.0,
) -> tuple[int, Any]:
    url = f"{BASE_URL}{path}"
    headers: dict[str, str] = {}
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else {}
        except Exception:
            parsed = {"raw": raw}
        return exc.code, parsed


def build_elements(texts: list[str], source: str, prefix: str) -> list[dict[str, Any]]:
    elements: list[dict[str, Any]] = []
    for idx, text in enumerate(texts):
        elements.append(
            {
                "id": f"{prefix}_el_{idx + 1}",
                "text": text,
                "bounds": {"x": 40, "y": 80 + idx * 52, "w": 220, "h": 40},
                "source": source,
                "bgColor": "#FFFFFF",
                "textColor": "#1A1A1A",
                "fontSize": 14.0,
                "direction": "LTR",
            }
        )
    return elements


def main() -> int:
    results: list[str] = []
    failures: list[str] = []

    def check(condition: bool, message: str) -> None:
        if condition:
            results.append(f"[PASS] {message}")
        else:
            failures.append(f"[FAIL] {message}")

    # 0. Health Check
    st_health, health = http_json("GET", "/health")
    check(
        st_health == 200 and health.get("status") == "ok",
        f"GET /health -> {st_health}, status={health.get('status')}",
    )

    # ------------------------------------------------------------------
    # 1. Web Dashboard Reader (appId="web-ops-dashboard", source="dom")
    # ------------------------------------------------------------------
    web_texts = ["View Document", "Approve", "Save", "Purchase Order", "Quality Gate"]
    web_payload = {
        "appId": "web-ops-dashboard",
        "localeTarget": "es-ES",
        "sourceLocale": "en-US",
        "elements": build_elements(web_texts, source="dom", prefix="web"),
    }
    st_web, web_resp = http_json("POST", "/api/v1/translate/elements", web_payload)
    web_elements = web_resp.get("elements", []) if isinstance(web_resp, dict) else []
    check(
        st_web == 200 and len(web_elements) == len(web_texts),
        f"Web Dashboard Reader POST /api/v1/translate/elements -> {st_web}, elements={len(web_elements)}/{len(web_texts)}, "
        f"normalizedLang={web_resp.get('normalizedLang')}, cacheHits={web_resp.get('cacheHits')}, "
        f"aiCalls={web_resp.get('aiCalls')}, latencyMs={web_resp.get('totalLatencyMs')}",
    )

    print("\n=== 1. Web Dashboard Reader (web-ops-dashboard / dom / es-ES) ===")
    for el in web_elements:
        print(
            f"  [{el.get('id')}] '{el.get('sourceText')}' -> '{el.get('translatedText')}' "
            f"(tier={el.get('sourceTier')}, source={el.get('source')}, glossary={el.get('glossaryApplied')})"
        )

    # ------------------------------------------------------------------
    # 2. Android APK Reader (appId="erp-mobile-apk", source="accessibility")
    # ------------------------------------------------------------------
    apk_texts = ["View Document", "Approve", "Save", "Purchase Order"]
    apk_payload = {
        "appId": "erp-mobile-apk",
        "localeTarget": "es-ES",
        "sourceLocale": "en-US",
        "elements": build_elements(apk_texts, source="accessibility", prefix="apk"),
    }
    st_apk, apk_resp = http_json("POST", "/api/v1/translate/elements", apk_payload)
    apk_elements = apk_resp.get("elements", []) if isinstance(apk_resp, dict) else []
    apk_cache_hits = apk_resp.get("cacheHits", -1) if isinstance(apk_resp, dict) else -1
    apk_ai_calls = apk_resp.get("aiCalls", -1) if isinstance(apk_resp, dict) else -1

    check(
        st_apk == 200 and len(apk_elements) == len(apk_texts),
        f"Android APK Reader POST /api/v1/translate/elements -> {st_apk}, elements={len(apk_elements)}/{len(apk_texts)}, "
        f"cacheHits={apk_cache_hits}, aiCalls={apk_ai_calls}, latencyMs={apk_resp.get('totalLatencyMs')}",
    )

    apk_by_src = {el.get("sourceText"): el for el in apk_elements}
    reused_terms = ["View Document", "Approve", "Save"]
    for term in reused_terms:
        el = apk_by_src.get(term, {})
        tier = el.get("sourceTier")
        check(
            tier in ("L1", "L2", "L3"),
            f"APK cross-app TM hit for '{term}': sourceTier={tier}, translated='{el.get('translatedText')}'",
        )

    check(
        apk_cache_hits >= 3 and apk_ai_calls == 0,
        f"APK cross-app reuse metrics: cacheHits={apk_cache_hits} (>= 3), aiCalls={apk_ai_calls} (== 0)",
    )

    # Verify translated texts match between Web Dashboard and Android APK
    web_by_src = {el.get("sourceText"): el for el in web_elements}
    for term in apk_texts:
        w_tr = web_by_src.get(term, {}).get("translatedText")
        a_tr = apk_by_src.get(term, {}).get("translatedText")
        check(
            bool(w_tr) and w_tr == a_tr,
            f"Cross-app consistency for '{term}': Web='{w_tr}' == APK='{a_tr}'",
        )

    print("\n=== 2. Android APK Reader (erp-mobile-apk / accessibility / es-ES) ===")
    for el in apk_elements:
        print(
            f"  [{el.get('id')}] '{el.get('sourceText')}' -> '{el.get('translatedText')}' "
            f"(tier={el.get('sourceTier')}, source={el.get('source')}, glossary={el.get('glossaryApplied')})"
        )

    # ------------------------------------------------------------------
    # 3. Admin Portal Verification
    # ------------------------------------------------------------------
    st_login, login_resp = http_json(
        "POST",
        "/api/v1/auth/login",
        {"username": "uat-cross-app-admin", "role": "Admin"},
    )
    token = login_resp.get("token", "") if isinstance(login_resp, dict) else ""
    check(st_login == 200 and bool(token), f"Admin login -> {st_login}, token_issued={bool(token)}")

    st_tm, tm_entries = http_json("GET", "/api/v1/tm", token=token)
    tm_list = tm_entries if isinstance(tm_entries, list) else []
    es_tm_by_src = {
        e.get("source_text"): e
        for e in tm_list
        if e.get("target_lang") == "es"
    }
    shared_found = [t for t in reused_terms if t in es_tm_by_src]
    check(
        st_tm == 200 and len(shared_found) == len(reused_terms),
        f"GET /api/v1/tm -> {st_tm}, total={len(tm_list)}, shared es entries found={shared_found}",
    )

    # Lock one shared entry (prefer one that is not yet Locked)
    target_entry = next(
        (es_tm_by_src[t] for t in reused_terms if t in es_tm_by_src and es_tm_by_src[t].get("status") != "Locked"),
        es_tm_by_src.get("View Document"),
    )
    locked_id = target_entry.get("id") if isinstance(target_entry, dict) else None
    if locked_id:
        encoded_id = urllib.parse.quote(str(locked_id), safe="")
        st_lock, lock_resp = http_json(
            "POST",
            f"/api/v1/tm/{encoded_id}/status",
            {"status": "Locked"},
            token=token,
        )
        check(
            st_lock == 200 and isinstance(lock_resp, dict) and lock_resp.get("status") == "Locked",
            f"POST /api/v1/tm/{locked_id}/status -> {st_lock}, status={lock_resp.get('status') if isinstance(lock_resp, dict) else lock_resp}",
        )
    else:
        failures.append("[FAIL] Could not find a shared TM entry to lock")

    st_metrics, metrics_resp = http_json("GET", "/api/v1/metrics", token=token)
    check(
        st_metrics == 200 and isinstance(metrics_resp, dict) and metrics_resp.get("total_requests", 0) >= 2,
        f"GET /api/v1/metrics -> {st_metrics}, total_requests={metrics_resp.get('total_requests') if isinstance(metrics_resp, dict) else None}, "
        f"cache_hit_rate={metrics_resp.get('cache_hit_rate') if isinstance(metrics_resp, dict) else None}",
    )

    st_audit, audit_resp = http_json("GET", "/api/v1/audit?limit=50", token=token)
    audit_list = audit_resp if isinstance(audit_resp, list) else []
    has_lock_audit = any(
        e.get("action") == "TM_STATUS_UPDATE"
        and (locked_id is None or e.get("resource_id") == locked_id)
        and "Locked" in str(e.get("details", ""))
        for e in audit_list
    )
    check(
        st_audit == 200 and has_lock_audit,
        f"GET /api/v1/audit -> {st_audit}, events={len(audit_list)}, has_lock_audit={has_lock_audit}",
    )

    print("\n=== 3. Admin Portal Verification Summary ===")
    for line in results:
        print(line)
    for line in failures:
        print(line)

    print(f"\nUAT Summary: {len(results)} passed, {len(failures)} failed.")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
