# Universal AI Screen Translation Engine (Module 15)

Centralized, Google Lens-style visual and UI-tree translation platform supporting any software (Web, Electron, Desktop/Legacy, VDI, PDFs, and Android APKs) with zero target-app coupling.

## Architecture Overview

- **`shared_contracts.py`**: Shared Pydantic schemas (`TextBlock`, `WindowContext`, `FrameDeltaRequest`, `UnifiedElementsRequest`, `GlossaryRule`, `TMEntry`, `AuditEvent`) and the pluggable `PlatformAdapter` interface.
- **`core_engine/`**: Flask REST API (`server.py` app factory) split into focused Blueprints:
  - `routes_translate.py`: `/api/v1/translate/delta`, `/api/v1/translate/frame`, `/api/v1/translate/elements`
  - `routes_admin.py`: `/health`, `/api/v1/auth/login`, `/api/v1/glossary`, `/api/v1/tm/*`, `/api/v1/languages`, `/api/v1/models`, `/api/v1/agents/*`, `/api/v1/metrics`, `/api/v1/audit`, `/api/v1/logs`
  - `routes_portal.py`: `/`, `/web-reader/*`
  - `auth.py` (`RBACManager`), `audit.py` (`AuditLogger`, `ObservabilityStore`), `adapters.py` (`AdapterRegistry`)
- **`translation_core/`**: Privacy-preserving pipeline: `PIIRedactor` -> `GlossaryEnforcer` -> `CentralTMStore` (L1 LRU -> L2 -> L3 SQLite + fuzzy) -> `LocalDictionaryLookup` (CC-CEDICT) -> `AIOrchestrator` (role-aware & multilingual fallback).
- **`visual_agent/`**: `FrameDiffer`, `VisualOCREngine`, `ScreenCapturer`, `UniversalVisualAdapter`, `DOMAcceleratorAdapter`, `OSAccessibilityAdapter`, and `MobileAdapter`.
- **`overlay_engine/`**: `BackgroundInpainter`, `TypographyMatcher` (LTR/RTL, DPI scaling, CJK font stack), `OverlayRenderer`, and `ClickThroughOverlay`.
- **`web_reader/` & `android_companion/`**: 1-line Web Reader (`universal-web-reader.js` + MV3 extension) and Android Kotlin Companion App (`AccessibilityService` + `MediaProjection` + `TYPE_APPLICATION_OVERLAY`).
- **`en_zh_engine/`**: Standalone `en -> zh-CN` corpus downloader, statistical `phrase_nmt` / LoRA trainer, `wsgi.py` server, and `Enable Translator` navbar toggle.

## Environment Variables

| Variable | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `MODULE15_JWT_SECRET` | **Yes (in prod)** | Test-only fallback in `test`/`dev` | Signing key for JWT RBAC tokens |
| `MODULE15_ENV` | No | `production` | Set `dev` or `test` to allow test-only JWT fallback |
| `MODULE15_CORS_ORIGINS` | No | `http://127.0.0.1:8015,http://localhost:8015` | Comma-separated allowed CORS origins (or `*`) |

## Quickstart

```bash
pip install -r requirements.txt
export MODULE15_JWT_SECRET="replace-with-strong-32-byte-secret"
python run_server.py
```

Open:
- Service Info: `http://127.0.0.1:8015/`
- Health Check: `http://127.0.0.1:8015/health`

## Running Tests

Unit tests (no running server required):

```bash
pytest core_engine/ visual_agent/ overlay_engine/ translation_core/
```

Full suite including live-server QA tests (start `run_server.py` with `MODULE15_JWT_SECRET` set first):

```bash
MODULE15_JWT_SECRET="test-secret-32-bytes" python run_server.py &
pytest -k "not performance_load"
```
