"""Members 7 & 8 QA Suite: APK & Web Reading Plan (Unified Elements API).

Tests against the live Module 15 server (http://127.0.0.1:8015):
1. Locale normalization: hi-IN -> hi, es-ES -> es, ar-SA -> ar (direction="RTL"), de_DE -> de.
2. Glossary enforcement via /api/v1/translate/elements:
   - "Purchase Order" -> "Orden de Compra" (es-ES)
   - "SAP GUI" -> "SAP GUI" (DNT)
3. PII masking via /api/v1/translate/elements:
   - "EMP-9021" and "alice@acme.com" have piiMasked=True and are preserved intact.
4. Performance:
   - Server totalLatencyMs on cached /api/v1/translate/elements hits (< 20 ms avg).
"""

from __future__ import annotations

import json
import math
import os
import statistics
import time
import unittest
import urllib.error
import urllib.request
import uuid
from typing import Any

LIVE_BASE_URL = os.environ.get("MODULE15_SERVER_URL", "http://127.0.0.1:8015")


def _post_elements(
    app_id: str,
    locale_target: str,
    elements: list[dict[str, Any]],
    source_locale: str = "en",
    timeout: float = 10.0,
) -> tuple[int, dict[str, Any], float]:
    """POST to /api/v1/translate/elements and return (status, body_dict, client_ms)."""
    url = f"{LIVE_BASE_URL}/api/v1/translate/elements"
    payload = {
        "appId": app_id,
        "localeTarget": locale_target,
        "sourceLocale": source_locale,
        "elements": elements,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url=url,
        data=data,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            client_ms = round((time.perf_counter() - start) * 1000.0, 3)
            return resp.status, json.loads(raw), client_ms
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        client_ms = round((time.perf_counter() - start) * 1000.0, 3)
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw}
        return err.code, parsed, client_ms


def _make_element(
    elem_id: str,
    text: str,
    source: str = "dom",
    x: int = 20,
    y: int = 40,
    w: int = 200,
    h: int = 36,
) -> dict[str, Any]:
    return {
        "id": elem_id,
        "text": text,
        "bounds": {"x": x, "y": y, "w": w, "h": h},
        "source": source,
        "bgColor": "#FFFFFF",
        "textColor": "#1A1A1A",
    }


