"""Member 8 QA Suite: Linguistic, RTL/LTR Layout, Security/PII, and Live RBAC Tests."""

from __future__ import annotations

import json
import sys
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from PIL import Image

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core_engine.server import create_app
from overlay_engine.renderer import OverlayRenderer, build_overlay_commands
from shared_contracts import BoundingBox, FrameDeltaRequest, TextBlock, WindowContext
from translation_core.ai_orchestrator import AIOrchestrator, AITranslationResult
from translation_core.glossary import GlossaryEnforcer
from translation_core.pii_redactor import PIIRedactor
from translation_core.pipeline import TranslationPipeline
from translation_core.tm_store import CentralTMStore

LIVE_BASE_URL = "http://127.0.0.1:8015"


def _http_json(
    method: str,
    path: str,
    body: dict[str, Any] | list[Any] | None = None,
    token: str | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, Any] | list[Any] | str, float]:
    """Perform an HTTP JSON request against LIVE_BASE_URL and return (status, parsed_body, latency_ms)."""
    url = f"{LIVE_BASE_URL}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers: dict[str, str] = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url=url, data=data, headers=headers, method=method)
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            try:
                parsed: Any = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                parsed = raw
            return resp.status, parsed, latency_ms
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = raw
        return err.code, parsed, latency_ms


def _make_pipeline() -> TranslationPipeline:
    """Create an isolated in-memory TranslationPipeline for deterministic tests."""
    return TranslationPipeline(
        pii_redactor=PIIRedactor(),
        glossary=GlossaryEnforcer(db_path=":memory:", seed_defaults=True),
        tm_store=CentralTMStore(db_path=":memory:"),
        ai_orchestrator=AIOrchestrator(),
        db_path=":memory:",
    )


def _make_block(block_id: str, text: str, x: int = 10, y: int = 10, w: int = 260, h: int = 44) -> TextBlock:
    return TextBlock(
        block_id=block_id,
        text=text,
        bbox=BoundingBox(x=x, y=y, width=w, height=h),
        font_size=14,
        text_color="#111111",
        bg_color="#FFFFFF",
    )


class _SpyAIOrchestrator(AIOrchestrator):
    """Captures exact prompts sent to AIOrchestrator.translate for PII leak verification."""

    def __init__(self) -> None:
        super().__init__()
        self.observed_inputs: list[str] = []

    def translate(
        self,
        text: str,
        target_lang: str,
        source_lang: str = "en",
        **kwargs: Any,
    ) -> AITranslationResult:
        self.observed_inputs.append(text)
        return super().translate(text, target_lang=target_lang, source_lang=source_lang, **kwargs)


