"""End-to-end verification test for English -> Chinese translation (Dict + Model + REST API)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.api.server import create_app  # noqa: E402
from src.engine.translator import CentralTranslator  # noqa: E402


def main() -> None:
    translator = CentralTranslator()
    app = create_app(translator=translator)
    client = app.test_client()

    health = client.get("/health")
    assert health.status_code == 200, f"Health failed: {health.status_code}"
    print("[HEALTH]", json.dumps(health.get_json(), ensure_ascii=False))

    # 1. Web Dashboard request (en -> zh-CN)
    web_payload = {
        "appId": "web-ops-dashboard",
        "localeSource": "en",
        "localeTarget": "zh-CN",
        "elements": [
            {"id": "btn_1", "text": "View Document", "source": "dom", "role": "button", "bounds": {"x": 10, "y": 10, "w": 140, "h": 36}},
            {"id": "btn_2", "text": "Quality Check", "source": "dom", "role": "button", "bounds": {"x": 160, "y": 10, "w": 140, "h": 36}},
            {"id": "btn_3", "text": "Dispatch Order", "source": "dom", "role": "button", "bounds": {"x": 310, "y": 10, "w": 140, "h": 36}},
            {"id": "btn_4", "text": "SAP GUI", "source": "dom", "role": "generic", "bounds": {"x": 10, "y": 60, "w": 120, "h": 32}},
            {"id": "btn_5", "text": "Employee EMP-1042", "source": "dom", "role": "generic", "bounds": {"x": 10, "y": 100, "w": 180, "h": 32}},
            {"id": "btn_6", "text": "Order", "source": "dom", "role": "button", "bounds": {"x": 10, "y": 140, "w": 90, "h": 32}},
            {"id": "th_1", "text": "Order", "source": "dom", "role": "table_header", "bounds": {"x": 110, "y": 140, "w": 90, "h": 32}},
        ],
    }
    resp_web = client.post("/translate", json=web_payload)
    assert resp_web.status_code == 200, resp_web.get_data(as_text=True)
    web_data = resp_web.get_json()
    print("\n[WEB DASHBOARD -> zh-CN]", f"totalLatencyMs={web_data['totalLatencyMs']}")
    for el in web_data["elements"]:
        print(f"  {el['sourceText']!r} ({el['role']}) -> {el['translatedText']!r} [tier={el['sourceTier']}, pii={el['piiMasked']}, gloss={el['glossaryApplied']}]")
        assert el["translatedText"].strip(), f"Empty translation for {el['sourceText']}"

    # Verify DNT & PII & Role disambiguation
    by_id = {e["id"]: e for e in web_data["elements"]}
    assert by_id["btn_4"]["translatedText"] == "SAP GUI", "SAP GUI DNT failed"
    assert "EMP-1042" in by_id["btn_5"]["translatedText"] and by_id["btn_5"]["piiMasked"], "PII preservation failed"
    assert by_id["btn_6"]["translatedText"] == "下单", f"Expected '下单' for button Order, got {by_id['btn_6']['translatedText']}"
    assert by_id["th_1"]["translatedText"] == "订单", f"Expected '订单' for table_header Order, got {by_id['th_1']['translatedText']}"

    # 2. Android APK request reusing Central TM L1 cache
    apk_payload = {
        "appId": "erp-mobile-apk",
        "localeSource": "en",
        "localeTarget": "zh-CN",
        "elements": [
            {"id": "apk_1", "text": "View Document", "source": "accessibility", "role": "button", "bounds": {"x": 120, "y": 440, "w": 180, "h": 42}},
            {"id": "apk_2", "text": "Quality Check", "source": "accessibility", "role": "button", "bounds": {"x": 120, "y": 500, "w": 180, "h": 42}},
            {"id": "apk_3", "text": "Dispatch Order", "source": "accessibility", "role": "button", "bounds": {"x": 120, "y": 560, "w": 180, "h": 42}},
        ],
    }
    resp_apk = client.post("/translate", json=apk_payload)
    assert resp_apk.status_code == 200
    apk_data = resp_apk.get_json()
    print(f"\n[ANDROID APK -> zh-CN] cacheHits={apk_data['cacheHits']}/3, totalLatencyMs={apk_data['totalLatencyMs']}")
    for el in apk_data["elements"]:
        print(f"  {el['sourceText']!r} -> {el['translatedText']!r} [tier={el['sourceTier']}]")
        assert el["sourceTier"] == "TM_L1", f"Expected TM_L1 reuse, got {el['sourceTier']}"

    print("\nALL END-TO-END TESTS PASSED!")


if __name__ == "__main__":
    main()
