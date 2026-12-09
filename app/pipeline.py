import io
import json
import re
import time
import zipfile
from datetime import datetime, timezone

from app.inspector import inspect_html, inspect_screenshot
from app.llm import LLMClient, _is_ollama_url, resize_image_to_data_url
from app.schemas import Blueprint, ProviderConfig, RunResult, StageOutput
from app.storage import RunStore

STYLE_PRESETS: dict[str, dict[str, str]] = {
    "clean_saas": {
        "name": "Clean SaaS (Light)",
        "tokens": (
            "Background #F8FAFC, surface cards #FFFFFF with 1px #E2E8F0 border, primary text #0F172A, "
            "secondary text #475569 (>=4.5:1 contrast), primary accent #2563EB (on-accent #FFFFFF), "
            "success #15803D, danger #DC2626. Fonts: Plus Jakarta Sans headings + Inter body, tabular-nums for metrics."
        ),
    },
    "executive_slate": {
        "name": "Executive Slate (Dark)",
        "tokens": (
            "Background #0F172A, elevated card #1B2336 with 1px #334155 border, primary text #F8FAFC, "
            "muted text #94A3B8 (>=4.5:1 contrast), accent #22C55E (on-accent #0F172A), "
            "danger #EF4444. Fonts: JetBrains Mono headings/numbers + IBM Plex Sans body, tabular-nums for metrics."
        ),
    },
    "minimal_editorial": {
        "name": "Minimal Editorial",
        "tokens": (
            "Warm paper background #FAF9F6, card #FFFFFF with crisp 1px #D6D3D1 border, ink text #1C1917, "
            "muted #57534E (>=4.5:1 contrast), accent #0F766E (on-accent #FFFFFF). "
            "Generous 24px/32px whitespace rhythm, restrained shadows, high typographic clarity."
        ),
    },
}

