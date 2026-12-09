import asyncio
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from app.llm import LLMClient, _is_ollama_url, resize_image_to_data_url
from app.schemas import (
    Blueprint,
    BoundingBox,
    DriftReport,
    InspectionIssue,
    InspectionReport,
    ProviderConfig,
    VisualEval,
)

_DOM_AUDIT_JS = """() => {
  const parseRgba = (str) => {
    const m = str && str.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/);
    if (!m) return null;
    return [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])];
  };
  const blend = (fg, bg) => {
    const a = fg[3];
    return [
      fg[0] * a + bg[0] * (1 - a),
      fg[1] * a + bg[1] * (1 - a),
      fg[2] * a + bg[2] * (1 - a),
      1,
    ];
  };
  const effectiveBg = (el) => {
    const layers = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const c = parseRgba(getComputedStyle(cur).backgroundColor);
      if (c && c[3] > 0) layers.push(c);
      cur = cur.parentElement;
    }
    let acc = [255, 255, 255, 1];
    for (let i = layers.length - 1; i >= 0; i--) acc = blend(layers[i], acc);
    return acc;
  };
  const lum = ([r, g, b]) => {
    const ch = [r, g, b].map((v) => {
      const s = v / 255;
      return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
  };
  const ratio = (c1, c2) => {
    const l1 = lum(c1), l2 = lum(c2);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };

  const overflow = document.documentElement.scrollWidth > window.innerWidth + 1;
  const boxes = {};
  document.querySelectorAll('[data-blueprint-id]').forEach((el) => {
    const id = el.getAttribute('data-blueprint-id');
    const r = el.getBoundingClientRect();
    if (id) boxes[id] = { x: r.x, y: r.y, width: r.width, height: r.height };
  });

  const contrastIssues = [];
  const candidates = document.querySelectorAll('h1,h2,h3,h4,h5,h6,p,span,a,button,label,th,td,li,header,footer,div');
  for (const el of candidates) {
    if (contrastIssues.length >= 12) break;
    const directText = Array.from(el.childNodes)
      .filter((n) => n.nodeType === 3)
      .map((n) => n.textContent.trim())
      .join(' ')
      .trim();
    if (!directText) continue;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) continue;
    const fg = parseRgba(cs.color);
    if (!fg) continue;
    const bg = effectiveBg(el);
    const cr = ratio(fg, bg);
    const fs = parseFloat(cs.fontSize) || 16;
    const fw = parseInt(cs.fontWeight, 10) || 400;
    const isLarge = fs >= 24 || (fs >= 18.66 && fw >= 700);
    const minReq = isLarge ? 3.0 : 4.5;
    if (cr < minReq) {
      contrastIssues.push(`"${directText.slice(0, 32)}" contrast ${cr.toFixed(2)}:1 (needs >= ${minReq}:1)`);
    }
  }

  const a11yIssues = [];
  document.querySelectorAll('img').forEach((img) => {
    if (!img.hasAttribute('alt') || !img.getAttribute('alt').trim()) {
      a11yIssues.push('Image missing descriptive alt attribute');
    }
  });
  document.querySelectorAll('button').forEach((btn) => {
    const name = (btn.innerText || '').trim()
      || (btn.textContent || '').trim()
      || (btn.getAttribute('aria-label') || '').trim()
      || (btn.getAttribute('title') || '').trim();
    if (!name) a11yIssues.push('Button missing accessible text or aria-label');
  });
  document.querySelectorAll('input,select,textarea').forEach((inp) => {
    if ((inp.getAttribute('type') || '').toLowerCase() === 'hidden') return;
    const id = inp.getAttribute('id');
    const hasLabel = (id && document.querySelector(`label[for="${CSS.escape(id)}"]`))
      || inp.closest('label')
      || inp.getAttribute('aria-label')
      || inp.getAttribute('aria-labelledby');
    if (!hasLabel) a11yIssues.push(`Form control <${inp.tagName.toLowerCase()}> missing visible label or aria-label`);
  });

  return {
    overflow,
    boxes,
    contrastIssues: contrastIssues.slice(0, 10),
    a11yIssues: a11yIssues.slice(0, 10),
  };
}"""


