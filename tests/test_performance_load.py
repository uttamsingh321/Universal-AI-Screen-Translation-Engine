"""Performance & Load Tests for Module 15 (Universal Integration Framework).

Benchmarks and asserts against Module 15 NFR targets:
1. L1/L2 TM cache hit latency (< 20 ms average / p95).
2. Visual frame-diff + OCR + cached overlay pipeline latency (< 150 ms).
3. AI-miss batch turnaround (< 800 ms).
4. Concurrent load test (20 concurrent threads hitting /api/v1/translate/delta
   across multiple app contexts) verifying zero 5xx errors and fast throughput.
"""

from __future__ import annotations

import base64
import io
import math
import os
import statistics
import sys
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from overlay_engine.renderer import OverlayRenderer
from shared_contracts import BoundingBox, FrameDeltaRequest, TextBlock, WindowContext
from translation_core.pipeline import TranslationPipeline
from translation_core.tm_store import CentralTMStore
from visual_agent.visual_adapter import UniversalVisualAdapter

LIVE_SERVER_URL = os.environ.get("MODULE15_SERVER_URL", "http://127.0.0.1:8015")


def _compute_stats(latencies_ms: list[float]) -> dict[str, float]:
    """Compute min, avg, p95, and max from a non-empty list of latencies in ms."""
    ordered = sorted(latencies_ms)
    n = len(ordered)
    p95_idx = min(n - 1, max(0, math.ceil(0.95 * n) - 1))
    return {
        "min": round(ordered[0], 3),
        "avg": round(statistics.mean(ordered), 3),
        "p95": round(ordered[p95_idx], 3),
        "max": round(ordered[-1], 3),
    }


def _print_benchmark(name: str, stats: dict[str, float], extra: str = "") -> None:
    suffix = f" | {extra}" if extra else ""
    print(
        f"\n[BENCHMARK] {name}: "
        f"min={stats['min']:.3f}ms avg={stats['avg']:.3f}ms "
        f"p95={stats['p95']:.3f}ms max={stats['max']:.3f}ms{suffix}",
        flush=True,
    )


def _make_synthetic_ui_png(variant: int = 0, size: tuple[int, int] = (1280, 720)) -> bytes:
    """Create a synthetic UI frame with high-contrast text-like regions."""
    img = Image.new("RGB", size, (245, 247, 250))
    draw = ImageDraw.Draw(img)
    # Header bar
    draw.rectangle([0, 0, size[0], 56], fill=(30, 41, 59))
    draw.text((24, 18), f"Enterprise Dashboard #{variant}", fill=(255, 255, 255))
    # Action buttons / labels
    draw.rectangle([40, 100, 260, 148], fill=(255, 255, 255), outline=(203, 213, 225))
    draw.text((56, 114), "View Document", fill=(17, 24, 39))
    draw.rectangle([280, 100, 460, 148], fill=(37, 99, 235))
    draw.text((310, 114), f"Save Item {variant % 3}", fill=(255, 255, 255))
    draw.rectangle([40, 180, 460, 240], fill=(255, 255, 255), outline=(203, 213, 225))
    draw.text((56, 198), "Approve Invoice", fill=(17, 24, 39))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_delta_payload(
    app_name: str,
    window_id: str,
    texts: list[str],
    target_lang: str = "es",
) -> dict[str, Any]:
    """Build a JSON-serializable FrameDeltaRequest payload."""
    blocks = [
        {
            "block_id": f"blk-{i}",
            "text": text,
            "bbox": {"x": 40, "y": 80 + i * 44, "width": 220, "height": 32},
            "font_size": 14,
            "text_color": "#111111",
            "bg_color": "#FFFFFF",
            "confidence": 0.99,
            "direction": "LTR",
        }
        for i, text in enumerate(texts)
    ]
    return {
        "window": {
            "window_id": window_id,
            "app_name": app_name,
            "process_name": f"{app_name.lower()}.exe",
            "title": f"{app_name} - Main",
            "dpi_scale": 1.0,
            "adapter_type": "visual",
        },
        "target_lang": target_lang,
        "source_lang": "en",
        "blocks": blocks,
        "frame_hash": f"hash-{uuid.uuid4().hex[:8]}",
    }


