import asyncio
import io
import zipfile
from pathlib import Path
from PIL import Image

from app.pipeline import (
    EXPORT_TARGETS,
    STYLE_PRESETS,
    export_run_code,
    run_audit_image_pipeline,
    run_audit_pipeline,
    run_baseline_pipeline,
    run_polish_pipeline,
)
from app.schemas import Blueprint, BlueprintRegion, ProviderConfig
from app.storage import RunStore


def _sketch_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (245, 245, 245)).save(buf, format="PNG")
    return buf.getvalue()


class _FakeLLM:
    def __init__(self):
        self.polish_inputs: list[str] = []
        self.judge_models: list[str] = []

    async def chat_json(self, provider, system_prompt, user_prompt, schema, images=None, temperature=0.2):
        if schema is Blueprint:
            return Blueprint(
                page_title="Sales Dashboard",
                layout_type="sidebar-dashboard",
                regions=[BlueprintRegion(id="kpi-row", role="kpi_row", position="top", label="KPI")],
            )
        self.judge_models.append(provider.model)
        return schema(
            visual_score=16,
            visual_feedback="Matches sketch well",
            recommendations=["Increase card spacing"],
        )

    async def chat_html(
        self,
        provider,
        system_prompt,
        user_prompt,
        images=None,
        temperature=0.3,
        allow_text_fallback=False,
    ):
        if allow_text_fallback:
            self.polish_inputs.append(user_prompt)
            return (
                '<!DOCTYPE html><html><body style="background:#0F172A;color:#F8FAFC">'
                '<section data-blueprint-id="kpi-row">Polished</section></body></html>',
                False,
            )
        return (
            '<!DOCTYPE html><html><body style="background:#ffffff;color:#111111">'
            '<section data-blueprint-id="kpi-row">Baseline</section></body></html>',
            True,
        )


def test_baseline_and_polish_always_refine_from_baseline_with_fixed_judge(tmp_path: Path):
    store = RunStore(tmp_path)
    llm = _FakeLLM()
    base_cfg = ProviderConfig(base_url="http://localhost:11434/v1", model="qwen3.5:9b")
    ref_cfg = ProviderConfig(base_url="https://api.other/v1", model="gemini-pro", api_key="sk-test")

    run = asyncio.run(run_baseline_pipeline(_sketch_bytes(), "Sales", base_cfg, store, llm))
    assert run.mode == "sketch"
    assert run.baseline.report.drift.has_drift is False
    assert (tmp_path / run.run_id / "baseline.html").exists()

    run2 = asyncio.run(run_polish_pipeline(run.run_id, ref_cfg, base_cfg, "clean_saas", "", store, llm))
    run3 = asyncio.run(run_polish_pipeline(run.run_id, ref_cfg, base_cfg, "executive_slate", "", store, llm))
    assert run2.polished is not None and run3.polished is not None
    assert all("Baseline" in p and "Polished" not in p for p in llm.polish_inputs)
    assert llm.judge_models == ["qwen3.5:9b", "qwen3.5:9b", "qwen3.5:9b"]
    assert "sk-test" not in (tmp_path / run.run_id / "run.json").read_text(encoding="utf-8")
    assert set(STYLE_PRESETS) >= {"clean_saas", "executive_slate", "minimal_editorial"}


def test_audit_existing_html_and_revise_pipeline(tmp_path: Path):
    store = RunStore(tmp_path)
    llm = _FakeLLM()
    base_cfg = ProviderConfig(base_url="http://localhost:11434/v1", model="qwen3.5:9b")
    ref_cfg = ProviderConfig(base_url="https://api.other/v1", model="coder-32b", api_key="sk-ref2")
    existing = '<!DOCTYPE html><html><body style="background:#fff;color:#ddd"><h1>Old UI</h1></body></html>'

    audited = asyncio.run(run_audit_pipeline(existing, "Make readable", base_cfg, store, llm))
    assert audited.mode == "audit"
    assert audited.blueprint is None
    assert len(audited.baseline.report.recommendations) > 0

    revised = asyncio.run(run_polish_pipeline(audited.run_id, ref_cfg, base_cfg, "clean_saas", "Keep H1", store, llm))
    assert revised.polished is not None
    assert revised.polished.used_vision is False
    assert "Old UI" in llm.polish_inputs[-1]
    assert "sk-ref2" not in (tmp_path / audited.run_id / "run.json").read_text(encoding="utf-8")