class TestEnterpriseGlossaryQA(unittest.TestCase):
    """1. Enterprise Glossary enforcement: DNT terms and Forced Terms across apps."""

    def test_dnt_terms_remain_untranslated_in_pipeline(self) -> None:
        pipeline = _make_pipeline()
        for lang in ("es", "de", "fr", "hi", "ar"):
            for app in ("SAP GUI", "Chrome", "Workday"):
                blk = _make_block(
                    f"dnt-{lang}-{app}",
                    "Open SAP GUI for ACME Corp",
                )
                result = pipeline.translate_block(blk, target_lang=lang, app_context=app)
                self.assertTrue(result.glossary_applied, f"Expected glossary_applied=True for {lang}/{app}")
                self.assertIn("SAP GUI", result.translated_text)
                self.assertIn("ACME Corp", result.translated_text)

    def test_forced_terms_enforced_across_apps(self) -> None:
        pipeline = _make_pipeline()
        for app in ("SAP GUI", "Excel", "Salesforce", "Chrome"):
            blk = _make_block(f"forced-es-{app}", "Approve Purchase Order")
            result = pipeline.translate_block(blk, target_lang="es", app_context=app)
            self.assertTrue(result.glossary_applied)
            self.assertIn("Orden de Compra", result.translated_text)
            self.assertNotIn("Purchase Order", result.translated_text)

    def test_forced_terms_de_and_fr(self) -> None:
        pipeline = _make_pipeline()
        de_res = pipeline.translate_block(_make_block("po-de", "Purchase Order"), target_lang="de")
        fr_res = pipeline.translate_block(_make_block("po-fr", "Purchase Order"), target_lang="fr")
        self.assertEqual(de_res.translated_text, "Bestellung")
        self.assertEqual(de_res.source_tier, "GLOSSARY")
        self.assertEqual(fr_res.translated_text, "Bon de commande")
        self.assertEqual(fr_res.source_tier, "GLOSSARY")

    def test_live_server_glossary_enforcement_across_apps(self) -> None:
        for app_name in ("SAP GUI", "Chrome"):
            payload = {
                "window": {
                    "window_id": f"qa-gloss-{app_name.lower().replace(' ', '-')}",
                    "app_name": app_name,
                    "process_name": "qa.exe",
                    "title": f"{app_name} - Procurement",
                    "dpi_scale": 1.0,
                    "adapter_type": "visual",
                },
                "target_lang": "es",
                "source_lang": "en",
                "blocks": [
                    {
                        "block_id": "g1",
                        "text": "SAP GUI Purchase Order for ACME Corp",
                        "bbox": {"x": 20, "y": 20, "width": 320, "height": 40},
                    }
                ],
                "frame_hash": f"qa-gloss-{uuid.uuid4().hex[:8]}",
            }
            status, body, latency_ms = _http_json("POST", "/api/v1/translate/delta", body=payload)
            self.assertEqual(status, 200, f"Unexpected status {status}: {body}")
            self.assertIsInstance(body, dict)
            block = body["blocks"][0]
            self.assertTrue(block["glossary_applied"])
            self.assertIn("SAP GUI", block["translated_text"])
            self.assertIn("ACME Corp", block["translated_text"])
            self.assertIn("Orden de Compra", block["translated_text"])
            self.assertLess(latency_ms, 2000.0)

    def test_inprocess_flask_app_translate_delta_executes_pipeline(self) -> None:
        app = create_app(db_path=":memory:")
        client = app.test_client()
        resp = client.post(
            "/api/v1/translate/delta",
            json={
                "window": {
                    "window_id": "qa-inproc",
                    "app_name": "SAP GUI",
                    "process_name": "saplogon.exe",
                    "title": "SAP GUI",
                    "dpi_scale": 1.0,
                    "adapter_type": "visual",
                },
                "target_lang": "es",
                "source_lang": "en",
                "blocks": [
                    {
                        "block_id": "b1",
                        "text": "Purchase Order",
                        "bbox": {"x": 10, "y": 10, "width": 200, "height": 40},
                    }
                ],
                "frame_hash": "inproc-1",
            },
        )
        self.assertEqual(resp.status_code, 200, f"In-process /api/v1/translate/delta failed: {resp.get_json()}")
        data = resp.get_json()
        self.assertTrue(data["blocks"][0]["glossary_applied"])
        self.assertEqual(data["blocks"][0]["translated_text"], "Orden de Compra")


