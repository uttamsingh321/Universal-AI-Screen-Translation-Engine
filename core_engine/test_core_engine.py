"""Unit tests for Module 15 Core Engine."""

from __future__ import annotations

import base64
import io
import os
import tempfile
import unittest

from flask import Flask, jsonify
from PIL import Image

from core_engine.adapters import AdapterRegistry, FallbackVisualAdapter
from core_engine.audit import AuditLogger, ObservabilityStore
from core_engine.auth import RBACManager
from core_engine.server import create_app
from shared_contracts import BoundingBox, PlatformAdapter, TextBlock, WindowContext


class _DummyDOMAdapter(PlatformAdapter):
    @property
    def adapter_name(self) -> str:
        return "dom_accelerator"

    def supports_window(self, window: WindowContext) -> bool:
        return window.adapter_type == "dom" or window.process_name.lower() == "chrome.exe"

    def extract_blocks(
        self, window: WindowContext, frame_bytes: bytes | None = None
    ) -> list[TextBlock]:
        return [
            TextBlock(
                block_id="dom-1",
                text="Submit",
                bbox=BoundingBox(x=10, y=20, width=80, height=30),
            )
        ]


class TestAdapterRegistry(unittest.TestCase):
    def test_selects_specialized_then_falls_back_to_visual(self) -> None:
        registry = AdapterRegistry()
        visual = FallbackVisualAdapter()
        dom = _DummyDOMAdapter()
        registry.register(visual)
        registry.register(dom)

        chrome_win = WindowContext(
            window_id="w-1",
            app_name="Chrome",
            process_name="chrome.exe",
            title="Portal",
            adapter_type="dom",
        )
        selected = registry.select_adapter(chrome_win)
        self.assertEqual(selected.adapter_name, "dom_accelerator")

        notepad_win = WindowContext(
            window_id="w-2",
            app_name="Notepad",
            process_name="notepad.exe",
            title="Notes",
            adapter_type="visual",
        )
        fallback = registry.select_adapter(notepad_win)
        self.assertEqual(fallback.adapter_name, "universal_visual")

    def test_raises_when_no_adapter_and_no_fallback(self) -> None:
        registry = AdapterRegistry()
        win = WindowContext(
            window_id="w-3",
            app_name="App",
            process_name="app.exe",
            title="Main",
        )
        with self.assertRaises(LookupError):
            registry.select_adapter(win)


class TestRBACManager(unittest.TestCase):
    def setUp(self) -> None:
        self.rbac = RBACManager(secret="unit-test-secret-key-32-bytes-long!!")

    def test_issue_and_verify_token(self) -> None:
        token = self.rbac.issue_token("alice", "Admin")
        claims = self.rbac.verify_token(token)
        self.assertEqual(claims["sub"], "alice")
        self.assertEqual(claims["role"], "Admin")

    def test_invalid_role_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.rbac.issue_token("bob", "SuperUser")

    def test_require_role_decorator(self) -> None:
        app = Flask(__name__)

        @app.get("/protected")
        @self.rbac.require_role("Admin", "Reviewer")
        def protected() -> object:
            return jsonify({"ok": True})

        client = app.test_client()

        # Missing token -> 401
        resp_no_auth = client.get("/protected")
        self.assertEqual(resp_no_auth.status_code, 401)

        # Agent role -> 403
        agent_tok = self.rbac.issue_token("agent-1", "Agent")
        resp_forbidden = client.get(
            "/protected", headers={"Authorization": f"Bearer {agent_tok}"}
        )
        self.assertEqual(resp_forbidden.status_code, 403)

        # Reviewer role -> 200
        rev_tok = self.rbac.issue_token("rev-1", "Reviewer")
        resp_ok = client.get(
            "/protected", headers={"Authorization": f"Bearer {rev_tok}"}
        )
        self.assertEqual(resp_ok.status_code, 200)


class TestAuditAndObservability(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self.tmpdir.name, "test_m15.db")
        self.audit = AuditLogger(db_path=self.db_path)
        self.obs = ObservabilityStore(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_audit_record_and_query(self) -> None:
        ev = self.audit.record(
            actor="alice",
            role="Admin",
            action="GLOSSARY_UPSERT",
            resource_type="glossary_rule",
            resource_id="rule-1",
            details="test detail",
        )
        events = self.audit.list_events(actor="alice")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].id, ev.id)
        self.assertEqual(events[0].action, "GLOSSARY_UPSERT")

    def test_observability_store_operations(self) -> None:
        self.obs.log_error("ERROR", "test_src", "Something failed", "trace")
        logs = self.obs.list_logs(level="ERROR")
        self.assertEqual(len(logs), 1)

        self.obs.record_heartbeat("agent-99", app_name="SAP", process_name="saplogon.exe")
        agents = self.obs.list_agents()
        self.assertEqual(len(agents), 1)
        self.assertTrue(agents[0]["is_online"])

        self.obs.record_metric(
            window_id="w-1",
            target_lang="es",
            block_count=10,
            cache_hits=7,
            ai_calls=3,
            total_latency_ms=42.5,
            app_name="SAP",
        )
        summary = self.obs.get_metrics_summary()
        self.assertEqual(summary["total_requests"], 1)
        self.assertEqual(summary["total_blocks"], 10)
        self.assertEqual(summary["total_cache_hits"], 7)
        self.assertAlmostEqual(summary["cache_hit_rate"], 0.7)


