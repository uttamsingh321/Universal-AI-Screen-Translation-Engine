"""Verification tests for Section 5 & 6: English -> Chinese (zh-CN / zh-TW) specifics."""

from __future__ import annotations

import unittest
import httpx
from PIL import Image

from overlay_engine import OverlayRenderer, TypographyMatcher
from overlay_engine.typography import has_cjk, load_font
from shared_contracts import BoundingBox, TranslatedBlock, normalize_locale

BASE_URL = "http://127.0.0.1:8015"


class TestChineseSpecifics(unittest.TestCase):
    def test_01_locale_normalization_zh_cn_and_zh_tw(self) -> None:
        self.assertEqual(normalize_locale("zh-CN"), "zh-CN")
        self.assertEqual(normalize_locale("zh_CN"), "zh-CN")
        self.assertEqual(normalize_locale("zh"), "zh-CN")
        self.assertEqual(normalize_locale("zh-TW"), "zh-TW")
        self.assertEqual(normalize_locale("zh_HK"), "zh-TW")
        self.assertEqual(normalize_locale("hi-IN"), "hi")

    def test_02_cjk_overlay_typography_and_rendering(self) -> None:
        self.assertTrue(has_cjk("查看文档"))
        font = load_font(14, cjk=True)
        self.assertIsNotNone(font)

        matcher = TypographyMatcher()
        block = TranslatedBlock(
            block_id="btn_view",
            source_text="View Document",
            translated_text="查看文档",
            bbox=BoundingBox(x=20, y=20, width=120, height=34),
            font_size=14,
            text_color="#1A1A1A",
            bg_color="#FFFFFF",
            direction="LTR",
        )
        fitted = matcher.fit_block(block, dpi_scale=1.0)
        self.assertGreaterEqual(fitted.line_height, int(round(fitted.font_size * 1.2)))
        self.assertEqual(fitted.lines, ["查看文档"])

        base = Image.new("RGB", (200, 80), (255, 255, 255))
        rendered = OverlayRenderer().render(base, [block])
        self.assertEqual(rendered.size, (200, 80))

    def test_03_live_zh_cn_and_zh_tw_and_mixed_dnt(self) -> None:
        r_cn = httpx.post(
            f"{BASE_URL}/api/v1/translate/elements",
            json={
                "appId": "web-zh-dashboard",
                "localeTarget": "zh-CN",
                "elements": [
                    {
                        "id": "e1",
                        "text": "View Document",
                        "bounds": {"x": 10, "y": 10, "w": 150, "h": 36},
                        "source": "dom",
                    },
                    {
                        "id": "e2",
                        "text": "SAP GUI",
                        "bounds": {"x": 10, "y": 60, "w": 120, "h": 36},
                        "source": "dom",
                    },
                    {
                        "id": "e3",
                        "text": "Purchase Order",
                        "bounds": {"x": 10, "y": 110, "w": 150, "h": 36},
                        "source": "dom",
                    },
                ],
            },
            timeout=5.0,
        )
        self.assertEqual(r_cn.status_code, 200)
        body_cn = r_cn.json()
        self.assertEqual(body_cn["normalizedLang"], "zh-CN")
        self.assertEqual(body_cn["elements"][0]["translatedText"], "查看文档")
        self.assertEqual(body_cn["elements"][1]["translatedText"], "SAP GUI")
        self.assertTrue(body_cn["elements"][1]["glossaryApplied"])
        self.assertEqual(body_cn["elements"][2]["translatedText"], "采购订单")

        r_tw = httpx.post(
            f"{BASE_URL}/api/v1/translate/elements",
            json={
                "appId": "web-zh-dashboard",
                "localeTarget": "zh-TW",
                "elements": [
                    {
                        "id": "e1",
                        "text": "View Document",
                        "bounds": {"x": 10, "y": 10, "w": 150, "h": 36},
                        "source": "dom",
                    },
                    {
                        "id": "e2",
                        "text": "Approve",
                        "bounds": {"x": 10, "y": 60, "w": 120, "h": 36},
                        "source": "dom",
                    },
                ],
            },
            timeout=5.0,
        )
        self.assertEqual(r_tw.status_code, 200)
        body_tw = r_tw.json()
        self.assertEqual(body_tw["normalizedLang"], "zh-TW")
        self.assertEqual(body_tw["elements"][0]["translatedText"], "查看文件")
        self.assertEqual(body_tw["elements"][1]["translatedText"], "核准")

    def test_04_context_aware_short_labels_and_cross_app_reuse(self) -> None:
        r_web = httpx.post(
            f"{BASE_URL}/api/v1/translate/elements",
            json={
                "appId": "web-zh-ops",
                "localeTarget": "zh-CN",
                "elements": [
                    {
                        "id": "btn_order",
                        "text": "Order",
                        "bounds": {"x": 10, "y": 10, "w": 90, "h": 32},
                        "source": "dom",
                        "role": "button",
                    },
                    {
                        "id": "th_order",
                        "text": "Order",
                        "bounds": {"x": 110, "y": 10, "w": 90, "h": 32},
                        "source": "dom",
                        "role": "table_header",
                    },
                    {
                        "id": "menu_order",
                        "text": "Order",
                        "bounds": {"x": 210, "y": 10, "w": 90, "h": 32},
                        "source": "dom",
                        "role": "menu",
                    },
                    {
                        "id": "btn_run",
                        "text": "Run",
                        "bounds": {"x": 310, "y": 10, "w": 90, "h": 32},
                        "source": "dom",
                        "role": "button",
                    },
                ],
            },
            timeout=5.0,
        )
        self.assertEqual(r_web.status_code, 200)
        els_web = r_web.json()["elements"]
        self.assertEqual(els_web[0]["translatedText"], "下单")
        self.assertEqual(els_web[1]["translatedText"], "订单")
        self.assertEqual(els_web[2]["translatedText"], "订单管理")
        self.assertEqual(els_web[3]["translatedText"], "运行")

        # Cross-app reuse from Android APK with same roles
        r_apk = httpx.post(
            f"{BASE_URL}/api/v1/translate/elements",
            json={
                "appId": "erp-mobile-apk",
                "localeTarget": "zh-CN",
                "elements": [
                    {
                        "id": "apk_btn_order",
                        "text": "Order",
                        "bounds": {"x": 10, "y": 10, "w": 90, "h": 32},
                        "source": "accessibility",
                        "role": "button",
                    },
                    {
                        "id": "apk_th_order",
                        "text": "Order",
                        "bounds": {"x": 110, "y": 10, "w": 90, "h": 32},
                        "source": "accessibility",
                        "role": "table_header",
                    },
                ],
            },
            timeout=5.0,
        )
        self.assertEqual(r_apk.status_code, 200)
        body_apk = r_apk.json()
        self.assertEqual(body_apk["cacheHits"], 2)
        self.assertEqual(body_apk["aiCalls"], 0)
        self.assertEqual(body_apk["elements"][0]["translatedText"], "下单")
        self.assertEqual(body_apk["elements"][1]["translatedText"], "订单")


if __name__ == "__main__":
    unittest.main()