def compute_structural_drift(
    blueprint: Blueprint | None,
    actual_boxes: dict[str, BoundingBox],
    baseline_boxes: dict[str, BoundingBox] | None = None,
) -> DriftReport:
    if blueprint is None:
        return DriftReport()
    expected_ids = [r.id for r in blueprint.regions]
    expected_set = set(expected_ids)
    actual_set = set(actual_boxes.keys())
    missing_ids = [rid for rid in expected_ids if rid not in actual_set]
    extra_ids = sorted(actual_set - expected_set)

    order_inversions: list[str] = []
    if baseline_boxes:
        common = [rid for rid in expected_ids if rid in baseline_boxes and rid in actual_boxes]
        for i in range(len(common)):
            for j in range(i + 1, len(common)):
                a, b = common[i], common[j]
                ba, bb = baseline_boxes[a], baseline_boxes[b]
                aa, ab = actual_boxes[a], actual_boxes[b]
                if abs(ba.y - bb.y) >= 40 and (ba.y < bb.y) != (aa.y < ab.y):
                    order_inversions.append(f"Vertical order flipped between '{a}' and '{b}'")
                elif abs(ba.x - bb.x) >= 80 and abs(ba.y - bb.y) < 40 and (ba.x < bb.x) != (aa.x < ab.x):
                    order_inversions.append(f"Horizontal order flipped between '{a}' and '{b}'")

    return DriftReport(
        missing_ids=missing_ids,
        extra_ids=extra_ids,
        order_inversions=order_inversions,
        has_drift=bool(missing_ids or extra_ids or order_inversions),
    )


def compute_quality_score(
    blueprint_count: int,
    drift: DriftReport,
    console_errors: list[str],
    desktop_overflow: bool,
    mobile_overflow: bool,
    contrast_failures: int,
    a11y_failures: int,
    visual_raw_score: int,
    has_blueprint: bool = True,
) -> tuple[int, int, int, int, int]:
    if has_blueprint:
        if blueprint_count > 0:
            coverage = max(0, blueprint_count - len(drift.missing_ids)) / blueprint_count
            structure = int(round(35 * coverage))
        else:
            structure = 35
        structure = max(0, structure - 4 * len(drift.extra_ids) - 5 * len(drift.order_inversions))
        layout = max(
            0,
            25 - (8 if desktop_overflow else 0) - (7 if mobile_overflow else 0) - 5 * len(console_errors),
        )
        accessibility = max(0, 20 - 4 * contrast_failures - 3 * a11y_failures)
        visual = max(0, min(20, int(visual_raw_score)))
    else:
        structure = 0
        layout = max(
            0,
            35 - (12 if desktop_overflow else 0) - (10 if mobile_overflow else 0) - 7 * len(console_errors),
        )
        accessibility = max(0, 35 - 6 * contrast_failures - 4 * a11y_failures)
        visual = max(0, min(30, int(visual_raw_score)))

    total = max(0, min(100, structure + layout + accessibility + visual))
    return total, structure, layout, accessibility, visual


async def _evaluate_visual_alignment(
    sketch_data_url: str | None,
    desktop_png_bytes: bytes,
    blueprint: Blueprint | None,
    judge_provider: ProviderConfig,
    llm: LLMClient,
    notes: str = "",
) -> VisualEval:
    max_side = 896 if _is_ollama_url(judge_provider.base_url) else 1280
    desktop_url = resize_image_to_data_url(desktop_png_bytes, max_side=max_side)
    if blueprint is not None and sketch_data_url:
        system = (
            "You are a strict UI Quality Inspector judging visual alignment between a hand-drawn paper sketch "
            "and a rendered web UI screenshot. Return JSON only."
        )
        user = (
            "Compare Image 1 (hand-drawn sketch) with Image 2 (rendered desktop UI).\n"
            f"Expected regions: {[f'{r.id} ({r.role}: {r.label})' for r in blueprint.regions]}.\n"
            "Score `visual_score` from 0 to 20 (20 = faithful layout + clean readable UI). "
            "Provide concise `visual_feedback` and 2-5 concrete `recommendations` for visual/UX improvement "
            "that preserve the sketch layout."
        )
        images = [sketch_data_url, desktop_url]
    else:
        system = (
            "You are a senior UI/UX Quality Inspector auditing a rendered web interface screenshot "
            "for visual hierarchy, spacing, readability, contrast, and polish. Return JSON only."
        )
        focus_line = f"User audit focus: {notes}\n" if notes else ""
        user = (
            f"Audit the UI screenshot.\n{focus_line}"
            "Score `visual_score` from 0 to 30 (30 = production-ready hierarchy, spacing, contrast, polish). "
            "Provide concise `visual_feedback` and 3-6 specific, actionable `recommendations` to improve the UI."
        )
        images = [desktop_url]

    return await llm.chat_json(
        provider=judge_provider,
        system_prompt=system,
        user_prompt=user,
        schema=VisualEval,
        images=images,
        temperature=0.1,
    )


