"""End-to-End Enterprise End User UAT Script for Module 15 Universal Screen Translation Engine.

Tests daily workflows across 4 enterprise applications against the live server at
http://127.0.0.1:8015:
1. Document System (es & hi)
2. ERP (Central TM reuse, Forced Term 'Orden de Compra', DNT 'SAP GUI')
3. HRMS (PII masking & accurate restoration)
4. Manufacturing / Inventory (ar RTL + synthetic visual frame overlay generation)
"""

from __future__ import annotations

import base64
import io
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont

BASE_URL = "http://127.0.0.1:8015"


def _post_json(path: str, payload: dict[str, Any], timeout: float = 30.0) -> tuple[int, dict[str, Any], float]:
    url = f"{BASE_URL}{path}"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return resp.status, body, elapsed_ms
    except urllib.error.HTTPError as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        err_body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(err_body)
        except Exception:
            parsed = {"raw": err_body}
        return exc.code, parsed, elapsed_ms


def _get_json(path: str, timeout: float = 10.0) -> tuple[int, Any]:
    url = f"{BASE_URL}{path}"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _make_blocks(texts: list[str], start_y: int = 40) -> list[dict[str, Any]]:
    blocks = []
    for idx, text in enumerate(texts):
        blocks.append(
            {
                "block_id": f"blk-{idx+1}",
                "text": text,
                "bbox": {"x": 32, "y": start_y + idx * 48, "width": 320, "height": 32},
                "font_size": 14,
                "text_color": "#111111",
                "bg_color": "#FFFFFF",
                "confidence": 0.99,
                "direction": "LTR",
            }
        )
    return blocks


