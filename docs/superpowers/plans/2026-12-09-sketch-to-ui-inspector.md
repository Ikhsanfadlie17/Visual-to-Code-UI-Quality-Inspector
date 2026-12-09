# Sketch-to-UI & Quality Inspector Agent Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a local Python FastAPI + Playwright Web Studio that converts hand-drawn UI sketches into faithful single-file HTML baselines, audits UI quality objectively + visually, and lets users polish aesthetics with another AI model without breaking layout structure.

**Architecture:** A single FastAPI backend orchestrates a 4-stage OpenAI-compatible pipeline (Sketch Analyzer → Baseline Generator → Playwright+VLM Inspector → Locked-Blueprint Refiner + Fixed-Judge Re-Inspector) and persists artifacts per run under `runs/<run_id>/`. A single-page Web Studio (`static/index.html`, `static/app.js`) styled with the verified `ui-ux-pro-max` Code Dark design system renders sandboxed previews and before/after quality reports.

**Tech Stack:** Python 3.13, FastAPI, Uvicorn, Pydantic v2, OpenAI Python SDK (OpenAI-compatible for Ollama/Gemini/OpenRouter/Unsloth), Pillow, Playwright (Chromium), Tailwind CSS + Chart.js CDN, pytest.

**Spec:** `docs/superpowers/specs/2026-12-09-sketch-to-ui-inspector-design.md`

## Global Constraints

- Target local environment: Windows, Python 3.13, 16 GB RAM, NVIDIA RTX 4060 Laptop (8 GB VRAM), default local model Ollama `qwen3.5:9b` (`http://localhost:11434/v1`).
- Input sketch images: `JPG`/`PNG`/`WebP`, max 10 MB upload; resized to max `1280px` longest side before VLM calls.
- Output UI format: single standalone HTML file (Tailwind CSS CDN, Chart.js CDN if charts exist, inline SVG icons) with `data-blueprint-id="<id>"` on every main Blueprint region.
- Quality score formula (0–100): Mode Sketch = 35% Structural Fidelity + 25% Layout/Overflow & Console Health + 20% Accessibility/WCAG AA + 20% Visual Alignment (VLM); Mode Audit (existing HTML without sketch) = 35% Layout/Runtime + 35% Accessibility/WCAG AA + 30% Visual/UX Critique (VLM), returning actionable `recommendations: list[str]`.
- Polish always refines from `baseline.html`, runs single-pass per click (warn + score penalty on drift, no hidden auto-retry), overwrites the single `polished` slot, supports text-only Refiners via automatic fallback without image, and always re-inspects using the Fixed Judge (`inspector_provider_config`, defaulting to server/Ollama config).
- Security: API keys are never persisted to disk or logs; preview `<iframe>` uses `sandbox="allow-scripts"` (no `allow-same-origin`).
- Studio UI follows `ui-ux-pro-max` verified palette (`#0F172A` bg, `#1B2336` card, `#F8FAFC` fg, `#94A3B8` muted, `#475569` border, `#22C55E` accent, `#EF4444` destructive), typography (`JetBrains Mono` headings + `IBM Plex Sans` body), SVG icons only (no emoji icons), visible focus rings, `prefers-reduced-motion`, responsive `375px`/`768px`/`1024px`/`1440px`.

## Review Focus

- **Path traversal on artifact endpoint** (`../.env`, absolute paths, backslashes) → must reject with 400 and never read outside `runs/<run_id>/` (pinned in Task 1 & Task 5).
- **Oversized or corrupt/non-image uploads** (>10 MB, `.txt`, or truncated bytes) → must fail with 400/413 cleanly before calling the VLM (pinned in Task 2 & Task 5).
- **API key leakage into `runs/<run_id>/run.json`** → `api_key` must never be serialized to run artifacts or API responses (pinned in Task 1 & Task 5).
- **Text-only Refiner model rejecting image input with HTTP 400** → Polish must fall back automatically to text-only prompt and succeed (pinned in Task 2 & Task 4).
- **Markdown-wrapped or malformed LLM outputs** (fenced/broken JSON or HTML with prose around it) → JSON call runs 1x repair prompt; HTML extractor isolates `<!DOCTYPE html>...</html>` cleanly (pinned in Task 2).

---

### Task 1: Project Bootstrap, Pydantic Schemas & Safe Local Storage

**Files:**
- Create: `requirements.txt`
- Create: `.env.example`
- Create: `.gitignore`
- Create: `app/__init__.py`
- Create: `app/schemas.py`
- Create: `app/storage.py`
- Test: `tests/test_schemas_and_storage.py`