class TestTranslationQualityAndRTLQA(unittest.TestCase):
    """2. Translation quality & RTL/LTR layout integrity."""

    def test_direction_rtl_for_ar_and_ltr_for_es_hi_de_fr(self) -> None:
        pipeline = _make_pipeline()
        ar_res = pipeline.translate_block(_make_block("dir-ar", "Save"), target_lang="ar")
        self.assertEqual(ar_res.direction, "RTL")
        self.assertTrue(ar_res.translated_text.strip())

        for lang in ("es", "hi", "de", "fr"):
            res = pipeline.translate_block(_make_block(f"dir-{lang}", "Save"), target_lang=lang)
            self.assertEqual(res.direction, "LTR", f"Expected LTR for {lang}")
            self.assertTrue(res.translated_text.strip())

    def test_overlay_renderer_renders_rtl_and_ltr_cleanly(self) -> None:
        pipeline = _make_pipeline()
        ar_block = pipeline.translate_block(
            _make_block("rtl-1", "Dashboard", x=20, y=20, w=240, h=48),
            target_lang="ar",
        )
        es_block = pipeline.translate_block(
            _make_block("ltr-1", "Dashboard", x=20, y=90, w=240, h=48),
            target_lang="es",
        )

        self.assertEqual(ar_block.direction, "RTL")
        self.assertEqual(es_block.direction, "LTR")

        commands = build_overlay_commands([ar_block, es_block], dpi_scale=1.0)
        self.assertEqual(len(commands), 2)
        self.assertEqual(commands[0]["direction"], "RTL")
        self.assertEqual(commands[0]["alignment"], "right")
        self.assertEqual(commands[1]["direction"], "LTR")
        self.assertEqual(commands[1]["alignment"], "left")

        base = Image.new("RGB", (320, 180), (255, 255, 255))
        renderer = OverlayRenderer()
        rendered = renderer.render(base, [ar_block, es_block], dpi_scale=1.0)
        self.assertEqual(rendered.size, (320, 180))
        self.assertEqual(rendered.mode, "RGB")

        # Verify RTL region has rendered ink pixels (not left completely blank).
        rtl_crop = rendered.crop((20, 20, 260, 68))
        pixels = rtl_crop.get_flattened_data() if hasattr(rtl_crop, "get_flattened_data") else rtl_crop.getdata()
        non_white_pixels = sum(1 for px in pixels if px != (255, 255, 255))
        self.assertGreater(non_white_pixels, 0, "Expected RTL overlay text pixels to be rendered")

    def test_live_server_rtl_and_ltr_directions(self) -> None:
        for lang, expected_dir in (("ar", "RTL"), ("es", "LTR"), ("hi", "LTR"), ("de", "LTR"), ("fr", "LTR")):
            payload = {
                "window": {
                    "window_id": f"qa-dir-{lang}",
                    "app_name": "Chrome",
                    "process_name": "chrome.exe",
                    "title": "Portal",
                    "dpi_scale": 1.0,
                    "adapter_type": "dom",
                },
                "target_lang": lang,
                "source_lang": "en",
                "blocks": [
                    {
                        "block_id": "d1",
                        "text": "View Document",
                        "bbox": {"x": 10, "y": 10, "width": 200, "height": 40},
                    }
                ],
                "frame_hash": f"qa-dir-{lang}-{uuid.uuid4().hex[:6]}",
            }
            status, body, _ = _http_json("POST", "/api/v1/translate/delta", body=payload)
            self.assertEqual(status, 200)
            self.assertEqual(body["blocks"][0]["direction"], expected_dir)