def test_audit_image_and_revise_from_screenshot_pipeline(tmp_path: Path):
    store = RunStore(tmp_path)
    llm = _FakeLLM()
    base_cfg = ProviderConfig(base_url="http://localhost:11434/v1", model="qwen3.5:9b")
    ref_cfg = ProviderConfig(base_url="https://api.other/v1", model="gemini-vision", api_key="sk-img")

    audited = asyncio.run(run_audit_image_pipeline(_sketch_bytes(), "Improve hierarchy", base_cfg, store, llm))
    assert audited.mode == "audit_image"
    assert audited.sketch_file == "ui_screenshot.jpg"
    assert audited.baseline.html_file is None
    assert audited.baseline.report.mobile_screenshot is None
    assert audited.baseline.report.total_score == int(round(16 / 30 * 100))
    assert "Increase card spacing" in audited.baseline.report.recommendations

    revised = asyncio.run(run_polish_pipeline(audited.run_id, ref_cfg, base_cfg, "executive_slate", "Keep KPIs", store, llm))
    assert revised.polished is not None
    assert revised.polished.html_file == "polished.html"
    assert (tmp_path / audited.run_id / "polished.html").exists()
    assert revised.polished.report.mobile_screenshot == "polished_mobile.png"
    assert "sk-img" not in (tmp_path / audited.run_id / "run.json").read_text(encoding="utf-8")


def test_export_run_to_nextjs_uses_polished_when_present(tmp_path: Path):
    store = RunStore(tmp_path)

    class _ExportLLM(_FakeLLM):
        def __init__(self):
            super().__init__()
            self.export_prompts: list[str] = []

        async def chat_code(self, provider, system_prompt, user_prompt, temperature=0.2):
            self.export_prompts.append(user_prompt)
            return '"use client";\nexport default function Page() { return <main>Polished</main>; }'

    llm = _ExportLLM()
    base_cfg = ProviderConfig(base_url="http://localhost:11434/v1", model="qwen3.5:9b")
    ref_cfg = ProviderConfig(base_url="https://api.other/v1", model="gemini-2.5-flash", api_key="sk-exp")

    run = asyncio.run(run_baseline_pipeline(_sketch_bytes(), "Sales", base_cfg, store, llm))
    asyncio.run(run_polish_pipeline(run.run_id, ref_cfg, base_cfg, "clean_saas", "", store, llm))
    exported = asyncio.run(export_run_code(run.run_id, "nextjs", ref_cfg, store, llm))

    assert "nextjs" in EXPORT_TARGETS
    assert exported["filename"] == "page.tsx"
    assert '"use client"' in exported["code"]
    assert "Polished" in llm.export_prompts[-1]
    assert (tmp_path / run.run_id / "export_nextjs.tsx").exists()
    assert "sk-exp" not in str(exported)


def test_export_run_to_apps_script_creates_structured_zip_bundle(tmp_path: Path):
    store = RunStore(tmp_path)
    llm = _FakeLLM()
    base_cfg = ProviderConfig(base_url="http://localhost:11434/v1", model="qwen3.5:9b")
    ref_cfg = ProviderConfig(base_url="https://api.other/v1", model="gemini-2.5-flash", api_key="sk-gas")

    run = asyncio.run(run_baseline_pipeline(_sketch_bytes(), "Sales", base_cfg, store, llm))
    # Inject a style and inline script into baseline.html to verify deterministic splitting
    store.save_text(
        run.run_id,
        "baseline.html",
        '<!DOCTYPE html><html><head><style>.kpi{color:#0F172A}</style><script src="https://cdn.tailwindcss.com"></script></head>'
        '<body><div data-blueprint-id="kpi-row" class="kpi">Sales</div><script>const x = 1;</script></body></html>',
    )
    exported = asyncio.run(export_run_code(run.run_id, "apps_script", ref_cfg, store, llm))

    assert "apps_script" in EXPORT_TARGETS
    assert exported["filename"] == "apps-script-dashboard.zip"
    assert set(exported["files"]) >= {"appsscript.json", "Code.gs", "index.html", "styles.html", "scripts.html", "README_GAS.md"}
    assert ".kpi{color:#0F172A}" in exported["files"]["styles.html"]
    assert "const x = 1;" in exported["files"]["scripts.html"]
    assert "google.script.run" in exported["files"]["scripts.html"]
    assert "<?!= include('styles'); ?>" in exported["files"]["index.html"]
    assert "<?!= include('scripts'); ?>" in exported["files"]["index.html"]
    assert "https://cdn.tailwindcss.com" in exported["files"]["index.html"]
    assert "function doGet(" in exported["files"]["Code.gs"]
    assert "function getDashboardData(" in exported["files"]["Code.gs"]
    assert "sk-gas" not in str(exported)

    zip_path = tmp_path / run.run_id / "apps-script-dashboard.zip"
    assert zip_path.exists()
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert "apps-script-dashboard/Code.gs" in names
        assert "apps-script-dashboard/index.html" in names
        assert "apps-script-dashboard/appsscript.json" in names
        assert "apps-script-dashboard/styles.html" in names
        assert "apps-script-dashboard/scripts.html" in names
