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