class TestSecurityAndPIIQA(unittest.TestCase):
    """3. Security & PII masking before AI calls and accurate restoration."""

    _PII_SAMPLES = [
        ("email", "Contact alice.smith@acme-corp.com for invoice"),
        ("phone_intl", "Call +1-555-234-5678 immediately"),
        ("phone_us", "Support line (415) 555-0199"),
        ("ssn", "Employee SSN 123-45-6789 on file"),
        ("bearer_token", "Auth Bearer eyJhbGciOiJIUzI1NiJ9.payload123456"),
        ("sk_token", "Key sk-proj1234567890abcdef"),
        ("emp_id", "Record EMP-12345 approved"),
        ("ord_id", "Track ORD-9981 status"),
    ]

    def test_pii_redactor_masks_and_restores_all_categories(self) -> None:
        redactor = PIIRedactor()
        for label, sample in self._PII_SAMPLES:
            masked, mapping, had_pii = redactor.mask(sample)
            self.assertTrue(had_pii, f"Expected had_pii=True for {label}: {sample}")
            self.assertTrue(mapping, f"Expected non-empty mapping for {label}")
            self.assertIn("{{PII_0}}", masked)
            for original_val in mapping.values():
                self.assertNotIn(original_val, masked, f"Raw PII leaked in masked text for {label}")
            restored = redactor.unmask(masked, mapping)
            self.assertEqual(restored, sample, f"Failed round-trip restoration for {label}")

    def test_pipeline_masks_before_ai_and_never_stores_raw_pii_in_tm(self) -> None:
        spy_ai = _SpyAIOrchestrator()
        tm_store = CentralTMStore(db_path=":memory:")
        pipeline = TranslationPipeline(
            pii_redactor=PIIRedactor(),
            glossary=GlossaryEnforcer(db_path=":memory:", seed_defaults=True),
            tm_store=tm_store,
            ai_orchestrator=spy_ai,
            db_path=":memory:",
        )

        sensitive_values = [
            "alice.smith@acme-corp.com",
            "+1-555-234-5678",
            "123-45-6789",
            "sk-proj1234567890abcdef",
            "EMP-12345",
            "ORD-9981",
        ]
        source = (
            "Save EMP-12345 ORD-9981 alice.smith@acme-corp.com "
            "+1-555-234-5678 123-45-6789 sk-proj1234567890abcdef"
        )
        result = pipeline.translate_block(_make_block("pii-1", source), target_lang="es")

        self.assertTrue(result.pii_masked)
        self.assertEqual(len(spy_ai.observed_inputs), 1)
        ai_prompt = spy_ai.observed_inputs[0]
        self.assertIn("{{PII_0}}", ai_prompt)

        for secret in sensitive_values:
            self.assertNotIn(secret, ai_prompt, f"Raw PII '{secret}' reached AIOrchestrator!")
            self.assertIn(secret, result.translated_text, f"PII '{secret}' missing from final output!")

        tm_entries = tm_store.list_entries()
        self.assertGreaterEqual(len(tm_entries), 1)
        for entry in tm_entries:
            for secret in sensitive_values:
                self.assertNotIn(secret, entry.source_text, f"Raw PII '{secret}' stored in TM source_text!")
                self.assertNotIn(secret, entry.translated_text, f"Raw PII '{secret}' stored in TM translated_text!")

    def test_live_server_pii_masking_and_restoration(self) -> None:
        payload = {
            "window": {
                "window_id": "qa-pii-live",
                "app_name": "Workday",
                "process_name": "chrome.exe",
                "title": "Employee Record",
                "dpi_scale": 1.0,
                "adapter_type": "dom",
            },
            "target_lang": "es",
            "source_lang": "en",
            "blocks": [
                {
                    "block_id": "pii-live-1",
                    "text": "Invoice EMP-12345 ORD-9981 alice@acme.com 123-45-6789 +1-555-234-5678 sk-secret12345678",
                    "bbox": {"x": 10, "y": 10, "width": 400, "height": 40},
                }
            ],
            "frame_hash": f"qa-pii-{uuid.uuid4().hex[:8]}",
        }
        status, body, _ = _http_json("POST", "/api/v1/translate/delta", body=payload)
        self.assertEqual(status, 200)
        blk = body["blocks"][0]
        self.assertTrue(blk["pii_masked"])
        for token in ("EMP-12345", "ORD-9981", "alice@acme.com", "123-45-6789", "+1-555-234-5678", "sk-secret12345678"):
            self.assertIn(token, blk["translated_text"])