**Interfaces:**
- Consumes: standard library (`pathlib`, `uuid`, `json`), `pydantic>=2.0`.
- Produces:
  - `app/schemas.py`: `ProviderConfig(base_url: str, model: str, api_key: str = "ollama", send_image: bool = True)`, `ProviderSummary(base_url: str, model: str)`, `BlueprintRegion(id: str, role: str, position: str, label: str, description: str = "")`, `Blueprint(page_title: str, layout_type: str, regions: list[BlueprintRegion])`, `BoundingBox(x: float, y: float, width: float, height: float)`, `DriftReport(missing_ids: list[str], extra_ids: list[str], order_inversions: list[str], has_drift: bool)`, `InspectionIssue(category: str, severity: str, message: str)`, `InspectionReport(total_score: int, structure_score: int, layout_score: int, accessibility_score: int, visual_score: int, desktop_screenshot: str, mobile_screenshot: str, console_errors: list[str], network_warnings: list[str], desktop_overflow: bool, mobile_overflow: bool, blueprint_boxes: dict[str, BoundingBox], drift: DriftReport, visual_feedback: str, recommendations: list[str] = [], issues: list[InspectionIssue] = [])`, `StageOutput(html_file: str, provider: ProviderSummary, latency_ms: int, style_preset: str | None = None, report: InspectionReport)`, `RunResult(run_id: str, mode: Literal["sketch", "audit"] = "sketch", created_at: str, notes: str, sketch_file: str | None = None, blueprint: Blueprint | None = None, baseline: StageOutput, polished: StageOutput | None = None)`.
  - `app/storage.py`: `RunStore(base_dir: Path)` with methods `create_run_dir() -> tuple[str, Path]`, `save_bytes(run_id: str, filename: str, data: bytes) -> Path`, `save_text(run_id: str, filename: str, content: str) -> Path`, `save_run(run: RunResult) -> Path`, `load_run(run_id: str) -> RunResult`, `resolve_artifact(run_id: str, filename: str) -> Path`.

- [ ] **Step 1: Initialize git repo and install project dependencies**

Create `.gitignore` (ignoring `.venv/`, `__pycache__/`, `.pytest_cache/`, `.env`, `runs/`), `.env.example` (default `OLLAMA_BASE_URL=http://localhost:11434/v1`, `OLLAMA_MODEL=qwen3.5:9b`, `REFINER_BASE_URL=`, `REFINER_MODEL=`, `REFINER_API_KEY=`), and `requirements.txt` (`fastapi`, `uvicorn[standard]`, `python-multipart`, `openai`, `pillow`, `playwright`, `pydantic`, `python-dotenv`, `httpx`, `pytest`).
Run: `git init` (if not already a git repo), `python -m venv .venv`, `.venv\Scripts\pip install -r requirements.txt`, `.venv\Scripts\playwright install chromium`.
Expected: `pytest` and `playwright` available inside `.venv`.

- [ ] **Step 2: Write failing tests in `tests/test_schemas_and_storage.py`**

```python
import pytest
from pathlib import Path
from app.schemas import (
    Blueprint, BlueprintRegion, DriftReport, InspectionReport,
    ProviderConfig, ProviderSummary, RunResult, StageOutput,
)
from app.storage import RunStore


def _sample_run(run_id: str) -> RunResult:
    report = InspectionReport(
        total_score=85, structure_score=35, layout_score=25,
        accessibility_score=15, visual_score=10,
        desktop_screenshot="baseline_desktop.png",
        mobile_screenshot="baseline_mobile.png",
        console_errors=[], network_warnings=[],
        desktop_overflow=False, mobile_overflow=False,
        blueprint_boxes={},
        drift=DriftReport(missing_ids=[], extra_ids=[], order_inversions=[], has_drift=False),
        visual_feedback="Good match", issues=[],
    )
    return RunResult(
        run_id=run_id, created_at="2026-12-09T11:00:00Z", notes="Sales",
        sketch_file="sketch.jpg",
        blueprint=Blueprint(
            page_title="Sales", layout_type="sidebar-dashboard",
            regions=[BlueprintRegion(id="kpi-1", role="kpi_row", position="top", label="KPI")],
        ),
        baseline=StageOutput(
            html_file="baseline.html",
            provider=ProviderSummary(base_url="http://localhost:11434/v1", model="qwen3.5:9b"),
            latency_ms=1200, report=report,
        ),
    )


def test_provider_summary_never_exposes_api_key():
    cfg = ProviderConfig(base_url="https://api.example.com/v1", model="m", api_key="sk-secret-123")
    summary = cfg.to_summary()
    assert "sk-secret-123" not in summary.model_dump_json()


def test_run_store_roundtrip_and_path_traversal_rejected(tmp_path: Path):
    store = RunStore(tmp_path)
    run_id, _ = store.create_run_dir()
    store.save_text(run_id, "baseline.html", "<html></html>")
    store.save_run(_sample_run(run_id))
    loaded = store.load_run(run_id)
    assert loaded.run_id == run_id
    assert store.resolve_artifact(run_id, "baseline.html").exists()
    for bad in ("../secret.txt", "..\\secret.txt", "/etc/passwd", "sub/file.html"):
        with pytest.raises(ValueError):
            store.resolve_artifact(run_id, bad)
```