def _compute_stats(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    n = len(ordered)
    p95_idx = min(n - 1, max(0, math.ceil(0.95 * n) - 1))
    return {
        "min": round(ordered[0], 3),
        "avg": round(statistics.mean(ordered), 3),
        "p95": round(ordered[p95_idx], 3),
        "max": round(ordered[-1], 3),
    }


class TestApkWebQA(unittest.TestCase):
    """QA tests for /api/v1/translate/elements covering locale, glossary, PII, and performance."""

    @classmethod
    def setUpClass(cls) -> None:
        status, body, _ = _post_elements(
            app_id="qa-health-probe",
            locale_target="es-ES",
            elements=[_make_element("probe_1", "View Document", source="dom")],
        )
        if status != 200:
            raise RuntimeError(
                f"Live server at {LIVE_BASE_URL} returned HTTP {status} during probe: {body}"
            )

    def test_01_locale_normalization_and_rtl_direction(self) -> None:
        """Verify hi-IN->hi, es-ES->es, ar-SA->ar (direction=RTL), and de_DE->de."""
        cases = [
            ("hi-IN", "hi", "LTR", "dom"),
            ("es-ES", "es", "LTR", "accessibility"),
            ("ar-SA", "ar", "RTL", "dom"),
            ("de_DE", "de", "LTR", "accessibility"),
        ]
        for locale_target, expected_lang, expected_dir, source in cases:
            with self.subTest(locale=locale_target, source=source):
                status, data, client_ms = _post_elements(
                    app_id=f"qa-locale-{source}",
                    locale_target=locale_target,
                    elements=[
                        _make_element("btn_save", "Save Changes", source=source),
                        _make_element("lbl_home", "Dashboard", source=source, y=90),
                    ],
                )
                self.assertEqual(status, 200, f"Unexpected status for {locale_target}: {data}")
                self.assertEqual(data["localeTarget"], locale_target)
                self.assertEqual(data["normalizedLang"], expected_lang)
                self.assertEqual(len(data["elements"]), 2)
                for el in data["elements"]:
                    self.assertEqual(
                        el["direction"],
                        expected_dir,
                        f"Expected direction={expected_dir} for {locale_target}, got {el}",
                    )
                    self.assertTrue(el["translatedText"])
                print(
                    f"\n[LOCALE] {locale_target} -> {data['normalizedLang']} "
                    f"dir={data['elements'][0]['direction']} "
                    f"server_ms={data['totalLatencyMs']} client_ms={client_ms}",
                    flush=True,
                )

    def test_02_glossary_enforcement_purchase_order_and_sap_gui(self) -> None:
        """Verify 'Purchase Order' -> 'Orden de Compra' (es-ES) and 'SAP GUI' -> 'SAP GUI' (DNT)."""
        # Exact terms
        status, data, client_ms = _post_elements(
            app_id="qa-glossary-web",
            locale_target="es-ES",
            elements=[
                _make_element("el_po", "Purchase Order", source="dom", y=40),
                _make_element("el_sap", "SAP GUI", source="accessibility", y=90),
                _make_element(
                    "el_combo",
                    "Open Purchase Order in SAP GUI",
                    source="dom",
                    y=140,
                ),
            ],
        )
        self.assertEqual(status, 200, f"Glossary request failed: {data}")
        self.assertEqual(data["normalizedLang"], "es")

        by_id = {el["id"]: el for el in data["elements"]}

        po_el = by_id["el_po"]
        self.assertIn("Orden de Compra", po_el["translatedText"])
        self.assertTrue(po_el["glossaryApplied"], f"Expected glossaryApplied=True: {po_el}")

        sap_el = by_id["el_sap"]
        self.assertEqual(sap_el["translatedText"], "SAP GUI")
        self.assertTrue(sap_el["glossaryApplied"], f"Expected glossaryApplied=True: {sap_el}")

        combo_el = by_id["el_combo"]
        self.assertIn("Orden de Compra", combo_el["translatedText"])
        self.assertIn("SAP GUI", combo_el["translatedText"])
        self.assertTrue(combo_el["glossaryApplied"], f"Expected glossaryApplied=True: {combo_el}")

        print(
            f"\n[GLOSSARY es-ES] PO='{po_el['translatedText']}' | "
            f"SAP='{sap_el['translatedText']}' | Combo='{combo_el['translatedText']}' "
            f"server_ms={data['totalLatencyMs']} client_ms={client_ms}",
            flush=True,
        )

    def test_03_pii_masking_emp_id_and_email(self) -> None:
        """Verify EMP-9021 and alice@acme.com have piiMasked=True and are preserved intact."""
        status, data, client_ms = _post_elements(
            app_id="qa-pii-security",
            locale_target="es-ES",
            elements=[
                _make_element("el_emp", "Employee EMP-9021 profile", source="accessibility", y=40),
                _make_element("el_email", "Contact alice@acme.com for access", source="dom", y=90),
                _make_element("el_clean", "View Document", source="dom", y=140),
            ],
        )
        self.assertEqual(status, 200, f"PII request failed: {data}")
        by_id = {el["id"]: el for el in data["elements"]}

        emp_el = by_id["el_emp"]
        self.assertTrue(emp_el["piiMasked"], f"Expected piiMasked=True for EMP-9021: {emp_el}")
        self.assertIn("EMP-9021", emp_el["translatedText"])

        email_el = by_id["el_email"]
        self.assertTrue(
            email_el["piiMasked"], f"Expected piiMasked=True for alice@acme.com: {email_el}"
        )
        self.assertIn("alice@acme.com", email_el["translatedText"])

        clean_el = by_id["el_clean"]
        self.assertFalse(clean_el["piiMasked"], f"Expected piiMasked=False for clean text: {clean_el}")

        print(
            f"\n[PII] EMP='{emp_el['translatedText']}' (masked={emp_el['piiMasked']}) | "
            f"EMAIL='{email_el['translatedText']}' (masked={email_el['piiMasked']}) "
            f"server_ms={data['totalLatencyMs']} client_ms={client_ms}",
            flush=True,
        )

    def test_04_cached_elements_server_latency_under_20ms(self) -> None:
        """Measure server totalLatencyMs on cached /api/v1/translate/elements hits (< 20 ms avg)."""
        tag = uuid.uuid4().hex[:8]
        elements = [
            _make_element("perf_1", f"Approve Invoice {tag}", source="dom", y=40),
            _make_element("perf_2", f"Reject Expense {tag}", source="accessibility", y=90),
            _make_element("perf_3", f"Download Report {tag}", source="dom", y=140),
            _make_element("perf_4", f"Submit Timesheet {tag}", source="accessibility", y=190),
        ]

        # Warm-up call to populate Central TM cache
        warm_status, warm_data, warm_client_ms = _post_elements(
            app_id="qa-perf-warmup",
            locale_target="es-ES",
            elements=elements,
        )
        self.assertEqual(warm_status, 200, f"Warm-up failed: {warm_data}")

        # Measure 20 cached iterations across Web & APK appIds
        server_latencies: list[float] = []
        client_latencies: list[float] = []
        iterations = 20

        for i in range(iterations):
            app_id = "qa-perf-web" if i % 2 == 0 else "qa-perf-apk"
            status, data, client_ms = _post_elements(
                app_id=app_id,
                locale_target="es-ES",
                elements=elements,
            )
            self.assertEqual(status, 200, f"Iteration {i} failed: {data}")
            self.assertEqual(
                data["cacheHits"],
                len(elements),
                f"Expected all {len(elements)} elements to hit cache on iter {i}: {data}",
            )
            self.assertEqual(data["aiCalls"], 0, f"Expected 0 AI calls on cached hit: {data}")
            server_latencies.append(float(data["totalLatencyMs"]))
            client_latencies.append(client_ms)

        srv_stats = _compute_stats(server_latencies)
        cli_stats = _compute_stats(client_latencies)
        print(
            f"\n[PERF CACHED] warm_server={warm_data['totalLatencyMs']}ms warm_client={warm_client_ms}ms | "
            f"server totalLatencyMs (n={iterations}): min={srv_stats['min']}ms avg={srv_stats['avg']}ms "
            f"p95={srv_stats['p95']}ms max={srv_stats['max']}ms | "
            f"client round-trip avg={cli_stats['avg']}ms p95={cli_stats['p95']}ms",
            flush=True,
        )
        self.assertLess(
            srv_stats["avg"],
            20.0,
            f"Average server totalLatencyMs {srv_stats['avg']} ms exceeded 20 ms target",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
