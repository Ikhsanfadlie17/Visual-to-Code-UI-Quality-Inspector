from pathlib import Path
import pytest

from app.schemas import (
    Blueprint,
    BlueprintRegion,
    DriftReport,
    InspectionReport,
    ProviderConfig,
    ProviderSummary,
    RunResult,
    StageOutput,
)
from app.storage import RunStore


def _sample_run(run_id: str, mode: str = "sketch") -> RunResult:
    report = InspectionReport(
        total_score=85,
        structure_score=35 if mode == "sketch" else 0,
        layout_score=25,
        accessibility_score=15,
        visual_score=10,
        desktop_screenshot="baseline_desktop.png",
        mobile_screenshot="baseline_mobile.png",
        console_errors=[],
        network_warnings=[],
        desktop_overflow=False,
        mobile_overflow=False,
        blueprint_boxes={},
        drift=DriftReport(missing_ids=[], extra_ids=[], order_inversions=[], has_drift=False),
        visual_feedback="Good match",
        recommendations=["Increase muted label contrast"],
        issues=[],
    )
    return RunResult(
        run_id=run_id,
        mode=mode,
        created_at="2026-12-09T11:00:00Z",
        notes="Sales",
        sketch_file="sketch.jpg" if mode == "sketch" else None,
        blueprint=(
            Blueprint(
                page_title="Sales",
                layout_type="sidebar-dashboard",
                regions=[BlueprintRegion(id="kpi-1", role="kpi_row", position="top", label="KPI")],
            )
            if mode == "sketch"
            else None
        ),
        baseline=StageOutput(
            html_file="baseline.html",
            provider=ProviderSummary(base_url="http://localhost:11434/v1", model="qwen3.5:9b"),
            latency_ms=1200,
            report=report,
        ),
    )


def test_provider_summary_never_exposes_api_key():
    cfg = ProviderConfig(base_url="https://api.example.com/v1", model="m", api_key="sk-secret-123")
    summary = cfg.to_summary()
    assert "sk-secret-123" not in summary.model_dump_json()


def test_run_store_roundtrip_both_modes_and_path_traversal_rejected(tmp_path: Path):
    store = RunStore(tmp_path)
    run_id, _ = store.create_run_dir()
    store.save_text(run_id, "baseline.html", "<html></html>")
    store.save_run(_sample_run(run_id, mode="sketch"))
    loaded = store.load_run(run_id)
    assert loaded.run_id == run_id
    assert loaded.mode == "sketch"
    assert store.resolve_artifact(run_id, "baseline.html").exists()

    audit_id, _ = store.create_run_dir()
    store.save_run(_sample_run(audit_id, mode="audit"))
    audit_loaded = store.load_run(audit_id)
    assert audit_loaded.mode == "audit"
    assert audit_loaded.blueprint is None
    assert audit_loaded.baseline.report.recommendations == ["Increase muted label contrast"]

    for bad in ("../secret.txt", "..\\secret.txt", "/etc/passwd", "sub/file.html", ".."):
        with pytest.raises(ValueError):
            store.resolve_artifact(run_id, bad)