class TestLiveServerRBACQA(unittest.TestCase):
    """4. RBAC enforcement on live server (http://127.0.0.1:8015)."""

    @classmethod
    def setUpClass(cls) -> None:
        status, body, _ = _http_json("GET", "/health")
        if status != 200:
            raise RuntimeError(f"Live server at {LIVE_BASE_URL} not healthy: {status} {body}")
        cls.tokens: dict[str, str] = {}
        for role in ("Admin", "Reviewer", "AppOwner", "Agent"):
            st, resp, _ = _http_json(
                "POST",
                "/api/v1/auth/login",
                body={"username": f"qa_{role.lower()}", "role": role},
            )
            if st != 200 or "token" not in resp:
                raise RuntimeError(f"Failed to obtain token for {role}: {st} {resp}")
            cls.tokens[role] = resp["token"]

    def test_unauthenticated_requests_return_401(self) -> None:
        protected_calls = [
            ("POST", "/api/v1/glossary", {"source_term": "Unauth", "target_lang": "es", "rule_type": "DNT"}),
            ("DELETE", "/api/v1/glossary/nonexistent-id", None),
            ("POST", "/api/v1/tm/nonexistent-id/status", {"status": "Approved"}),
            ("POST", "/api/v1/tm/import", []),
            ("POST", "/api/v1/languages", {"code": "ja", "enabled": True}),
            ("POST", "/api/v1/models", {"provider": "gemini", "model": "gemini-2.5-flash"}),
        ]
        for method, path, body in protected_calls:
            status, _, _ = _http_json(method, path, body=body, token=None)
            self.assertEqual(status, 401, f"Expected 401 for unauthenticated {method} {path}, got {status}")

    def test_app_owner_forbidden_on_glossary_and_tm_status_403(self) -> None:
        app_owner_token = self.tokens["AppOwner"]
        st_post_gloss, _, _ = _http_json(
            "POST",
            "/api/v1/glossary",
            body={"source_term": "QABlocked", "target_lang": "es", "rule_type": "DNT"},
            token=app_owner_token,
        )
        self.assertEqual(st_post_gloss, 403)

        st_del_gloss, _, _ = _http_json(
            "DELETE",
            "/api/v1/glossary/gloss-dnt-sap-gui",
            token=app_owner_token,
        )
        self.assertEqual(st_del_gloss, 403)

        st_tm, _, _ = _http_json(
            "POST",
            "/api/v1/tm/any-entry-id/status",
            body={"status": "Approved"},
            token=app_owner_token,
        )
        self.assertEqual(st_tm, 403)

    def test_admin_and_reviewer_succeed_on_glossary_and_tm_status(self) -> None:
        # Seed a TM entry via /api/v1/tm/import using Admin token so we can test TM status transitions.
        tm_entry_id = f"qa-tm-{uuid.uuid4().hex[:8]}"
        unique_phrase = f"QA RBAC Check {uuid.uuid4().hex[:8]}"
        st_import, import_body, lat_import = _http_json(
            "POST",
            "/api/v1/tm/import",
            body=[
                {
                    "id": tm_entry_id,
                    "source_text": unique_phrase,
                    "normalized_text": unique_phrase.lower(),
                    "source_lang": "en",
                    "target_lang": "es",
                    "translated_text": f"[es] {unique_phrase}",
                    "status": "Auto-Translated",
                    "app_context": "QAApp",
                }
            ],
            token=self.tokens["Admin"],
        )
        self.assertEqual(st_import, 201, f"TM import failed: {st_import} {import_body}")
        self.assertLess(lat_import, 2000.0)

        for role in ("Admin", "Reviewer"):
            token = self.tokens[role]
            rule_id = f"qa-rule-{role.lower()}-{uuid.uuid4().hex[:6]}"

            # Create glossary rule -> 201
            st_create, created, lat_create = _http_json(
                "POST",
                "/api/v1/glossary",
                body={
                    "id": rule_id,
                    "source_term": f"QATerm-{role}",
                    "target_lang": "es",
                    "target_term": f"TerminoQA-{role}",
                    "rule_type": "FORCED",
                    "domain": "qa",
                    "active": True,
                },
                token=token,
            )
            self.assertEqual(st_create, 201, f"{role} POST /api/v1/glossary returned {st_create}: {created}")
            self.assertLess(lat_create, 2000.0)

            # Delete glossary rule -> 200 (cleanup)
            st_del, deleted, lat_del = _http_json(
                "DELETE",
                f"/api/v1/glossary/{rule_id}",
                token=token,
            )
            self.assertEqual(st_del, 200, f"{role} DELETE /api/v1/glossary returned {st_del}: {deleted}")
            self.assertTrue(deleted.get("deleted"))
            self.assertLess(lat_del, 2000.0)

            # Update TM status -> 200
            target_status = "Approved" if role == "Admin" else "Locked"
            st_tm, updated_tm, lat_tm = _http_json(
                "POST",
                f"/api/v1/tm/{tm_entry_id}/status",
                body={"status": target_status},
                token=token,
            )
            self.assertEqual(st_tm, 200, f"{role} POST /api/v1/tm/{tm_entry_id}/status returned {st_tm}: {updated_tm}")
            self.assertEqual(updated_tm["status"], target_status)
            self.assertLess(lat_tm, 2000.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