- [ ] **Step 3: Run tests to verify failure**

Run: `.venv\Scripts\pytest tests/test_schemas_and_storage.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app'`.

- [ ] **Step 4: Implement `app/__init__.py`, `app/schemas.py`, and `app/storage.py`**

Implement the exact Pydantic models in `app/schemas.py` (`ProviderConfig.to_summary() -> ProviderSummary` strips `api_key`) and `RunStore` in `app/storage.py` (strict regex `[a-zA-Z0-9_-]+` on `run_id` and filename allowlist with `Path.resolve().is_relative_to(run_dir)`).

- [ ] **Step 5: Run tests and verify pass**

Run: `.venv\Scripts\pytest tests/test_schemas_and_storage.py -v`
Expected: PASS (2 passed).

- [ ] **Step 6: Commit**

```bash
git add .gitignore .env.example requirements.txt docs/superpowers/ app/__init__.py app/schemas.py app/storage.py tests/test_schemas_and_storage.py
git commit -m "feat: add schemas, safe run storage, and project setup"
```

---

### Task 2: OpenAI-Compatible LLM Client, Image Resizer & Output Extractors

**Files:**
- Create: `app/llm.py`
- Test: `tests/test_llm.py`

**Interfaces:**
- Consumes: `app/schemas.py` (`ProviderConfig`), `openai.AsyncOpenAI`, `PIL.Image`, `pydantic.BaseModel`.
- Produces:
  - `resize_image_to_data_url(image_bytes: bytes, max_side: int = 1280) -> str` (validates valid image via PIL, resizes preserving aspect ratio if longest side > `max_side`, returns `data:image/jpeg;base64,...`; raises `ValueError` on corrupt/non-image bytes).
  - `extract_json_text(raw: str) -> str` (strips markdown fences and isolates top-level `{...}` JSON object).
  - `extract_html_document(raw: str) -> str` (extracts fenced ` ```html ` block or `<!DOCTYPE html>...</html>` / `<html...>...</html>`).
  - `class LLMError(RuntimeError)` with `status_code: int` (502 for provider/upstream errors, 504 for timeouts).
  - `class LLMClient`:
    - `async def chat_json(self, provider: ProviderConfig, system_prompt: str, user_prompt: str, schema: type[T], images: list[str] | None = None, temperature: float = 0.2) -> T` (calls OpenAI-compatible API, parses via `extract_json_text` + `schema.model_validate_json`, performs at most 1 repair call if JSON/validation fails).
    - `async def chat_html(self, provider: ProviderConfig, system_prompt: str, user_prompt: str, images: list[str] | None = None, temperature: float = 0.3, allow_text_fallback: bool = False) -> tuple[str, bool]` (returns `(html, used_vision)`; when `allow_text_fallback=True` and provider returns HTTP 400 on an image call, retries once without images and returns `(html, False)`).

- [ ] **Step 1: Write failing tests in `tests/test_llm.py`**

```python
import asyncio, io
import pytest
from PIL import Image
from pydantic import BaseModel
from openai import BadRequestError
import httpx
from app.llm import (
    LLMClient, extract_html_document, extract_json_text, resize_image_to_data_url,
)
from app.schemas import ProviderConfig


class _Mini(BaseModel):
    title: str


def _make_png(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (20, 40, 80)).save(buf, format="PNG")
    return buf.getvalue()


def test_resize_image_caps_longest_side_and_rejects_corrupt_bytes():
    url = resize_image_to_data_url(_make_png(2560, 1280), max_side=1280)
    assert url.startswith("data:image/jpeg;base64,")
    with pytest.raises(ValueError):
        resize_image_to_data_url(b"not-an-image")


def test_extract_json_and_html_from_noisy_llm_output():
    assert extract_json_text('Sure!\n```json\n{"title": "OK"}\n```\nDone') == '{"title": "OK"}'
    html = extract_html_document("Here it is:\n```html\n<!DOCTYPE html><html><body>Hi</body></html>\n```")
    assert html.startswith("<!DOCTYPE html>") and html.endswith("</html>")


def test_chat_json_repairs_once_on_invalid_json(monkeypatch):
    calls = []
    async def fake_raw(self, provider, messages, temperature):
        calls.append(messages)
        return "not json" if len(calls) == 1 else '{"title": "Fixed"}'
    monkeypatch.setattr(LLMClient, "_complete", fake_raw)
    res = asyncio.run(LLMClient().chat_json(
        ProviderConfig(base_url="http://localhost:11434/v1", model="q"),
        "sys", "usr", _Mini,
    ))
    assert res.title == "Fixed" and len(calls) == 2


def test_chat_html_falls_back_to_text_only_on_http_400(monkeypatch):
    calls = []
    async def fake_raw(self, provider, messages, temperature):
        calls.append(messages)
        if len(calls) == 1:
            req = httpx.Request("POST", "http://example.com/v1/chat/completions")
            resp = httpx.Response(400, request=req)
            raise BadRequestError("image not supported", response=resp, body=None)
        return "<!DOCTYPE html><html><body>Polished</body></html>"
    monkeypatch.setattr(LLMClient, "_complete", fake_raw)
    html, used_vision = asyncio.run(LLMClient().chat_html(
        ProviderConfig(base_url="http://example.com/v1", model="coder"),
        "sys", "usr", images=["data:image/jpeg;base64,AAA"], allow_text_fallback=True,
    ))
    assert "Polished" in html and used_vision is False and len(calls) == 2
```

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv\Scripts\pytest tests/test_llm.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.llm'`.

- [ ] **Step 3: Implement `app/llm.py`**

Implement `resize_image_to_data_url`, `extract_json_text`, `extract_html_document`, `LLMError`, and `LLMClient` (timeout=180s for local 9B thinking models, clean mapping of `APITimeoutError` → 504 and `APIConnectionError`/`APIStatusError` → 502).

- [ ] **Step 4: Run tests and verify pass**

Run: `.venv\Scripts\pytest tests/test_llm.py -v`
Expected: PASS (4 passed).

- [ ] **Step 5: Commit**

```bash
git add app/llm.py tests/test_llm.py
git commit -m "feat: add OpenAI-compatible LLM client, image resizer, and parsers"
```

---

### Task 3: Playwright UI Quality Inspector & Scoring Engine

**Files:**
- Create: `app/inspector.py`
- Test: `tests/test_inspector.py`

**Interfaces:**
- Consumes: `app/schemas.py` (`Blueprint`, `BoundingBox`, `DriftReport`, `InspectionIssue`, `InspectionReport`, `ProviderConfig`), `app/llm.py` (`LLMClient`, `resize_image_to_data_url`), `playwright.async_api`.
- Produces:
  - `VisualEval(BaseModel)`: `(visual_score: int, visual_feedback: str, recommendations: list[str] = [])` (clamped 0..20 in sketch mode, 0..30 in audit mode) used as the Pydantic schema for the Fixed-Judge VLM alignment/critique call.
  - `compute_structural_drift(blueprint: Blueprint, actual_boxes: dict[str, BoundingBox], baseline_boxes: dict[str, BoundingBox] | None = None) -> DriftReport`:
    - `missing_ids`: Blueprint region IDs absent from `actual_boxes`.
    - `extra_ids`: IDs in `actual_boxes` not in Blueprint.
    - `order_inversions`: when `baseline_boxes` is provided, for common IDs whose baseline vertical separation `|y_a - y_b| >= 40` or horizontal separation `|x_a - x_b| >= 80`, record pairs whose top/left order flipped in `actual_boxes`.
    - `has_drift = bool(missing_ids or extra_ids or order_inversions)`.
  - `compute_quality_score(blueprint_count: int, drift: DriftReport, console_errors: list[str], desktop_overflow: bool, mobile_overflow: bool, contrast_failures: int, a11y_failures: int, visual_raw_score: int) -> tuple[int, int, int, int, int]`:
    - Returns `(total, structure_score [0..35], layout_score [0..25], accessibility_score [0..20], visual_score [0..20])`.
  - `async def inspect_html(html: str, blueprint: Blueprint, sketch_data_url: str, run_dir: Path, prefix: str, judge_provider: ProviderConfig, llm: LLMClient, baseline_boxes: dict[str, BoundingBox] | None = None, skip_vlm: bool = False) -> InspectionReport`:
    - Launches Chromium via `async_playwright()` inside `try...finally` (always closes browser/context).
    - Renders `html` at Desktop `1440×900` and Mobile `375×812`, saves `{prefix}_desktop.png` and `{prefix}_mobile.png` in `run_dir`.
    - Captures `console` errors, `pageerror`, and `requestfailed` (recorded as `network_warnings`, never crashes).
    - Runs injected JS audit inside Playwright to measure `desktop_overflow` / `mobile_overflow` (`scrollWidth > innerWidth + 1`), bounding boxes of `[data-blueprint-id]`, WCAG AA text contrast ratio (`>= 4.5` normal, `>= 3.0` large `>= 24px` or `>= 18.66px` bold) walking ancestor background colors, missing `img[alt]`, and unlabeled `<button>`/`<input>`.
    - Calls Fixed-Judge VLM (`llm.chat_json` with `sketch_data_url` + resized desktop screenshot) unless `skip_vlm=True` (for offline deterministic tests), producing `visual_raw_score` (0–20) and `visual_feedback`.

- [ ] **Step 1: Write failing tests in `tests/test_inspector.py`**

```python
import asyncio
from pathlib import Path
from app.inspector import compute_quality_score, compute_structural_drift, inspect_html
from app.llm import LLMClient
from app.schemas import Blueprint, BlueprintRegion, BoundingBox, ProviderConfig


def _bp() -> Blueprint:
    return Blueprint(
        page_title="Dash", layout_type="grid",
        regions=[
            BlueprintRegion(id="header", role="header", position="top", label="Header"),
            BlueprintRegion(id="kpi", role="kpi_row", position="middle", label="KPI"),
        ],
    )


def test_structural_drift_detects_missing_extra_and_order_inversion():
    base = {
        "header": BoundingBox(x=0, y=0, width=1000, height=60),
        "kpi": BoundingBox(x=0, y=100, width=1000, height=120),
    }
    swapped = {
        "header": BoundingBox(x=0, y=200, width=1000, height=60),
        "kpi": BoundingBox(x=0, y=10, width=1000, height=120),
        "rogue": BoundingBox(x=0, y=400, width=200, height=40),
    }
    drift = compute_structural_drift(_bp(), swapped, baseline_boxes=base)
    assert drift.has_drift is True
    assert drift.extra_ids == ["rogue"]
    assert len(drift.order_inversions) == 1


def test_quality_score_bounds_and_weights():
    drift = compute_structural_drift(
        _bp(),
        {"header": BoundingBox(x=0, y=0, width=100, height=50), "kpi": BoundingBox(x=0, y=80, width=100, height=50)},
    )
    total, s, l, a, v = compute_quality_score(2, drift, [], False, False, 0, 0, 20)
    assert (total, s, l, a, v) == (100, 35, 25, 20, 20)


def test_playwright_inspect_detects_overflow_contrast_and_missing_id(tmp_path: Path):
    bad_html = """<!DOCTYPE html><html><body style="background:#ffffff;margin:0">
      <header data-blueprint-id="header" style="color:#eeeeee;background:#ffffff;width:2000px">Low contrast</header>
      <button></button>
    </body></html>"""
    report = asyncio.run(inspect_html(
        html=bad_html, blueprint=_bp(), sketch_data_url="", run_dir=tmp_path,
        prefix="baseline", judge_provider=ProviderConfig(base_url="http://localhost:11434/v1", model="q"),
        llm=LLMClient(), skip_vlm=True,
    ))
    assert report.desktop_overflow is True
    assert "kpi" in report.drift.missing_ids
    assert report.accessibility_score < 20
    assert (tmp_path / "baseline_desktop.png").exists()
    assert (tmp_path / "baseline_mobile.png").exists()
```

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv\Scripts\pytest tests/test_inspector.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.inspector'`.

- [ ] **Step 3: Implement `app/inspector.py`**

Implement `compute_structural_drift`, `compute_quality_score`, Playwright DOM/WCAG JS audit, screenshot capture (with `wait_until="load"` and 15s timeout so CDN slowness/offline doesn't hang), and Fixed-Judge VLM alignment check.

- [ ] **Step 4: Run tests and verify pass**

Run: `.venv\Scripts\pytest tests/test_inspector.py -v`
Expected: PASS (3 passed, including real headless Chromium verification).

- [ ] **Step 5: Commit**

```bash
git add app/inspector.py tests/test_inspector.py
git commit -m "feat: add Playwright UI inspector, WCAG audit, drift detector, and scorer"
```

---

### Task 4: Sketch-to-Baseline & Locked-Blueprint Polish Pipeline

**Files:**
- Create: `app/pipeline.py`
- Test: `tests/test_pipeline.py`

**Interfaces:**
- Consumes: `app/schemas.py`, `app/storage.py` (`RunStore`), `app/llm.py` (`LLMClient`, `resize_image_to_data_url`), `app/inspector.py` (`inspect_html`).
- Produces:
  - `STYLE_PRESETS: dict[str, dict[str, str]]` (`clean_saas`, `executive_slate`, `minimal_editorial`) carrying concrete `ui-ux-pro-max` semantic color tokens, typography (`IBM Plex Sans` / `JetBrains Mono` / `Plus Jakarta Sans`), 4/8px spacing, contrast ≥ 4.5:1, and no-emoji-icon rules.
  - `async def run_baseline_pipeline(image_bytes: bytes, notes: str, baseline_provider: ProviderConfig, store: RunStore, llm: LLMClient) -> RunResult`:
    - Resizes image (≤ 1280px), creates run dir, saves `sketch.jpg`.
    - Stage A: Vision → `Blueprint` (`blueprint.json`).
    - Stage B: Baseline HTML (`baseline.html`) with strict `data-blueprint-id` contract.
    - Stage C: `inspect_html` → saves `baseline_report.json` + `run.json`, returns `RunResult`.
  - `async def run_audit_pipeline(html: str, notes: str, inspector_provider: ProviderConfig, store: RunStore, llm: LLMClient) -> RunResult`: saves `baseline.html`, runs `inspect_html(..., blueprint=None, sketch_data_url=None)`, returns `RunResult(mode="audit")`.
  - `async def run_polish_pipeline(run_id: str, refiner_provider: ProviderConfig, inspector_provider: ProviderConfig, style_preset: str, extra_instructions: str, store: RunStore, llm: LLMClient) -> RunResult`: supports both `mode="sketch"` (locked Blueprint) and `mode="audit"` (applies Inspector recommendations while preserving layout/content).
    - Loads `run.json`, always reads `baseline.html` (never chains from old `polished.html`) and `baseline_desktop.png`.
    - Calls `llm.chat_html(..., allow_text_fallback=True)` with locked `blueprint.json`, `baseline.html`, Inspector issues, and `STYLE_PRESETS[style_preset]`.
    - Saves `polished.html` (overwriting prior polish slot) and re-inspects with `inspector_provider` (Fixed Judge) passing `baseline_boxes=run.baseline.report.blueprint_boxes`.
    - Updates `run.polished` and persists `run.json`, returning updated `RunResult`.

- [ ] **Step 1: Write failing tests in `tests/test_pipeline.py`**

```python
import asyncio, io
from pathlib import Path
from PIL import Image
from app.pipeline import STYLE_PRESETS, run_baseline_pipeline, run_polish_pipeline
from app.schemas import Blueprint, BlueprintRegion, ProviderConfig
from app.storage import RunStore


def _sketch_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (245, 245, 245)).save(buf, format="PNG")
    return buf.getvalue()


class _FakeLLM:
    def __init__(self):
        self.polish_inputs = []
        self.judge_models = []

    async def chat_json(self, provider, system_prompt, user_prompt, schema, images=None, temperature=0.2):
        if schema is Blueprint:
            return Blueprint(
                page_title="Sales Dashboard", layout_type="sidebar-dashboard",
                regions=[BlueprintRegion(id="kpi-row", role="kpi_row", position="top", label="KPI")],
            )
        self.judge_models.append(provider.model)
        return schema(visual_score=16, visual_feedback="Matches sketch well")

    async def chat_html(self, provider, system_prompt, user_prompt, images=None, temperature=0.3, allow_text_fallback=False):
        if allow_text_fallback:
            self.polish_inputs.append(user_prompt)
            return ('<!DOCTYPE html><html><body style="background:#0F172A;color:#F8FAFC"><section data-blueprint-id="kpi-row">Polished</section></body></html>', False)
        return ('<!DOCTYPE html><html><body style="background:#ffffff;color:#111111"><section data-blueprint-id="kpi-row">Baseline</section></body></html>', True)


def test_baseline_and_polish_always_refine_from_baseline_with_fixed_judge(tmp_path: Path):
    store = RunStore(tmp_path)
    llm = _FakeLLM()
    base_cfg = ProviderConfig(base_url="http://localhost:11434/v1", model="qwen3.5:9b")
    ref_cfg = ProviderConfig(base_url="https://api.other/v1", model="gemini-pro", api_key="sk-test")

    run = asyncio.run(run_baseline_pipeline(_sketch_bytes(), "Sales", base_cfg, store, llm))
    assert run.baseline.report.drift.has_drift is False
    assert (tmp_path / run.run_id / "baseline.html").exists()

    run2 = asyncio.run(run_polish_pipeline(run.run_id, ref_cfg, base_cfg, "clean_saas", "", store, llm))
    run3 = asyncio.run(run_polish_pipeline(run.run_id, ref_cfg, base_cfg, "executive_slate", "", store, llm))
    assert run2.polished is not None and run3.polished is not None
    assert all("Baseline" in p and "Polished" not in p for p in llm.polish_inputs)
    assert llm.judge_models == ["qwen3.5:9b", "qwen3.5:9b", "qwen3.5:9b"]
    assert "sk-test" not in (tmp_path / run.run_id / "run.json").read_text(encoding="utf-8")
    assert set(STYLE_PRESETS) >= {"clean_saas", "executive_slate", "minimal_editorial"}
```

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv\Scripts\pytest tests/test_pipeline.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.pipeline'`.

- [ ] **Step 3: Implement `app/pipeline.py`**

Implement `STYLE_PRESETS` (concrete `ui-ux-pro-max` color tokens, typography, spacing, WCAG rules), focused prompts for Analyzer / Baseline Generator / Refiner, `run_baseline_pipeline`, and `run_polish_pipeline`.

- [ ] **Step 4: Run tests and verify pass**

Run: `.venv\Scripts\pytest tests/test_pipeline.py -v`
Expected: PASS (1 passed).

- [ ] **Step 5: Commit**

```bash
git add app/pipeline.py tests/test_pipeline.py
git commit -m "feat: add sketch-to-baseline and locked-blueprint polish pipeline"
```

---

### Task 5: FastAPI Server, Web Studio UI (`ui-ux-pro-max`) & End-to-End Tests

**Files:**
- Create: `app/main.py`
- Create: `static/index.html`
- Create: `static/app.js`
- Create: `README.md`
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `app/schemas.py`, `app/storage.py`, `app/llm.py` (`LLMClient`, `LLMError`), `app/pipeline.py` (`STYLE_PRESETS`, `run_baseline_pipeline`, `run_polish_pipeline`).
- Produces:
  - FastAPI `app` (`create_app(store: RunStore | None = None, llm: LLMClient | None = None) -> FastAPI`) exposing:
    - `GET /` → serves `static/index.html`
    - `GET /api/health` → `{"status": "ok", "ollama_reachable": bool, "default_model": str, "style_presets": list[str]}`
    - `POST /api/runs/baseline` → validates extension/content-type (`JPG`/`PNG`/`WebP`) and size `<= 10 MB` (returns 400/413 on invalid input), parses optional `provider_config` JSON (defaults to `.env` Ollama config), returns `RunResult` (maps `LLMError` → 502/504)
    - `POST /api/runs/audit` → JSON `{html, notes?, provider_config?}` (validates non-empty HTML `<= 2 MB`), audits existing UI and returns `RunResult(mode="audit")` with concrete `recommendations[]`
    - `POST /api/runs/{run_id}/polish` → JSON body `{refiner_provider_config, inspector_provider_config?, style_preset, extra_instructions}`, returns updated `RunResult`
    - `GET /api/runs/{run_id}` → returns `RunResult` (404 if missing)
    - `GET /api/runs/{run_id}/artifacts/{filename}` → serves artifact safely via `RunStore.resolve_artifact` (400 on invalid path, 404 if missing)
  - Web Studio UI (`static/index.html`, `static/app.js`):
    - Verified `ui-ux-pro-max` **Code Dark (OLED)** palette (`#0F172A` bg, `#1B2336` card, `#F8FAFC` text, `#94A3B8` muted, `#475569` border, `#22C55E` accent CTA with `#0F172A` text, `#EF4444` destructive), `JetBrains Mono` headings + `IBM Plex Sans` body, inline SVG icons only (zero emoji icons), visible focus states, `prefers-reduced-motion`, responsive layout.
    - Controls: drag-and-drop sketch upload + notes, Baseline Model config (defaults to local Ollama `qwen3.5:9b`), Polish Model config (preset dropdown: Ollama / Gemini OpenAI-compatible / OpenRouter / Custom + API Key password input kept only in memory), Style Preset selector, "Generate Baseline" button, "Polish dengan AI Lain" button, Desktop/Mobile preview toggle, sandboxed `<iframe sandbox="allow-scripts">` for Baseline & Polished previews, side-by-side comparison tabs (Sketch | Baseline | Polished | Blueprint JSON | HTML Code), Quality Score breakdown + Delta badge + Structural Drift Warning banner + Copy/Download HTML buttons.

- [ ] **Step 1: Write failing API tests in `tests/test_api.py`**

```python
import io, json
from pathlib import Path
from PIL import Image
from fastapi.testclient import TestClient
from app.main import create_app
from app.schemas import Blueprint, BlueprintRegion
from app.storage import RunStore


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (600, 400), (250, 250, 250)).save(buf, format="PNG")
    return buf.getvalue()


class _StubLLM:
    async def chat_json(self, provider, system_prompt, user_prompt, schema, images=None, temperature=0.2):
        if schema is Blueprint:
            return Blueprint(
                page_title="Demo", layout_type="grid",
                regions=[BlueprintRegion(id="main", role="card", position="center", label="Main")],
            )
        return schema(visual_score=18, visual_feedback="Aligned")

    async def chat_html(self, provider, system_prompt, user_prompt, images=None, temperature=0.3, allow_text_fallback=False):
        return ('<!DOCTYPE html><html><body style="background:#0F172A;color:#F8FAFC"><div data-blueprint-id="main">OK</div></body></html>', True)


def test_api_upload_validation_run_flow_and_path_traversal(tmp_path: Path):
    client = TestClient(create_app(store=RunStore(tmp_path), llm=_StubLLM()))
    assert client.get("/").status_code == 200
    assert client.get("/api/health").status_code == 200

    bad = client.post("/api/runs/baseline", files={"image": ("note.txt", b"hello", "text/plain")})
    assert bad.status_code == 400
    too_big = client.post("/api/runs/baseline", files={"image": ("big.png", b"0" * (10 * 1024 * 1024 + 1), "image/png")})
    assert too_big.status_code == 413

    res = client.post(
        "/api/runs/baseline",
        files={"image": ("sketch.png", _png_bytes(), "image/png")},
        data={"notes": "Demo", "provider_config": json.dumps({"base_url": "http://localhost:11434/v1", "model": "qwen3.5:9b", "api_key": "sk-hide"})},
    )
    assert res.status_code == 200
    body = res.json()
    assert "sk-hide" not in json.dumps(body)
    run_id = body["run_id"]

    polished = client.post(
        f"/api/runs/{run_id}/polish",
        json={
            "refiner_provider_config": {"base_url": "https://api.example/v1", "model": "gemini", "api_key": "sk-ref"},
            "style_preset": "clean_saas",
            "extra_instructions": "",
        },
    )
    assert polished.status_code == 200 and polished.json()["polished"] is not None
    assert "sk-ref" not in json.dumps(polished.json())

    assert client.get(f"/api/runs/{run_id}/artifacts/baseline.html").status_code == 200
    assert client.get(f"/api/runs/{run_id}/artifacts/..%2F..%2F.env").status_code in (400, 404)
```

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv\Scripts\pytest tests/test_api.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.main'`.

- [ ] **Step 3: Implement `app/main.py`, `static/index.html`, `static/app.js`, and `README.md`**

Implement the FastAPI endpoints with strict upload validation (extension/MIME + 10 MB cap), error mapping (`ValueError` → 400, `FileNotFoundError` → 404, `LLMError` → 502/504), Studio UI using the exact `ui-ux-pro-max` palette/typography/accessibility checklist above, and concise `README.md` with run/test instructions.

- [ ] **Step 4: Run full test suite and inspect Studio UI with Playwright**

Run: `.venv\Scripts\pytest -v`
Expected: ALL tests PASS (zero skipped/failed).
Also verify `static/index.html` renders cleanly in Playwright at `1440×900` and `375×812` with zero console errors and zero horizontal overflow.

- [ ] **Step 5: Commit**

```bash
git add app/main.py static/index.html static/app.js README.md tests/test_api.py
git commit -m "feat: add FastAPI server, SketchLens Studio UI, and API tests"
```