async def inspect_screenshot(
    image_bytes: bytes,
    notes: str,
    screenshot_filename: str,
    judge_provider: ProviderConfig,
    llm: LLMClient,
) -> InspectionReport:
    ve = await _evaluate_visual_alignment(
        sketch_data_url=None,
        desktop_png_bytes=image_bytes,
        blueprint=None,
        judge_provider=judge_provider,
        llm=llm,
        notes=notes,
    )
    v_score = max(0, min(30, int(ve.visual_score)))
    total = max(0, min(100, int(round(v_score / 30 * 100))))
    return InspectionReport(
        total_score=total,
        structure_score=0,
        layout_score=0,
        accessibility_score=0,
        visual_score=v_score,
        desktop_screenshot=screenshot_filename,
        mobile_screenshot=None,
        visual_feedback=ve.visual_feedback,
        recommendations=ve.recommendations[:12],
        issues=[
            InspectionIssue(
                category="info",
                severity="low",
                message="Screenshot-only audit: deterministic DOM, WCAG contrast, and mobile 375px checks run after AI Revision generates HTML.",
            )
        ],
    )


def _run_playwright_audit_sync(html: str, desktop_path: Path, mobile_path: Path) -> tuple[dict, dict, list[str], list[str]]:
    """Run Playwright in a worker thread so Windows SelectorEventLoop (uvicorn --reload) never raises NotImplementedError."""
    console_errors: list[str] = []
    network_warnings: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            desktop_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = desktop_ctx.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: console_errors.append(str(err)))
            page.on("requestfailed", lambda req: network_warnings.append(f"Request failed: {req.url}"))
            try:
                page.set_content(html, wait_until="load", timeout=15000)
            except PlaywrightTimeoutError:
                network_warnings.append("Timed out waiting for external CDN assets during desktop render")
            page.wait_for_timeout(300)
            desktop_audit = page.evaluate(_DOM_AUDIT_JS)
            page.screenshot(path=str(desktop_path), full_page=True)
            desktop_ctx.close()

            mobile_ctx = browser.new_context(viewport={"width": 375, "height": 812})
            mpage = mobile_ctx.new_page()
            try:
                mpage.set_content(html, wait_until="load", timeout=15000)
            except PlaywrightTimeoutError:
                network_warnings.append("Timed out waiting for external CDN assets during mobile render")
            mpage.wait_for_timeout(200)
            mobile_audit = mpage.evaluate(_DOM_AUDIT_JS)
            mpage.screenshot(path=str(mobile_path), full_page=True)
            mobile_ctx.close()
        finally:
            browser.close()

    return desktop_audit, mobile_audit, console_errors, network_warnings