class TestServerEndpoints(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self.tmpdir.name, "server_test.db")
        self.app = create_app(
            db_path=self.db_path,
            jwt_secret="server-test-secret-key-32-bytes-long!!",
        )
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_health_and_auth_and_glossary_rbac(self) -> None:
        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.get_json()["status"], "ok")

        # Unauthenticated glossary write -> 401
        unauth = self.client.post(
            "/api/v1/glossary",
            json={"source_term": "SAP", "target_lang": "es", "rule_type": "DNT"},
        )
        self.assertEqual(unauth.status_code, 401)

        # Login as Agent -> 403 on glossary write
        login_agent = self.client.post(
            "/api/v1/auth/login", json={"username": "win-agent", "role": "Agent"}
        )
        self.assertEqual(login_agent.status_code, 200)
        agent_token = login_agent.get_json()["token"]
        forbidden = self.client.post(
            "/api/v1/glossary",
            headers={"Authorization": f"Bearer {agent_token}"},
            json={"source_term": "SAP", "target_lang": "es", "rule_type": "DNT"},
        )
        self.assertEqual(forbidden.status_code, 403)

        # Login as Admin -> 201 on glossary write
        login_admin = self.client.post(
            "/api/v1/auth/login", json={"username": "admin1", "role": "Admin"}
        )
        self.assertEqual(login_admin.status_code, 200)
        admin_token = login_admin.get_json()["token"]
        created = self.client.post(
            "/api/v1/glossary",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"source_term": "SAP", "target_lang": "es", "rule_type": "DNT"},
        )
        self.assertEqual(created.status_code, 201)
        rule_id = created.get_json()["id"]

        listed = self.client.get("/api/v1/glossary")
        self.assertEqual(listed.status_code, 200)
        rule_ids = [r["id"] for r in listed.get_json()]
        self.assertIn(rule_id, rule_ids)

        deleted = self.client.delete(
            f"/api/v1/glossary/{rule_id}",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        self.assertEqual(deleted.status_code, 200)

    def test_translate_delta_and_frame_and_observability(self) -> None:
        delta_resp = self.client.post(
            "/api/v1/translate/delta",
            json={
                "window": {
                    "window_id": "win-100",
                    "app_name": "DemoApp",
                    "process_name": "demo.exe",
                    "title": "Dashboard",
                },
                "target_lang": "fr",
                "blocks": [
                    {
                        "block_id": "b1",
                        "text": "Save Changes",
                        "bbox": {"x": 10, "y": 10, "width": 100, "height": 24},
                    }
                ],
            },
        )
        self.assertEqual(delta_resp.status_code, 200)
        data = delta_resp.get_json()
        self.assertEqual(data["window_id"], "win-100")
        self.assertEqual(len(data["blocks"]), 1)

        img = Image.new("RGB", (120, 40), color=(255, 255, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        valid_png_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        frame_resp = self.client.post(
            "/api/v1/translate/frame",
            json={
                "window": {
                    "window_id": "win-101",
                    "app_name": "DemoApp",
                    "process_name": "demo.exe",
                    "title": "Dashboard",
                },
                "target_lang": "de",
                "image_base64": valid_png_b64,
            },
        )
        self.assertEqual(frame_resp.status_code, 200)
        self.assertIn("overlay_image_base64", frame_resp.get_json())

        metrics = self.client.get("/api/v1/metrics")
        self.assertEqual(metrics.status_code, 200)
        self.assertEqual(metrics.get_json()["total_requests"], 2)

    def test_translate_elements_locale_normalization_and_cross_app_tm_reuse(self) -> None:
        # 1. Invalid payload -> 400
        bad_resp = self.client.post("/api/v1/translate/elements", json={"appId": "only-app"})
        self.assertEqual(bad_resp.status_code, 400)

        # 2. Web Dashboard request with BCP-47 locale "hi-IN"
        web_resp = self.client.post(
            "/api/v1/translate/elements",
            json={
                "appId": "web-erp-dashboard",
                "localeTarget": "hi-IN",
                "elements": [
                    {
                        "id": "nav_view_doc",
                        "text": "View Document",
                        "bounds": {"x": 20, "y": 40, "w": 160, "h": 36},
                        "source": "dom",
                        "bgColor": "#FFFFFF",
                        "textColor": "#1A1A1A",
                    }
                ],
            },
        )
        self.assertEqual(web_resp.status_code, 200)
        web_data = web_resp.get_json()
        self.assertEqual(web_data["appId"], "web-erp-dashboard")
        self.assertEqual(web_data["localeTarget"], "hi-IN")
        self.assertEqual(web_data["normalizedLang"], "hi")
        self.assertEqual(len(web_data["elements"]), 1)
        self.assertEqual(web_data["elements"][0]["source"], "dom")
        self.assertEqual(web_data["elements"][0]["bounds"], {"x": 20, "y": 40, "w": 160, "h": 36})
        self.assertEqual(web_data["aiCalls"], 1)
        self.assertEqual(web_data["cacheHits"], 0)
        first_translated = web_data["elements"][0]["translatedText"]
        self.assertTrue(first_translated)

        # 3. Android APK request for the same string -> should hit Central TM!
        apk_resp = self.client.post(
            "/api/v1/translate/elements",
            json={
                "appId": "erp-mobile-apk",
                "localeTarget": "hi",
                "elements": [
                    {
                        "id": "btn_view_doc",
                        "text": "View Document",
                        "bounds": {"x": 120, "y": 440, "w": 180, "h": 42},
                        "source": "accessibility",
                        "bgColor": "#F5F5F5",
                        "textColor": "#111111",
                    }
                ],
            },
        )
        self.assertEqual(apk_resp.status_code, 200)
        apk_data = apk_resp.get_json()
        self.assertEqual(apk_data["appId"], "erp-mobile-apk")
        self.assertEqual(apk_data["normalizedLang"], "hi")
        self.assertEqual(apk_data["cacheHits"], 1)
        self.assertEqual(apk_data["aiCalls"], 0)
        self.assertIn(apk_data["elements"][0]["sourceTier"], ("L1", "L2", "L3"))
        self.assertEqual(apk_data["elements"][0]["source"], "accessibility")
        self.assertEqual(apk_data["elements"][0]["translatedText"], first_translated)

        # 4. Metrics recorded for both requests
        metrics = self.client.get("/api/v1/metrics")
        self.assertEqual(metrics.status_code, 200)
        self.assertEqual(metrics.get_json()["total_requests"], 2)

    def test_web_reader_static_and_demo_dashboard_routes(self) -> None:
        reader_dir = os.path.join(self.tmpdir.name, "web_reader")
        os.makedirs(reader_dir, exist_ok=True)
        with open(os.path.join(reader_dir, "demo_dashboard.html"), "w", encoding="utf-8") as fh:
            fh.write("<html><body>Demo Dashboard</body></html>")
        with open(os.path.join(reader_dir, "reader.js"), "w", encoding="utf-8") as fh:
            fh.write("console.log('web reader');")

        app_with_reader = create_app(
            db_path=self.db_path,
            jwt_secret="server-test-secret-key-32-bytes-long!!",
            web_reader_dir=reader_dir,
        )
        client = app_with_reader.test_client()

        dash_resp = client.get("/")
        self.assertEqual(dash_resp.status_code, 200)
        self.assertEqual(dash_resp.get_json()["status"], "ok")

        js_resp = client.get("/web-reader/reader.js")
        self.assertEqual(js_resp.status_code, 200)
        self.assertIn(b"web reader", js_resp.data)

        missing_resp = client.get("/web-reader/does-not-exist.js")
        self.assertEqual(missing_resp.status_code, 404)

    def test_production_jwt_secret_required_and_cors_restricted(self) -> None:
        from unittest.mock import patch

        orig_secret = os.environ.pop("MODULE15_JWT_SECRET", None)
        orig_cors = os.environ.get("MODULE15_CORS_ORIGINS")
        try:
            with patch("core_engine.auth._is_test_or_dev_env", return_value=False):
                with self.assertRaises(RuntimeError):
                    RBACManager(secret=None)

            os.environ["MODULE15_CORS_ORIGINS"] = "https://allowed.example.com"
            restricted_app = create_app(
                db_path=self.db_path,
                jwt_secret="server-test-secret-key-32-bytes-long!!",
            )
            client = restricted_app.test_client()
            ok_cors = client.get("/health", headers={"Origin": "https://allowed.example.com"})
            self.assertEqual(ok_cors.headers.get("Access-Control-Allow-Origin"), "https://allowed.example.com")
            bad_cors = client.get("/health", headers={"Origin": "https://evil.example.com"})
            self.assertIsNone(bad_cors.headers.get("Access-Control-Allow-Origin"))
        finally:
            if orig_secret is not None:
                os.environ["MODULE15_JWT_SECRET"] = orig_secret
            if orig_cors is not None:
                os.environ["MODULE15_CORS_ORIGINS"] = orig_cors
            else:
                os.environ.pop("MODULE15_CORS_ORIGINS", None)


if __name__ == "__main__":
    unittest.main()
