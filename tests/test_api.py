import io
import json
from pathlib import Path
from fastapi.testclient import TestClient
from PIL import Image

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
                page_title="Demo",
                layout_type="grid",
                regions=[BlueprintRegion(id="main", role="card", position="center", label="Main")],
            )
        if schema.__name__ == "AppsScriptBundle":
            return schema(
                code_gs="function doGet() {}",
                index_html="<!DOCTYPE html><html><body>OK</body></html>",
                styles_html="<style></style>",
                scripts_html="<script></script>",
            )
        return schema(visual_score=18, visual_feedback="Aligned", recommendations=["Tighten padding"])

    async def chat_html(
        self,
        provider,
        system_prompt,
        user_prompt,
        images=None,
        temperature=0.3,
        allow_text_fallback=False,
    ):
        return (
            '<!DOCTYPE html><html><body style="background:#0F172A;color:#F8FAFC">'
            '<div data-blueprint-id="main">OK</div></body></html>',
            True,
        )

    async def chat_code(self, provider, system_prompt, user_prompt, temperature=0.2):
        return '"use client";\nexport default function Page() { return <div>OK</div>; }'


def test_api_upload_validation_run_flow_and_path_traversal(tmp_path: Path):
    client = TestClient(create_app(store=RunStore(tmp_path), llm=_StubLLM()))
    assert client.get("/").status_code == 200
    assert client.get("/api/health").status_code == 200

    bad = client.post("/api/runs/baseline", files={"image": ("note.txt", b"hello", "text/plain")})
    assert bad.status_code == 400
    too_big = client.post(
        "/api/runs/baseline",
        files={"image": ("big.png", b"0" * (10 * 1024 * 1024 + 1), "image/png")},
    )
    assert too_big.status_code == 413

    res = client.post(
        "/api/runs/baseline",
        files={"image": ("sketch.png", _png_bytes(), "image/png")},
        data={
            "notes": "Demo",
            "provider_config": json.dumps(
                {"base_url": "http://localhost:11434/v1", "model": "qwen3.5:9b", "api_key": "sk-hide"}
            ),
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert "sk-hide" not in json.dumps(body)
    run_id = body["run_id"]

    polished = client.post(
        f"/api/runs/{run_id}/polish",
        json={
            "refiner_provider_config": {
                "base_url": "https://api.example/v1",
                "model": "gemini",
                "api_key": "sk-ref",
            },
            "style_preset": "clean_saas",
            "extra_instructions": "",
        },
    )
    assert polished.status_code == 200 and polished.json()["polished"] is not None
    assert "sk-ref" not in json.dumps(polished.json())

    assert client.get(f"/api/runs/{run_id}").status_code == 200
    assert client.get(f"/api/runs/{run_id}/artifacts/baseline.html").status_code == 200
    assert client.get(f"/api/runs/{run_id}/artifacts/..%2F..%2F.env").status_code in (400, 404)


def test_api_audit_existing_html_endpoint(tmp_path: Path):
    client = TestClient(create_app(store=RunStore(tmp_path), llm=_StubLLM()))
    assert client.post("/api/runs/audit", json={"html": "   "}).status_code == 400

    res = client.post(
        "/api/runs/audit",
        json={
            "html": '<!DOCTYPE html><html><body style="background:#fff;color:#ccc"><p>Hi</p></body></html>',
            "notes": "Audit me",
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["mode"] == "audit"
    assert len(data["baseline"]["report"]["recommendations"]) > 0


def test_polish_only_uses_env_refiner_key_for_matching_refiner_base_url(tmp_path: Path, monkeypatch):
    seen_keys: list[tuple[str, str]] = []

    class _KeyCaptureLLM(_StubLLM):
        async def chat_html(self, provider, system_prompt, user_prompt, images=None, temperature=0.3, allow_text_fallback=False):
            seen_keys.append((provider.base_url, provider.api_key))
            return await super().chat_html(provider, system_prompt, user_prompt, images, temperature, allow_text_fallback)

    monkeypatch.setenv("REFINER_BASE_URL", "https://api.trusted/v1")
    monkeypatch.setenv("REFINER_API_KEY", "sk-env-secret")

    client = TestClient(create_app(store=RunStore(tmp_path), llm=_KeyCaptureLLM()))
    audit = client.post(
        "/api/runs/audit",
        json={"html": '<!DOCTYPE html><html><body style="background:#fff;color:#111"><p>Hi</p></body></html>'},
    )
    run_id = audit.json()["run_id"]

    # Blank key to local Ollama must NOT receive REFINER_API_KEY
    r1 = client.post(
        f"/api/runs/{run_id}/polish",
        json={"refiner_provider_config": {"base_url": "http://localhost:11434/v1", "model": "q", "api_key": ""}},
    )
    assert r1.status_code == 200
    assert seen_keys[-1] == ("http://localhost:11434/v1", "")

    # Blank key to matching REFINER_BASE_URL DOES receive REFINER_API_KEY
    r2 = client.post(
        f"/api/runs/{run_id}/polish",
        json={"refiner_provider_config": {"base_url": "https://api.trusted/v1/", "model": "m", "api_key": ""}},
    )
    assert r2.status_code == 200
    assert seen_keys[-1] == ("https://api.trusted/v1/", "sk-env-secret")


def test_studio_ui_desktop_preview_width_and_keyboard_a11y():
    html = Path("static/index.html").read_text(encoding="utf-8")
    js = Path("static/app.js").read_text(encoding="utf-8")
    assert '"1440px"' in js
    assert "focus-within:outline" in html
    assert 'data-view="preview" role="tab"' in html


def test_api_audit_image_endpoint_and_revise(tmp_path: Path):
    client = TestClient(create_app(store=RunStore(tmp_path), llm=_StubLLM()))
    bad = client.post("/api/runs/audit-image", files={"image": ("bad.txt", b"hi", "text/plain")})
    assert bad.status_code == 400

    res = client.post(
        "/api/runs/audit-image",
        files={"image": ("ui.png", _png_bytes(), "image/png")},
        data={"notes": "Check spacing"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["mode"] == "audit_image"
    assert body["baseline"]["html_file"] is None
    assert "Tighten padding" in body["baseline"]["report"]["recommendations"]

    rev = client.post(
        f"/api/runs/{body['run_id']}/polish",
        json={
            "refiner_provider_config": {"base_url": "https://api.example/v1", "model": "gemini", "api_key": "sk-s"},
            "style_preset": "clean_saas",
            "extra_instructions": "",
        },
    )
    assert rev.status_code == 200
    assert rev.json()["polished"]["html_file"] == "polished.html"
    assert "sk-s" not in json.dumps(rev.json())

    exp = client.post(
        f"/api/runs/{body['run_id']}/export",
        json={
            "target": "nextjs",
            "provider_config": {"base_url": "https://api.example/v1", "model": "gemini", "api_key": "sk-ex"},
        },
    )
    assert exp.status_code == 200
    assert exp.json()["filename"] == "page.tsx"
    assert '"use client"' in exp.json()["code"]
    assert "sk-ex" not in json.dumps(exp.json())

    bad_target = client.post(f"/api/runs/{body['run_id']}/export", json={"target": "unknown"})
    assert bad_target.status_code == 400

    gas = client.post(
        f"/api/runs/{body['run_id']}/export",
        json={
            "target": "apps_script",
            "provider_config": {"base_url": "https://api.example/v1", "model": "gemini", "api_key": "sk-gas2"},
        },
    )
    assert gas.status_code == 200
    gas_body = gas.json()
    assert gas_body["filename"] == "apps-script-dashboard.zip"
    assert "Code.gs" in gas_body["files"]
    assert "sk-gas2" not in json.dumps(gas_body)
    dl = client.get(gas_body["download_url"])
    assert dl.status_code == 200 and len(dl.content) > 100


def test_api_unhandled_exception_returns_json_detail_not_plain_text(tmp_path: Path):
    class _CrashLLM(_StubLLM):
        async def chat_json(self, *args, **kwargs):
            raise RuntimeError("unexpected boom")

    client = TestClient(create_app(store=RunStore(tmp_path), llm=_CrashLLM()), raise_server_exceptions=False)
    res = client.post(
        "/api/runs/audit",
        json={"html": "<!DOCTYPE html><html><body>Hi</body></html>"},
    )
    assert res.status_code == 500
    assert res.headers["content-type"].startswith("application/json")
    assert "unexpected boom" in res.json()["detail"]