def _generate_synthetic_inventory_frame() -> bytes:
    """Create a realistic 800x480 Manufacturing/Inventory UI screenshot."""
    img = Image.new("RGB", (800, 480), color=(244, 246, 249))
    draw = ImageDraw.Draw(img)

    # Header bar
    draw.rectangle([(0, 0), (800, 64)], fill=(25, 42, 86))
    try:
        font_lg = ImageFont.truetype("arial.ttf", 24)
        font_md = ImageFont.truetype("arial.ttf", 18)
    except Exception:
        font_lg = ImageFont.load_default()
        font_md = ImageFont.load_default()

    draw.text((24, 18), "Warehouse Inventory", fill=(255, 255, 255), font=font_lg)

    # Card 1
    draw.rectangle([(24, 90), (776, 170)], fill=(255, 255, 255), outline=(210, 215, 220), width=2)
    draw.text((44, 118), "Warehouse Stock", fill=(20, 20, 20), font=font_md)

    # Card 2
    draw.rectangle([(24, 190), (776, 270)], fill=(255, 255, 255), outline=(210, 215, 220), width=2)
    draw.text((44, 218), "Scan Barcode", fill=(20, 20, 20), font=font_md)

    # Action Button
    draw.rectangle([(24, 300), (300, 360)], fill=(0, 120, 212))
    draw.text((52, 320), "Confirm Shipment", fill=(255, 255, 255), font=font_md)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def run_uat() -> dict[str, Any]:
    report: dict[str, Any] = {"server": BASE_URL, "scenarios": {}, "issues": []}

    # Health check
    status, health = _get_json("/health")
    assert status == 200 and health.get("status") == "ok", f"Health check failed: {health}"
    report["health"] = health
    print(f"[HEALTH] OK -> {health}")

    # ------------------------------------------------------------------
    # Scenario 1: Document System (es and hi)
    # ------------------------------------------------------------------
    doc_terms = ["View Document", "Save", "Cancel", "Approve"]
    doc_results: dict[str, Any] = {}
    for lang in ("es", "hi"):
        payload = {
            "window": {
                "window_id": f"win-doc-{lang}",
                "app_name": "DocuVault Enterprise",
                "process_name": "chrome.exe",
                "title": "DocuVault - Contract Review",
                "dpi_scale": 1.0,
                "adapter_type": "dom",
            },
            "target_lang": lang,
            "source_lang": "en",
            "blocks": _make_blocks(doc_terms),
            "frame_hash": f"doc-{lang}-001",
        }
        code, body, wall_ms = _post_json("/api/v1/translate/delta", payload)
        assert code == 200, f"Document System ({lang}) failed with {code}: {body}"
        doc_results[lang] = {
            "wall_ms": round(wall_ms, 2),
            "total_latency_ms": body.get("total_latency_ms"),
            "cache_hits": body.get("cache_hits"),
            "ai_calls": body.get("ai_calls"),
            "blocks": [
                {
                    "source": b["source_text"],
                    "translated": b["translated_text"],
                    "tier": b["source_tier"],
                    "direction": b["direction"],
                    "latency_ms": b["latency_ms"],
                }
                for b in body.get("blocks", [])
            ],
        }
        print(f"\n[1. Document System - {lang}] wall={wall_ms:.1f}ms, cache_hits={body.get('cache_hits')}, ai_calls={body.get('ai_calls')}")
        for b in doc_results[lang]["blocks"]:
            print(f"  '{b['source']}' -> '{b['translated']}' [tier={b['tier']}, dir={b['direction']}]")
            if b["translated"].strip() == b["source"].strip():
                report["issues"].append(f"DocSystem ({lang}): '{b['source']}' returned untranslated.")

    report["scenarios"]["1_document_system"] = doc_results

    # ------------------------------------------------------------------
    # Scenario 2: ERP (TM reuse, Forced Term, DNT)
    # ------------------------------------------------------------------
    erp_terms = ["View Document", "Purchase Order", "Invoice", "Employee Name", "SAP GUI"]
    erp_payload = {
        "window": {
            "window_id": "win-erp-es",
            "app_name": "SAP ERP",
            "process_name": "saplogon.exe",
            "title": "SAP Easy Access - Procurement",
            "dpi_scale": 1.0,
            "adapter_type": "accessibility",
        },
        "target_lang": "es",
        "source_lang": "en",
        "blocks": _make_blocks(erp_terms),
        "frame_hash": "erp-es-001",
    }
    code, erp_body, erp_wall_ms = _post_json("/api/v1/translate/delta", erp_payload)
    assert code == 200, f"ERP failed with {code}: {erp_body}"

    erp_by_src = {b["source_text"]: b for b in erp_body.get("blocks", [])}
    checks_erp = {}

    # Check 2a: "View Document" reused from Central TM (L1/L2/L3)
    vd_blk = erp_by_src["View Document"]
    vd_reused = vd_blk["source_tier"] in ("L1", "L2", "L3")
    checks_erp["view_document_tm_reused"] = vd_reused
    checks_erp["view_document_tier"] = vd_blk["source_tier"]
    if not vd_reused:
        report["issues"].append(f"ERP: 'View Document' expected TM tier L1/L2/L3, got {vd_blk['source_tier']}")

    # Check 2b: "Purchase Order" uses Forced Term "Orden de Compra"
    po_blk = erp_by_src["Purchase Order"]
    po_ok = "Orden de Compra" in po_blk["translated_text"]
    checks_erp["purchase_order_forced_term"] = po_ok
    checks_erp["purchase_order_translated"] = po_blk["translated_text"]
    checks_erp["purchase_order_glossary_applied"] = po_blk["glossary_applied"]
    if not po_ok:
        report["issues"].append(f"ERP: 'Purchase Order' expected 'Orden de Compra', got '{po_blk['translated_text']}'")

    # Check 2c: "SAP GUI" untouched (DNT)
    sap_blk = erp_by_src["SAP GUI"]
    sap_ok = sap_blk["translated_text"] == "SAP GUI"
    checks_erp["sap_gui_dnt_untouched"] = sap_ok
    checks_erp["sap_gui_translated"] = sap_blk["translated_text"]
    if not sap_ok:
        report["issues"].append(f"ERP: 'SAP GUI' DNT failed, got '{sap_blk['translated_text']}'")

    print(f"\n[2. ERP - es] wall={erp_wall_ms:.1f}ms, cache_hits={erp_body.get('cache_hits')}, ai_calls={erp_body.get('ai_calls')}")
    for b in erp_body.get("blocks", []):
        print(f"  '{b['source_text']}' -> '{b['translated_text']}' [tier={b['source_tier']}, glossary={b['glossary_applied']}]")
    print(f"  Checks: {checks_erp}")

    report["scenarios"]["2_erp"] = {
        "wall_ms": round(erp_wall_ms, 2),
        "total_latency_ms": erp_body.get("total_latency_ms"),
        "cache_hits": erp_body.get("cache_hits"),
        "ai_calls": erp_body.get("ai_calls"),
        "checks": checks_erp,
        "blocks": erp_body.get("blocks", []),
    }

    # ------------------------------------------------------------------
    # Scenario 3: HRMS (PII masking & preservation)
    # ------------------------------------------------------------------
    hrms_terms = ["Employee ID: EMP-1042", "Contact: jane.doe@acme.com"]
    hrms_payload = {
        "window": {
            "window_id": "win-hrms-es",
            "app_name": "Workday HRMS",
            "process_name": "chrome.exe",
            "title": "Employee Profile - Jane Doe",
            "dpi_scale": 1.0,
            "adapter_type": "dom",
        },
        "target_lang": "es",
        "source_lang": "en",
        "blocks": _make_blocks(hrms_terms),
        "frame_hash": "hrms-es-001",
    }
    code, hrms_body, hrms_wall_ms = _post_json("/api/v1/translate/delta", hrms_payload)
    assert code == 200, f"HRMS failed with {code}: {hrms_body}"

    hrms_by_src = {b["source_text"]: b for b in hrms_body.get("blocks", [])}
    emp_blk = hrms_by_src["Employee ID: EMP-1042"]
    email_blk = hrms_by_src["Contact: jane.doe@acme.com"]

    checks_hrms = {
        "emp_id_pii_masked": emp_blk["pii_masked"] is True,
        "emp_id_preserved": "EMP-1042" in emp_blk["translated_text"],
        "email_pii_masked": email_blk["pii_masked"] is True,
        "email_preserved": "jane.doe@acme.com" in email_blk["translated_text"],
    }
    for k, v in checks_hrms.items():
        if not v:
            report["issues"].append(f"HRMS check failed: {k}")

    print(f"\n[3. HRMS - es] wall={hrms_wall_ms:.1f}ms")
    for b in hrms_body.get("blocks", []):
        print(f"  '{b['source_text']}' -> '{b['translated_text']}' [pii_masked={b['pii_masked']}, tier={b['source_tier']}]")
    print(f"  Checks: {checks_hrms}")

    report["scenarios"]["3_hrms"] = {
        "wall_ms": round(hrms_wall_ms, 2),
        "total_latency_ms": hrms_body.get("total_latency_ms"),
        "checks": checks_hrms,
        "blocks": hrms_body.get("blocks", []),
    }

    # ------------------------------------------------------------------
    # Scenario 4: Manufacturing / Inventory (ar RTL + /translate/frame)
    # ------------------------------------------------------------------
    mfg_terms = ["Warehouse Stock", "Scan Barcode", "Confirm Shipment"]
    mfg_delta_payload = {
        "window": {
            "window_id": "win-mfg-ar",
            "app_name": "MES Inventory Scanner",
            "process_name": "mes_client.exe",
            "title": "Inventory & Dispatch",
            "dpi_scale": 1.0,
            "adapter_type": "visual",
        },
        "target_lang": "ar",
        "source_lang": "en",
        "blocks": _make_blocks(mfg_terms),
        "frame_hash": "mfg-ar-001",
    }
    code, mfg_delta_body, mfg_delta_wall_ms = _post_json("/api/v1/translate/delta", mfg_delta_payload)
    assert code == 200, f"Mfg delta failed with {code}: {mfg_delta_body}"

    rtl_all = all(b["direction"] == "RTL" for b in mfg_delta_body.get("blocks", []))
    if not rtl_all:
        report["issues"].append("Manufacturing (ar): Not all blocks have direction='RTL'")

    print(f"\n[4a. Manufacturing Delta - ar] wall={mfg_delta_wall_ms:.1f}ms, all_rtl={rtl_all}")
    for b in mfg_delta_body.get("blocks", []):
        print(f"  '{b['source_text']}' -> '{b['translated_text']}' [dir={b['direction']}, tier={b['source_tier']}]")

    # 4b. Visual frame submission to POST /api/v1/translate/frame
    frame_bytes = _generate_synthetic_inventory_frame()
    frame_b64 = base64.b64encode(frame_bytes).decode("ascii")
    frame_payload = {
        "window": {
            "window_id": "win-mfg-frame-ar",
            "app_name": "MES Inventory Scanner",
            "process_name": "mes_client.exe",
            "title": "Inventory & Dispatch",
            "dpi_scale": 1.0,
            "adapter_type": "visual",
        },
        "target_lang": "ar",
        "source_lang": "en",
        "image_base64": frame_b64,
        "frame_hash": "mfg-frame-ar-001",
    }
    code, frame_body, frame_wall_ms = _post_json("/api/v1/translate/frame", frame_payload, timeout=60.0)
    assert code == 200, f"Mfg frame failed with {code}: {frame_body}"

    overlay_b64 = frame_body.get("overlay_image_base64", "")
    assert overlay_b64, "Missing overlay_image_base64 in /translate/frame response"
    overlay_bytes = base64.b64decode(overlay_b64)

    orig_img = Image.open(io.BytesIO(frame_bytes)).convert("RGB")
    over_img = Image.open(io.BytesIO(overlay_bytes)).convert("RGB")
    diff = ImageChops.difference(orig_img, over_img)
    diff_bbox = diff.getbbox()
    overlay_modified = diff_bbox is not None

    frame_blocks = frame_body.get("blocks", [])
    frame_rtl_ok = all(b["direction"] == "RTL" for b in frame_blocks) if frame_blocks else False

    if not frame_blocks:
        report["issues"].append("Manufacturing /translate/frame: 0 OCR blocks extracted from synthetic frame.")
    if not overlay_modified:
        report["issues"].append("Manufacturing /translate/frame: Overlay image is identical to input frame (no overlay drawn).")
    if frame_blocks and not frame_rtl_ok:
        report["issues"].append("Manufacturing /translate/frame: Extracted blocks do not all have direction='RTL'.")

    print(
        f"\n[4b. Manufacturing Frame - ar] wall={frame_wall_ms:.1f}ms, "
        f"adapter={frame_body.get('adapter_used')}, blocks={len(frame_blocks)}, "
        f"overlay_size={over_img.size}, overlay_modified={overlay_modified}, diff_bbox={diff_bbox}"
    )
    for b in frame_blocks:
        print(f"  OCR '{b['source_text']}' -> '{b['translated_text']}' [dir={b['direction']}, tier={b['source_tier']}]")

    report["scenarios"]["4_manufacturing"] = {
        "delta": {
            "wall_ms": round(mfg_delta_wall_ms, 2),
            "total_latency_ms": mfg_delta_body.get("total_latency_ms"),
            "all_rtl": rtl_all,
            "blocks": mfg_delta_body.get("blocks", []),
        },
        "frame": {
            "wall_ms": round(frame_wall_ms, 2),
            "total_latency_ms": frame_body.get("total_latency_ms"),
            "adapter_used": frame_body.get("adapter_used"),
            "extracted_block_count": len(frame_blocks),
            "all_rtl": frame_rtl_ok,
            "overlay_size": list(over_img.size),
            "overlay_bytes": len(overlay_bytes),
            "overlay_modified": overlay_modified,
            "diff_bbox": list(diff_bbox) if diff_bbox else None,
            "blocks": frame_blocks,
        },
    }

    print(f"\n[SUMMARY] Total issues found: {len(report['issues'])}")
    for iss in report["issues"]:
        print(f"  - {iss}")

    return report


if __name__ == "__main__":
    result = run_uat()
    out_path = Path("tests/uat_end_user_report.json")
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved UAT report JSON to {out_path}")
    sys.exit(1 if result["issues"] else 0)