_UI_UX_RULES = (
    "- Follow 4/8px spacing rhythm and responsive breakpoints (no horizontal scroll at 1440px or 375px).\n"
    "- Maintain WCAG AA text contrast >= 4.5:1 (normal text) and >= 3.0:1 (large headings).\n"
    "- Use inline SVG icons only — NEVER use emojis as UI icons.\n"
    "- Every button/input must have a clear visible label or aria-label; every <img> must have descriptive alt text.\n"
    "- Use Tailwind CSS CDN (<script src=\"https://cdn.tailwindcss.com\"></script>) and Chart.js CDN "
    "(<script src=\"https://cdn.jsdelivr.net/npm/chart.js\"></script>) only if charts are present.\n"
    "- Use realistic domain sample data (no lorem ipsum) and tabular-nums on numeric KPIs/tables.\n"
    "- Keep the HTML clean and concise (~100-180 lines total, max 6 data points per chart/table) so it finishes cleanly without truncation.\n"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def run_baseline_pipeline(
    image_bytes: bytes,
    notes: str,
    baseline_provider: ProviderConfig,
    store: RunStore,
    llm: LLMClient,
) -> RunResult:
    max_side = 896 if _is_ollama_url(baseline_provider.base_url) else 1280
    sketch_data_url = resize_image_to_data_url(image_bytes, max_side=max_side)
    run_id, run_dir = store.create_run_dir()
    store.save_bytes(run_id, "sketch.jpg", image_bytes)

    t0 = time.perf_counter()

    # Stage A: Sketch Analyzer -> Blueprint JSON
    analyzer_sys = (
        "You are an expert UI Layout Analyst. Extract the exact structural layout of a hand-drawn UI sketch "
        "into a strict JSON Blueprint. Preserve every visible region, handwritten label, and relative position. "
        "Return JSON only."
    )
    analyzer_user = (
        f"User notes: {notes or 'None'}\n"
        "Analyze the attached hand-drawn UI sketch and return JSON matching this schema:\n"
        f"{json.dumps(Blueprint.model_json_schema())}\n"
        "Use short kebab-case `id` values (e.g. 'sidebar', 'top-bar', 'kpi-row', 'sales-chart', 'orders-table'). "
        "Capture every distinct UI block shown on paper without inventing unrequested sections."
    )
    blueprint = await llm.chat_json(
        provider=baseline_provider,
        system_prompt=analyzer_sys,
        user_prompt=analyzer_user,
        schema=Blueprint,
        images=[sketch_data_url],
        temperature=0.1,
    )
    store.save_text(run_id, "blueprint.json", blueprint.model_dump_json(indent=2))

    # Stage B: Baseline Code Generator
    gen_sys = (
        "You are a precise Frontend Engineer. Build a single standalone HTML file that faithfully reproduces "
        "the exact layout and components of the hand-drawn sketch and Blueprint JSON. Return ONLY valid HTML."
    )
    gen_user = (
        f"User notes: {notes or 'None'}\n"
        f"Locked Layout Blueprint JSON:\n{blueprint.model_dump_json(indent=2)}\n\n"
        "Strict requirements:\n"
        "- Reproduce the exact region placement and hierarchy shown in the sketch.\n"
        "- EVERY region in `blueprint.regions` MUST appear in the DOM with `data-blueprint-id=\"<id>\"`.\n"
        "- Do NOT add extra `data-blueprint-id` attributes outside the Blueprint.\n"
        f"{_UI_UX_RULES}"
        f"- Default visual tokens: {STYLE_PRESETS['clean_saas']['tokens']}\n"
        "Return a complete standalone `<!DOCTYPE html>...</html>` document."
    )
    baseline_html, used_vision = await llm.chat_html(
        provider=baseline_provider,
        system_prompt=gen_sys,
        user_prompt=gen_user,
        images=[sketch_data_url],
        temperature=0.2,
        allow_text_fallback=False,
    )
    store.save_text(run_id, "baseline.html", baseline_html)

    # Stage C: Auto UI Quality Inspector
    report = await inspect_html(
        html=baseline_html,
        blueprint=blueprint,
        sketch_data_url=sketch_data_url,
        run_dir=run_dir,
        prefix="baseline",
        judge_provider=baseline_provider,
        llm=llm,
    )
    store.save_text(run_id, "baseline_report.json", report.model_dump_json(indent=2))

    latency_ms = int((time.perf_counter() - t0) * 1000)
    run = RunResult(
        run_id=run_id,
        mode="sketch",
        created_at=_now_iso(),
        notes=notes,
        sketch_file="sketch.jpg",
        blueprint=blueprint,
        baseline=StageOutput(
            html_file="baseline.html",
            provider=baseline_provider.to_summary(),
            latency_ms=latency_ms,
            used_vision=used_vision,
            report=report,
        ),
    )
    store.save_run(run)
    return run


async def run_audit_pipeline(
    html: str,
    notes: str,
    inspector_provider: ProviderConfig,
    store: RunStore,
    llm: LLMClient,
) -> RunResult:
    run_id, run_dir = store.create_run_dir()
    t0 = time.perf_counter()
    store.save_text(run_id, "baseline.html", html)

    report = await inspect_html(
        html=html,
        blueprint=None,
        sketch_data_url=None,
        run_dir=run_dir,
        prefix="baseline",
        judge_provider=inspector_provider,
        llm=llm,
    )
    store.save_text(run_id, "baseline_report.json", report.model_dump_json(indent=2))

    latency_ms = int((time.perf_counter() - t0) * 1000)
    run = RunResult(
        run_id=run_id,
        mode="audit",
        created_at=_now_iso(),
        notes=notes,
        sketch_file=None,
        blueprint=None,
        baseline=StageOutput(
            html_file="baseline.html",
            provider=inspector_provider.to_summary(),
            latency_ms=latency_ms,
            used_vision=inspector_provider.send_image,
            report=report,
        ),
    )
    store.save_run(run)
    return run


async def run_audit_image_pipeline(
    image_bytes: bytes,
    notes: str,
    inspector_provider: ProviderConfig,
    store: RunStore,
    llm: LLMClient,
) -> RunResult:
    # Validate & verify image before creating run directory
    resize_image_to_data_url(image_bytes, max_side=1280)
    run_id, _ = store.create_run_dir()
    t0 = time.perf_counter()
    store.save_bytes(run_id, "ui_screenshot.jpg", image_bytes)

    report = await inspect_screenshot(
        image_bytes=image_bytes,
        notes=notes,
        screenshot_filename="ui_screenshot.jpg",
        judge_provider=inspector_provider,
        llm=llm,
    )
    store.save_text(run_id, "baseline_report.json", report.model_dump_json(indent=2))

    latency_ms = int((time.perf_counter() - t0) * 1000)
    run = RunResult(
        run_id=run_id,
        mode="audit_image",
        created_at=_now_iso(),
        notes=notes,
        sketch_file="ui_screenshot.jpg",
        blueprint=None,
        baseline=StageOutput(
            html_file=None,
            provider=inspector_provider.to_summary(),
            latency_ms=latency_ms,
            used_vision=True,
            report=report,
        ),
    )
    store.save_run(run)
    return run


async def run_polish_pipeline(
    run_id: str,
    refiner_provider: ProviderConfig,
    inspector_provider: ProviderConfig,
    style_preset: str,
    extra_instructions: str,
    store: RunStore,
    llm: LLMClient,
) -> RunResult:
    run = store.load_run(run_id)
    run_dir = store.resolve_artifact(run_id, "run.json").parent
    baseline_png = store.resolve_artifact(run_id, run.baseline.report.desktop_screenshot).read_bytes()
    baseline_img_url = resize_image_to_data_url(baseline_png, max_side=1280)

    preset = STYLE_PRESETS.get(style_preset, STYLE_PRESETS["clean_saas"])
    issues_text = "\n".join(f"- [{i.category}/{i.severity}] {i.message}" for i in run.baseline.report.issues) or "- None"
    recs_text = "\n".join(f"- {r}" for r in run.baseline.report.recommendations) or "- Polish visual hierarchy & spacing"

    t0 = time.perf_counter()

    if run.mode == "audit_image" or run.baseline.html_file is None:
        refiner_sys = (
            "You are a Senior UI/UX Engineer rebuilding and upgrading an existing UI from its screenshot "
            "based on a UI Quality Audit. Preserve the original layout intent and content while fixing every "
            "visual hierarchy, spacing, readability, contrast, and responsive issue. Return ONLY standalone HTML."
        )
        refiner_user = (
            f"Target Style Preset ({preset['name']}):\n{preset['tokens']}\n\n"
            f"Original Notes: {run.notes or 'None'}\n"
            f"Extra Revision Instructions: {extra_instructions or 'None'}\n\n"
            f"Visual Critique:\n{run.baseline.report.visual_feedback}\n\n"
            f"Actionable Recommendations to Apply:\n{recs_text}\n\n"
            f"UI/UX Standards:\n{_UI_UX_RULES}\n"
            "Rebuild the interface shown in the attached screenshot as a polished standalone `<!DOCTYPE html>...</html>`."
        )
        allow_fallback = False
    elif run.mode == "sketch" and run.blueprint is not None:
        baseline_html = store.resolve_artifact(run_id, run.baseline.html_file).read_text(encoding="utf-8")
        refiner_sys = (
            "You are a Senior UI/UX Engineer polishing an existing baseline HTML page. "
            "Upgrade visual aesthetics, typography, spacing, and WCAG accessibility while STRICTLY LOCKING "
            "the layout structure and region order from the Blueprint JSON. Return ONLY standalone HTML."
        )
        refiner_user = (
            f"Target Style Preset ({preset['name']}):\n{preset['tokens']}\n\n"
            f"Extra User Instructions: {extra_instructions or 'None'}\n\n"
            f"LOCKED Blueprint JSON (DO NOT remove, rename, add, or reorder these regions):\n"
            f"{run.blueprint.model_dump_json(indent=2)}\n\n"
            f"Inspector Findings to Fix:\n{issues_text}\n\n"
            f"Actionable Recommendations:\n{recs_text}\n\n"
            f"UI/UX Standards:\n{_UI_UX_RULES}\n"
            "CRITICAL LOCK RULE: Keep EVERY `data-blueprint-id` from the Blueprint JSON in the same relative "
            "top-to-bottom and left-to-right layout positions as the baseline.\n\n"
            f"Baseline HTML to Polish:\n{baseline_html}"
        )
        allow_fallback = True
    else:
        baseline_html = store.resolve_artifact(run_id, run.baseline.html_file).read_text(encoding="utf-8")
        refiner_sys = (
            "You are a Senior UI/UX Engineer revising an existing HTML interface based on a Playwright + VLM "
            "UI Quality Audit. Fix every accessibility, responsive overflow, runtime, and visual hierarchy issue "
            "while preserving the page's core content and purpose. Return ONLY standalone HTML."
        )
        refiner_user = (
            f"Target Style Preset ({preset['name']}):\n{preset['tokens']}\n\n"
            f"Extra User Instructions: {extra_instructions or 'None'}\n\n"
            f"Inspector Findings to Fix:\n{issues_text}\n\n"
            f"Actionable Recommendations:\n{recs_text}\n\n"
            f"UI/UX Standards:\n{_UI_UX_RULES}\n"
            f"Original HTML to Revise:\n{baseline_html}"
        )
        allow_fallback = True

    polished_html, used_vision = await llm.chat_html(
        provider=refiner_provider,
        system_prompt=refiner_sys,
        user_prompt=refiner_user,
        images=[baseline_img_url],
        temperature=0.25,
        allow_text_fallback=allow_fallback,
    )
    store.save_text(run_id, "polished.html", polished_html)

    sketch_data_url = None
    if run.mode == "sketch" and run.sketch_file:
        sketch_bytes = store.resolve_artifact(run_id, run.sketch_file).read_bytes()
        sketch_data_url = resize_image_to_data_url(sketch_bytes, max_side=1280)

    # Re-Inspect with Fixed Judge (same Inspector VLM, never self-judged by Refiner)
    polished_report = await inspect_html(
        html=polished_html,
        blueprint=run.blueprint,
        sketch_data_url=sketch_data_url,
        run_dir=run_dir,
        prefix="polished",
        judge_provider=inspector_provider,
        llm=llm,
        baseline_boxes=run.baseline.report.blueprint_boxes if run.blueprint else None,
    )
    store.save_text(run_id, "polished_report.json", polished_report.model_dump_json(indent=2))

    latency_ms = int((time.perf_counter() - t0) * 1000)
    run.polished = StageOutput(
        html_file="polished.html",
        provider=refiner_provider.to_summary(),
        latency_ms=latency_ms,
        style_preset=style_preset,
        used_vision=used_vision,
        report=polished_report,
    )
    store.save_run(run)
    return run


EXPORT_TARGETS: dict[str, dict[str, str]] = {
    "nextjs": {
        "name": "Next.js (App Router TSX)",
        "filename": "page.tsx",
        "artifact": "export_nextjs.tsx",
    },
    "apps_script": {
        "name": "Google Apps Script (HtmlService Bundle)",
        "filename": "apps-script-dashboard.zip",
        "artifact": "apps-script-dashboard.zip",
    },
}

_GAS_MANIFEST_JSON = json.dumps(
    {
        "timeZone": "Asia/Jakarta",
        "dependencies": {},
        "exceptionLogging": "STACKDRIVER",
        "runtimeVersion": "V8",
        "webapp": {"executeAs": "USER_DEPLOYING", "access": "ANYONE_ANONYMOUS"},
    },
    indent=2,
)

_GAS_README = """# Google Apps Script Dashboard Bundle

## Folder Structure
- `appsscript.json` — Manifest (Asia/Jakarta, V8 runtime, Web App config)
- `Code.gs` — Server-side `doGet()`, `include()`, and `getDashboardData(filters)` reading Google Sheets
- `index.html` — Main HTML template loading `styles.html` and `scripts.html`
- `styles.html` — Custom CSS & theme tokens
- `scripts.html` — Chart.js/UI logic with dual-mode loader (`google.script.run` in GAS, sample data locally)

## Quick Deploy
### Option A — Apps Script Editor (Browser)
1. Open your Google Sheet → **Extensions → Apps Script**.
2. Paste `Code.gs` into `Code.gs`.
3. Create HTML files named `index`, `styles`, and `scripts` and paste the contents of `index.html`, `styles.html`, and `scripts.html`.
4. Adjust the Sheet name & columns in `getDashboardData()` inside `Code.gs`.
5. Click **Deploy → New deployment → Web app**.

### Option B — `clasp` CLI
```bash
npm install -g @google/clasp
clasp login
cd apps-script-dashboard
clasp create --type webapp --title "Dashboard"
clasp push
```
"""


_STYLE_BLOCK_RE = re.compile(r"<style\b[^>]*>(.*?)</style>", re.DOTALL | re.IGNORECASE)
_INLINE_SCRIPT_RE = re.compile(r"<script(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script>", re.DOTALL | re.IGNORECASE)


def _split_html_to_apps_script(source_html: str, page_title: str) -> dict[str, str]:
    """Deterministically split a verified HTML file into standard GAS HtmlService files."""
    styles: list[str] = []
    inline_scripts: list[str] = []

    def _pull_style(m: re.Match) -> str:
        content = m.group(1).strip()
        if content:
            styles.append(content)
        return ""

    def _pull_script(m: re.Match) -> str:
        content = m.group(1).strip()
        # Keep tailwind.config inline script right next to Tailwind CDN in index.html
        if "tailwind.config" in content:
            return m.group(0)
        if content:
            inline_scripts.append(content)
        return ""

    index_html = _STYLE_BLOCK_RE.sub(_pull_style, source_html)
    index_html = _INLINE_SCRIPT_RE.sub(_pull_script, index_html)

    if "</head>" in index_html.lower():
        index_html = re.sub(r"</head>", "  <?!= include('styles'); ?>\n</head>", index_html, count=1, flags=re.IGNORECASE)
    else:
        index_html = "<?!= include('styles'); ?>\n" + index_html

    if "</body>" in index_html.lower():
        index_html = re.sub(r"</body>", "  <?!= include('scripts'); ?>\n</body>", index_html, count=1, flags=re.IGNORECASE)
    else:
        index_html = index_html + "\n<?!= include('scripts'); ?>"

    styles_html = "<style>\n" + ("\n\n".join(styles) if styles else "/* Custom styles */") + "\n</style>\n"

    gas_bridge = (
        "// Dual-mode Google Sheets data loader (uses google.script.run inside GAS, sample fallback locally)\n"
        "function loadFromGoogleSheets(filters, onData) {\n"
        "  if (typeof google !== 'undefined' && google.script && google.script.run) {\n"
        "    google.script.run\n"
        "      .withSuccessHandler(function(data) { if (typeof onData === 'function') onData(data); })\n"
        "      .withFailureHandler(function(err) { console.error('GAS load error:', err); })\n"
        "      .getDashboardData(filters || {});\n"
        "  }\n"
        "}\n"
    )
    scripts_body = "\n\n".join([gas_bridge, *inline_scripts])
    scripts_html = f"<script>\n{scripts_body}\n</script>\n"

    safe_title = page_title.replace("'", "\\'") or "Dashboard"
    code_gs = (
        f"function doGet() {{\n"
        f"  return HtmlService.createTemplateFromFile('index')\n"
        f"    .evaluate()\n"
        f"    .setTitle('{safe_title}')\n"
        f"    .addMetaTag('viewport', 'width=device-width, initial-scale=1')\n"
        f"    .setXFrameOptionsMode(HtmlService.XFrameOptionsMode.ALLOWALL);\n"
        f"}}\n\n"
        "function include(filename) {\n"
        "  return HtmlService.createHtmlOutputFromFile(filename).getContent();\n"
        "}\n\n"
        "/**\n"
        " * Adjust sheetName and column mapping below to connect your Google Sheet.\n"
        " */\n"
        "function getDashboardData(filters) {\n"
        "  var ss = SpreadsheetApp.getActiveSpreadsheet();\n"
        "  var sheet = ss ? ss.getSheets()[0] : null;\n"
        "  if (!sheet) return { headers: [], rows: [], filters: filters || {} };\n"
        "  var values = sheet.getDataRange().getValues();\n"
        "  var headers = values.length ? values[0] : [];\n"
        "  var rows = values.slice(1).map(function(r) {\n"
        "    var obj = {};\n"
        "    headers.forEach(function(h, idx) { obj[String(h)] = r[idx]; });\n"
        "    return obj;\n"
        "  });\n"
        "  return { headers: headers, rows: rows, filters: filters || {} };\n"
        "}\n"
    )

    return {
        "appsscript.json": _GAS_MANIFEST_JSON,
        "Code.gs": code_gs,
        "index.html": index_html,
        "styles.html": styles_html,
        "scripts.html": scripts_html,
        "README_GAS.md": _GAS_README,
    }


async def export_run_code(
    run_id: str,
    target: str,
    provider: ProviderConfig,
    store: RunStore,
    llm: LLMClient,
) -> dict:
    if target not in EXPORT_TARGETS:
        raise ValueError(f"Unsupported export target: {target!r}. Supported: {list(EXPORT_TARGETS)}")

    run = store.load_run(run_id)
    source_file = (run.polished.html_file if run.polished else None) or run.baseline.html_file
    if not source_file:
        raise ValueError("No HTML exists for this run yet. Click 'Revise Automatically with AI' first.")

    source_html = store.resolve_artifact(run_id, source_file).read_text(encoding="utf-8")
    meta = EXPORT_TARGETS[target]

    t0 = time.perf_counter()

    if target == "apps_script":
        page_title = run.blueprint.page_title if run.blueprint else "Dashboard"
        files = _split_html_to_apps_script(source_html, page_title)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for fname, content in files.items():
                zf.writestr(f"apps-script-dashboard/{fname}", content)
        store.save_bytes(run_id, meta["artifact"], buf.getvalue())

        return {
            "run_id": run_id,
            "target": target,
            "name": meta["name"],
            "filename": meta["filename"],
            "artifact": meta["artifact"],
            "source_html": source_file,
            "files": files,
            "download_url": f"/api/runs/{run_id}/artifacts/{meta['artifact']}",
            "provider": {"base_url": "local-deterministic", "model": "html-to-gas-splitter"},
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        }

    system_prompt = (
        "You are a Senior Next.js & TypeScript Frontend Engineer. Convert a verified standalone HTML + Tailwind CSS "
        "page into a clean, idiomatic Next.js App Router Client Component (`page.tsx`). Return ONLY valid TSX code."
    )
    user_prompt = (
        "Convert the following HTML page into a single Next.js App Router file (`app/page.tsx`):\n"
        "- Start with `\"use client\";` at line 1.\n"
        "- Use TypeScript with strict props/state types and `export default function DashboardPage()`.\n"
        "- Preserve ALL Tailwind classes, layout structure, visual styling, SVG icons, WCAG contrast, and ARIA labels.\n"
        "- Convert interactive toggles/menus (e.g., Tahun/Bulan, sidebar navigation) into React `useState`.\n"
        "- If Chart.js `<canvas>` charts exist, initialize and clean them up (`chart.destroy()`) inside `useEffect` "
        "using `import Chart from \"chart.js/auto\";` and `useRef<HTMLCanvasElement | null>(null)`.\n"
        "- Do NOT use `dangerouslySetInnerHTML` or external `<script>` tags.\n\n"
        f"Source HTML ({source_file}):\n{source_html}"
    )

    code = await llm.chat_code(provider=provider, system_prompt=system_prompt, user_prompt=user_prompt, temperature=0.15)
    store.save_text(run_id, meta["artifact"], code)

    return {
        "run_id": run_id,
        "target": target,
        "name": meta["name"],
        "filename": meta["filename"],
        "artifact": meta["artifact"],
        "source_html": source_file,
        "code": code,
        "provider": provider.to_summary().model_dump(),
        "latency_ms": int((time.perf_counter() - t0) * 1000),
    }
