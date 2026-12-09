import asyncio
from pathlib import Path

from app.inspector import compute_quality_score, compute_structural_drift, inspect_html
from app.llm import LLMClient
from app.schemas import Blueprint, BlueprintRegion, BoundingBox, ProviderConfig


def _bp() -> Blueprint:
    return Blueprint(
        page_title="Dash",
        layout_type="grid",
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


def test_quality_score_bounds_for_sketch_and_audit_modes():
    drift = compute_structural_drift(
        _bp(),
        {
            "header": BoundingBox(x=0, y=0, width=100, height=50),
            "kpi": BoundingBox(x=0, y=80, width=100, height=50),
        },
    )
    assert compute_quality_score(2, drift, [], False, False, 0, 0, 20, has_blueprint=True) == (
        100, 35, 25, 20, 20
    )
    assert compute_quality_score(0, drift, [], False, False, 0, 0, 30, has_blueprint=False) == (
        100, 0, 35, 35, 30
    )


def test_playwright_inspect_detects_overflow_contrast_and_missing_id(tmp_path: Path):
    bad_html = """<!DOCTYPE html><html><body style="background:#ffffff;margin:0">
      <header data-blueprint-id="header" style="color:#eeeeee;background:#ffffff;width:2000px">Low contrast</header>
      <button></button>
    </body></html>"""
    report = asyncio.run(
        inspect_html(
            html=bad_html,
            blueprint=_bp(),
            sketch_data_url=None,
            run_dir=tmp_path,
            prefix="baseline",
            judge_provider=ProviderConfig(base_url="http://localhost:11434/v1", model="q"),
            llm=LLMClient(),
            skip_vlm=True,
        )
    )
    assert report.desktop_overflow is True
    assert "kpi" in report.drift.missing_ids
    assert report.accessibility_score < 20
    assert len(report.recommendations) > 0
    assert (tmp_path / "baseline_desktop.png").exists()
    assert (tmp_path / "baseline_mobile.png").exists()


def test_playwright_audit_mode_without_blueprint_returns_recommendations(tmp_path: Path):
    html = """<!DOCTYPE html><html><body style="background:#0F172A;color:#F8FAFC;margin:0">
      <main style="padding:16px"><h1>Clean Dashboard</h1><button aria-label="Close">
        <svg width="16" height="16"></svg>
      </button></main>
    </body></html>"""
    report = asyncio.run(
        inspect_html(
            html=html,
            blueprint=None,
            sketch_data_url=None,
            run_dir=tmp_path,
            prefix="audit",
            judge_provider=ProviderConfig(base_url="http://localhost:11434/v1", model="q"),
            llm=LLMClient(),
            skip_vlm=True,
        )
    )
    assert report.structure_score == 0
    assert report.desktop_overflow is False
    assert report.mobile_overflow is False
    assert report.accessibility_score == 35
    assert report.layout_score == 35


def test_playwright_inspect_works_under_selector_event_loop(tmp_path: Path):
    html = '<!DOCTYPE html><html><body style="background:#0F172A;color:#F8FAFC"><p>Hello</p></body></html>'
    loop = asyncio.SelectorEventLoop()
    try:
        report = loop.run_until_complete(
            inspect_html(
                html=html,
                blueprint=None,
                sketch_data_url=None,
                run_dir=tmp_path,
                prefix="sel",
                judge_provider=ProviderConfig(base_url="http://localhost:11434/v1", model="q"),
                llm=LLMClient(),
                skip_vlm=True,
            )
        )
    finally:
        loop.close()
    assert report.total_score == 100
    assert (tmp_path / "sel_desktop.png").exists()