async def inspect_html(
    html: str,
    blueprint: Blueprint | None,
    sketch_data_url: str | None,
    run_dir: Path,
    prefix: str,
    judge_provider: ProviderConfig,
    llm: LLMClient,
    baseline_boxes: dict[str, BoundingBox] | None = None,
    skip_vlm: bool = False,
) -> InspectionReport:
    desktop_name = f"{prefix}_desktop.png"
    mobile_name = f"{prefix}_mobile.png"
    desktop_path = run_dir / desktop_name
    mobile_path = run_dir / mobile_name

    desktop_audit, mobile_audit, console_errors, network_warnings = await asyncio.to_thread(
        _run_playwright_audit_sync, html, desktop_path, mobile_path
    )

    boxes = {k: BoundingBox(**v) for k, v in desktop_audit["boxes"].items()}
    drift = compute_structural_drift(blueprint, boxes, baseline_boxes=baseline_boxes)

    issues: list[InspectionIssue] = []
    recs: list[str] = []
    for mid in drift.missing_ids:
        issues.append(InspectionIssue(category="structure", severity="high", message=f"Missing blueprint region '{mid}'"))
        recs.append(f"Restore missing region with data-blueprint-id=\"{mid}\"")
    for eid in drift.extra_ids:
        issues.append(InspectionIssue(category="structure", severity="medium", message=f"Unexpected extra region '{eid}'"))
        recs.append(f"Remove unrequested data-blueprint-id=\"{eid}\" or merge into an existing Blueprint region")
    for inv in drift.order_inversions:
        issues.append(InspectionIssue(category="structure", severity="high", message=inv))
        recs.append(f"Fix layout order: {inv}")

    desktop_overflow = bool(desktop_audit["overflow"])
    mobile_overflow = bool(mobile_audit["overflow"])
    if desktop_overflow:
        issues.append(InspectionIssue(category="layout", severity="high", message="Horizontal overflow detected at 1440px desktop viewport"))
        recs.append("Eliminate desktop horizontal overflow (use max-w-full / responsive grid containers)")
    if mobile_overflow:
        issues.append(InspectionIssue(category="layout", severity="high", message="Horizontal overflow detected at 375px mobile viewport"))
        recs.append("Make layout responsive at 375px mobile (stack columns, wrap tables in overflow-x-auto)")
    for err in console_errors[:5]:
        issues.append(InspectionIssue(category="runtime", severity="high", message=f"Console error: {err}"))
        recs.append(f"Fix JavaScript runtime error: {err[:100]}")

    contrast_issues: list[str] = desktop_audit["contrastIssues"]
    a11y_issues: list[str] = desktop_audit["a11yIssues"]
    for ci in contrast_issues:
        issues.append(InspectionIssue(category="accessibility", severity="medium", message=ci))
    if contrast_issues:
        recs.append(f"Improve WCAG AA text contrast on {len(contrast_issues)} low-contrast element(s) to >= 4.5:1")
    for ai in a11y_issues:
        issues.append(InspectionIssue(category="accessibility", severity="medium", message=ai))
    if a11y_issues:
        recs.append("Add missing alt text, button labels, or form input labels for keyboard/screen-reader accessibility")

    has_bp = blueprint is not None
    if skip_vlm:
        visual_raw = 20 if has_bp else 30
        visual_feedback = "VLM visual evaluation skipped."
    else:
        ve = await _evaluate_visual_alignment(
            sketch_data_url=sketch_data_url,
            desktop_png_bytes=desktop_path.read_bytes(),
            blueprint=blueprint,
            judge_provider=judge_provider,
            llm=llm,
        )
        visual_raw = ve.visual_score
        visual_feedback = ve.visual_feedback
        for r in ve.recommendations:
            if r and r not in recs:
                recs.append(r)

    total, s_score, l_score, a_score, v_score = compute_quality_score(
        blueprint_count=len(blueprint.regions) if blueprint else 0,
        drift=drift,
        console_errors=console_errors,
        desktop_overflow=desktop_overflow,
        mobile_overflow=mobile_overflow,
        contrast_failures=len(contrast_issues),
        a11y_failures=len(a11y_issues),
        visual_raw_score=visual_raw,
        has_blueprint=has_bp,
    )

    return InspectionReport(
        total_score=total,
        structure_score=s_score,
        layout_score=l_score,
        accessibility_score=a_score,
        visual_score=v_score,
        desktop_screenshot=desktop_name,
        mobile_screenshot=mobile_name,
        console_errors=console_errors[:10],
        network_warnings=network_warnings[:10],
        desktop_overflow=desktop_overflow,
        mobile_overflow=mobile_overflow,
        blueprint_boxes=boxes,
        drift=drift,
        visual_feedback=visual_feedback,
        recommendations=recs[:12],
        issues=issues,
    )