class TestModule15PerformanceAndLoad(unittest.TestCase):
    """Performance and load test suite for Module 15 NFR targets."""

    @classmethod
    def setUpClass(cls) -> None:
        try:
            resp = requests.get(f"{LIVE_SERVER_URL}/health", timeout=3.0)
            resp.raise_for_status()
            cls.server_healthy = resp.json().get("status") == "ok"
        except Exception as exc:
            raise unittest.SkipTest(
                f"Live server at {LIVE_SERVER_URL} is not reachable: {exc}"
            )

    def test_01_l1_l2_tm_cache_hit_latency_in_process(self) -> None:
        """NFR 1 (In-Process): L1 and L2 TM cache hit latency < 20 ms avg and p95."""
        shared_l2: dict[str, Any] = {}
        store_l1 = CentralTMStore(db_path=":memory:", l2_cache=shared_l2)
        pipeline_l1 = TranslationPipeline(tm_store=store_l1)

        sample_block = TextBlock(
            block_id="tm-1",
            text="View Document",
            bbox=BoundingBox(x=10, y=10, width=160, height=28),
        )
        # Prime L1 + L2
        pipeline_l1.translate_block(sample_block, target_lang="es", app_context="CRM")

        # Measure L1 cache hits
        l1_latencies: list[float] = []
        for _ in range(100):
            t0 = time.perf_counter()
            tb = pipeline_l1.translate_block(sample_block, target_lang="es", app_context="CRM")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(tb.source_tier, "L1")
            l1_latencies.append(elapsed_ms)

        l1_stats = _compute_stats(l1_latencies)
        _print_benchmark("In-Process L1 TM Cache Hit (n=100)", l1_stats)
        self.assertLess(l1_stats["avg"], 20.0, f"L1 avg latency exceeded 20ms: {l1_stats}")
        self.assertLess(l1_stats["p95"], 20.0, f"L1 p95 latency exceeded 20ms: {l1_stats}")

        # Measure L2 cache hits using a fresh store sharing L2, clearing L1 each iteration
        store_l2 = CentralTMStore(db_path=":memory:", l2_cache=shared_l2)
        pipeline_l2 = TranslationPipeline(tm_store=store_l2)
        l2_latencies: list[float] = []
        for _ in range(100):
            store_l2._l1_cache.clear()
            t0 = time.perf_counter()
            tb = pipeline_l2.translate_block(sample_block, target_lang="es", app_context="CRM")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(tb.source_tier, "L2")
            l2_latencies.append(elapsed_ms)

        l2_stats = _compute_stats(l2_latencies)
        _print_benchmark("In-Process L2 TM Cache Hit (n=100)", l2_stats)
        self.assertLess(l2_stats["avg"], 20.0, f"L2 avg latency exceeded 20ms: {l2_stats}")
        self.assertLess(l2_stats["p95"], 20.0, f"L2 p95 latency exceeded 20ms: {l2_stats}")

    def test_02_live_tm_cache_hit_latency_api(self) -> None:
        """NFR 1 (Live API): /api/v1/translate/delta cached TM hit < 20 ms avg and p95."""
        session = requests.Session()
        payload = _make_delta_payload(
            app_name="PerfCacheApp",
            window_id="win-cache-1",
            texts=["View Document", "Approve", "Settings"],
            target_lang="es",
        )
        # Prime TM cache on live server
        prime_resp = session.post(f"{LIVE_SERVER_URL}/api/v1/translate/delta", json=payload, timeout=5.0)
        self.assertEqual(prime_resp.status_code, 200)

        client_latencies: list[float] = []
        server_latencies: list[float] = []
        for _ in range(50):
            t0 = time.perf_counter()
            resp = session.post(f"{LIVE_SERVER_URL}/api/v1/translate/delta", json=payload, timeout=5.0)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["cache_hits"], 3)
            self.assertEqual(body["ai_calls"], 0)
            client_latencies.append(elapsed_ms)
            server_latencies.append(float(body["total_latency_ms"]))

        srv_stats = _compute_stats(server_latencies)
        cli_stats = _compute_stats(client_latencies)
        _print_benchmark("Live API TM Cache Hit - Server total_latency_ms (n=50)", srv_stats)
        _print_benchmark("Live API TM Cache Hit - Client HTTP RTT (n=50)", cli_stats)
        self.assertLess(srv_stats["avg"], 20.0, f"Live server cache avg exceeded 20ms: {srv_stats}")
        self.assertLess(srv_stats["p95"], 20.0, f"Live server cache p95 exceeded 20ms: {srv_stats}")
        self.assertLess(cli_stats["avg"], 20.0, f"Live HTTP cache avg exceeded 20ms: {cli_stats}")
        self.assertLess(cli_stats["p95"], 20.0, f"Live HTTP cache p95 exceeded 20ms: {cli_stats}")

    def test_03_visual_frame_diff_ocr_overlay_latency_in_process(self) -> None:
        """NFR 2 (In-Process): Visual frame-diff + OCR + cached overlay < 150 ms avg and p95."""
        adapter = UniversalVisualAdapter(use_frame_diff=True)
        tm_store = CentralTMStore(db_path=":memory:")
        pipeline = TranslationPipeline(tm_store=tm_store)
        renderer = OverlayRenderer()

        window = WindowContext(
            window_id="win-visual-perf",
            app_name="VisualPerfApp",
            process_name="app.exe",
            title="Visual Perf",
            dpi_scale=1.0,
            adapter_type="visual",
        )
        frames = [_make_synthetic_ui_png(variant=i) for i in range(4)]

        # Prime OCR + TM cache for all variants so translation is a cache hit
        for frame_bytes in frames:
            adapter.reset_window_state(window.window_id)
            blocks = adapter.extract_blocks(window, frame_bytes)
            req = FrameDeltaRequest(window=window, target_lang="es", blocks=blocks)
            pipeline.translate_frame(req)

        adapter.reset_window_state(window.window_id)
        latencies: list[float] = []
        for i in range(20):
            frame_bytes = frames[i % len(frames)]
            t0 = time.perf_counter()
            blocks = adapter.extract_blocks(window, frame_bytes)
            req = FrameDeltaRequest(window=window, target_lang="es", blocks=blocks)
            resp = pipeline.translate_frame(req)
            base_img = Image.open(io.BytesIO(frame_bytes)).convert("RGB")
            _ = renderer.render(base_img, resp.blocks, dpi_scale=window.dpi_scale)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            latencies.append(elapsed_ms)

        stats = _compute_stats(latencies)
        _print_benchmark("In-Process Visual Frame-Diff + OCR + Cached Overlay (n=20)", stats)
        self.assertLess(stats["avg"], 150.0, f"Visual pipeline avg exceeded 150ms: {stats}")
        self.assertLess(stats["p95"], 150.0, f"Visual pipeline p95 exceeded 150ms: {stats}")

    def test_04_live_visual_frame_pipeline_latency_api(self) -> None:
        """NFR 2 (Live API): /api/v1/translate/frame (OCR + cached TM + overlay) < 150 ms."""
        session = requests.Session()
        frames_b64 = [
            base64.b64encode(_make_synthetic_ui_png(variant=i)).decode("ascii")
            for i in range(4)
        ]

        def _frame_payload(idx: int) -> dict[str, Any]:
            return {
                "window": {
                    "window_id": "win-live-visual-perf",
                    "app_name": "LiveVisualPerf",
                    "process_name": "livevisual.exe",
                    "title": "Live Visual Perf",
                    "dpi_scale": 1.0,
                    "adapter_type": "visual",
                },
                "target_lang": "es",
                "source_lang": "en",
                "image_base64": frames_b64[idx % len(frames_b64)],
            }

        # Prime cache for all variants
        for i in range(len(frames_b64)):
            r = session.post(f"{LIVE_SERVER_URL}/api/v1/translate/frame", json=_frame_payload(i), timeout=10.0)
            self.assertEqual(r.status_code, 200)

        latencies: list[float] = []
        for i in range(15):
            t0 = time.perf_counter()
            r = session.post(f"{LIVE_SERVER_URL}/api/v1/translate/frame", json=_frame_payload(i), timeout=10.0)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertIn("overlay_image_base64", body)
            latencies.append(elapsed_ms)

        stats = _compute_stats(latencies)
        _print_benchmark("Live API /api/v1/translate/frame End-to-End (n=15)", stats)
        self.assertLess(stats["avg"], 150.0, f"Live visual frame avg exceeded 150ms: {stats}")
        self.assertLess(stats["p95"], 150.0, f"Live visual frame p95 exceeded 150ms: {stats}")

    def test_05_ai_miss_batch_turnaround_in_process_and_live(self) -> None:
        """NFR 3: AI-miss batch turnaround (10 uncached blocks/batch) < 800 ms avg and p95."""
        # In-process AI-miss batch benchmark
        pipeline = TranslationPipeline(tm_store=CentralTMStore(db_path=":memory:"))
        inproc_latencies: list[float] = []
        for b_idx in range(20):
            blocks = [
                TextBlock(
                    block_id=f"ai-{b_idx}-{j}",
                    text=f"{uuid.uuid4().hex}-{b_idx}-{j}",
                    bbox=BoundingBox(x=20, y=20 + j * 30, width=240, height=24),
                )
                for j in range(10)
            ]
            req = FrameDeltaRequest(
                window=WindowContext(
                    window_id=f"win-ai-{b_idx}",
                    app_name="AIBatchApp",
                    process_name="aibatch.exe",
                    title="AI Batch",
                ),
                target_lang="es",
                blocks=blocks,
            )
            t0 = time.perf_counter()
            resp = pipeline.translate_frame(req)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(resp.ai_calls, 10)
            inproc_latencies.append(elapsed_ms)

        inproc_stats = _compute_stats(inproc_latencies)
        _print_benchmark("In-Process AI-Miss Batch (10 blocks/batch, n=20)", inproc_stats)
        self.assertLess(inproc_stats["avg"], 800.0, f"In-proc AI batch avg exceeded 800ms: {inproc_stats}")
        self.assertLess(inproc_stats["p95"], 800.0, f"In-proc AI batch p95 exceeded 800ms: {inproc_stats}")

        # Live server AI-miss batch benchmark
        session = requests.Session()
        live_latencies: list[float] = []
        for b_idx in range(15):
            unique_texts = [f"{uuid.uuid4().hex}-{b_idx}-{j}" for j in range(10)]
            payload = _make_delta_payload(
                app_name="LiveAIBatchApp",
                window_id=f"win-live-ai-{b_idx}",
                texts=unique_texts,
                target_lang="hi",
            )
            t0 = time.perf_counter()
            resp = session.post(f"{LIVE_SERVER_URL}/api/v1/translate/delta", json=payload, timeout=10.0)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["ai_calls"], 10)
            live_latencies.append(elapsed_ms)

        live_stats = _compute_stats(live_latencies)
        _print_benchmark("Live API AI-Miss Batch (10 blocks/batch, n=15)", live_stats)
        self.assertLess(live_stats["avg"], 800.0, f"Live AI batch avg exceeded 800ms: {live_stats}")
        self.assertLess(live_stats["p95"], 800.0, f"Live AI batch p95 exceeded 800ms: {live_stats}")

    def test_06_concurrent_load_20_threads_translate_delta(self) -> None:
        """NFR 4: 20 concurrent threads hitting /api/v1/translate/delta across multiple app contexts."""
        app_contexts = ["Salesforce", "SAP_GUI", "Chrome", "Slack", "Workday"]
        target_langs = ["es", "hi", "fr", "ar"]
        num_threads = 20
        requests_per_thread = 5

        def _worker(thread_idx: int) -> list[tuple[int, float, str | None]]:
            session = requests.Session()
            results: list[tuple[int, float, str | None]] = []
            app_name = app_contexts[thread_idx % len(app_contexts)]
            target_lang = target_langs[thread_idx % len(target_langs)]
            for req_idx in range(requests_per_thread):
                texts = (
                    ["View Document", "Approve", "Settings"]
                    if req_idx % 2 == 0
                    else [f"Concurrent Item {thread_idx}-{req_idx}-{uuid.uuid4().hex[:6]}", "Save"]
                )
                payload = _make_delta_payload(
                    app_name=app_name,
                    window_id=f"win-load-{thread_idx}",
                    texts=texts,
                    target_lang=target_lang,
                )
                t0 = time.perf_counter()
                try:
                    resp = session.post(
                        f"{LIVE_SERVER_URL}/api/v1/translate/delta",
                        json=payload,
                        timeout=10.0,
                    )
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    err = None if resp.status_code == 200 else f"HTTP {resp.status_code}: {resp.text[:120]}"
                    results.append((resp.status_code, elapsed_ms, err))
                except Exception as exc:
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    results.append((0, elapsed_ms, str(exc)))
            return results

        all_results: list[tuple[int, float, str | None]] = []
        wall_start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=num_threads) as executor:
            futures = [executor.submit(_worker, i) for i in range(num_threads)]
            for fut in as_completed(futures):
                all_results.extend(fut.result())
        wall_total_s = time.perf_counter() - wall_start

        total_reqs = len(all_results)
        latencies = [r[1] for r in all_results]
        errors_5xx = [r for r in all_results if r[0] >= 500]
        errors_other = [r for r in all_results if r[0] != 200]
        throughput_rps = total_reqs / wall_total_s if wall_total_s > 0 else 0.0

        stats = _compute_stats(latencies)
        _print_benchmark(
            f"Concurrent Load ({num_threads} threads x {requests_per_thread} reqs = {total_reqs} reqs)",
            stats,
            extra=f"wall={wall_total_s:.3f}s throughput={throughput_rps:.2f} req/s errors_5xx={len(errors_5xx)} non_200={len(errors_other)}",
        )

        self.assertEqual(len(errors_5xx), 0, f"Detected 5xx errors under load: {errors_5xx[:5]}")
        self.assertEqual(len(errors_other), 0, f"Detected non-200 responses under load: {errors_other[:5]}")
        self.assertGreater(throughput_rps, 10.0, f"Throughput too low: {throughput_rps:.2f} req/s")


if __name__ == "__main__":
    unittest.main(verbosity=2)
