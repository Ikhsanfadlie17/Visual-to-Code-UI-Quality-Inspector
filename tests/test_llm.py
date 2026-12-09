import asyncio
import io
import httpx
import pytest
from openai import APIStatusError, BadRequestError
from PIL import Image
from pydantic import BaseModel

from app.llm import (
    LLMClient,
    LLMError,
    _is_ollama_url,
    extract_html_document,
    extract_json_text,
    resize_image_to_data_url,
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
    html = extract_html_document(
        "Here it is:\n```html\n<!DOCTYPE html><html><body>Hi</body></html>\n```"
    )
    assert html.startswith("<!DOCTYPE html>") and html.endswith("</html>")


def test_chat_json_repairs_once_on_invalid_json(monkeypatch):
    calls = []

    async def fake_raw(self, provider, messages, temperature):
        calls.append(messages)
        return "not json" if len(calls) == 1 else '{"title": "Fixed"}'

    monkeypatch.setattr(LLMClient, "_complete", fake_raw)
    res = asyncio.run(
        LLMClient().chat_json(
            ProviderConfig(base_url="http://localhost:11434/v1", model="q"),
            "sys",
            "usr",
            _Mini,
        )
    )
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
    html, used_vision = asyncio.run(
        LLMClient().chat_html(
            ProviderConfig(base_url="http://example.com/v1", model="coder"),
            "sys",
            "usr",
            images=["data:image/jpeg;base64,AAA"],
            allow_text_fallback=True,
        )
    )
    assert "Polished" in html and used_vision is False and len(calls) == 2


def test_chat_html_wraps_fallback_bad_request_as_llm_error(monkeypatch):
    async def always_400(self, provider, messages, temperature):
        req = httpx.Request("POST", "http://example.com/v1/chat/completions")
        resp = httpx.Response(400, request=req)
        raise BadRequestError("bad request", response=resp, body=None)

    monkeypatch.setattr(LLMClient, "_complete", always_400)
    with pytest.raises(LLMError) as exc_info:
        asyncio.run(
            LLMClient().chat_html(
                ProviderConfig(base_url="http://example.com/v1", model="coder"),
                "sys",
                "usr",
                images=["data:image/jpeg;base64,AAA"],
                allow_text_fallback=True,
            )
        )
    assert exc_info.value.status_code == 502


def test_ollama_url_detection_and_native_chat_payload(monkeypatch):
    assert _is_ollama_url("http://localhost:11434/v1") is True
    assert _is_ollama_url("http://127.0.0.1:11434/v1/") is True
    assert _is_ollama_url("https://openrouter.ai/api/v1") is False

    captured: list[tuple[str, dict]] = []

    class _FakeResp:
        status_code = 200
        def json(self):
            return {"message": {"content": "<!DOCTYPE html><html><body>Fast</body></html>"}}

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, url, json=None):
            captured.append((url, json))
            return _FakeResp()

    monkeypatch.setattr("app.llm.httpx.AsyncClient", _FakeAsyncClient)
    cfg = ProviderConfig(base_url="http://localhost:11434/v1", model="qwen3.5:9b", fast_mode=True, num_ctx=8192)
    html, used_vision = asyncio.run(
        LLMClient().chat_html(cfg, "sys", "usr", images=["data:image/jpeg;base64,QUJD"], allow_text_fallback=True)
    )
    assert "Fast" in html and used_vision is True
    url, payload = captured[0]
    assert url == "http://localhost:11434/api/chat"
    assert payload["think"] is False
    assert payload["options"]["num_ctx"] == 8192
    assert payload["options"]["num_predict"] == 4096
    assert payload["messages"][1]["images"] == ["QUJD"]


def test_extract_html_handles_truncated_fragment_and_leading_prose():
    truncated = "```html\n<!DOCTYPE html><html><body><main data-blueprint-id='a'>Cut off"
    fixed = extract_html_document(truncated)
    assert fixed.startswith("<!DOCTYPE html>") and fixed.endswith("</html>")
    assert "Cut off" in fixed

    frag = "Here is the code:\n```html\n<div data-blueprint-id='kpi'>Sales</div>\n```"
    wrapped = extract_html_document(frag)
    assert wrapped.startswith("<!DOCTYPE html>") and "data-blueprint-id='kpi'" in wrapped and wrapped.endswith("</html>")

    prose = "The <html> tag is below:\n<!DOCTYPE html><html><body><script>const x='</html>';</script><p>End</p></body></html>"
    extracted = extract_html_document(prose)
    assert extracted.startswith("<!DOCTYPE html>") and "<p>End</p>" in extracted and extracted.endswith("</html>")


def test_openai_complete_retries_transient_503_and_does_not_retry_401(monkeypatch):
    attempts = {"n": 0}

    class _FakeMsg:
        content = "<!DOCTYPE html><html><body>Recovered</body></html>"

    class _FakeChoice:
        message = _FakeMsg()

    class _FakeResp:
        choices = [_FakeChoice()]

    class _FakeCompletions:
        async def create(self, **kwargs):
            attempts["n"] += 1
            if attempts["n"] < 3:
                req = httpx.Request("POST", "https://api.example/v1/chat/completions")
                resp = httpx.Response(503, request=req)
                raise APIStatusError("overloaded", response=resp, body=None)
            return _FakeResp()

    class _FakeClient:
        def __init__(self, **kwargs):
            self.chat = type("C", (), {"completions": _FakeCompletions()})()
        async def close(self):
            pass

    monkeypatch.setattr("app.llm.AsyncOpenAI", _FakeClient)
    cfg = ProviderConfig(base_url="https://api.example/v1", model="gemini-4-hydrogen", api_key="k")
    html, _ = asyncio.run(LLMClient(retry_delays=(0.0, 0.0)).chat_html(cfg, "sys", "usr"))
    assert "Recovered" in html and attempts["n"] == 3

    auth_attempts = {"n": 0}

    class _AuthFailCompletions:
        async def create(self, **kwargs):
            auth_attempts["n"] += 1
            req = httpx.Request("POST", "https://api.example/v1/chat/completions")
            resp = httpx.Response(401, request=req)
            raise APIStatusError("unauthorized", response=resp, body=None)

    class _AuthFailClient:
        def __init__(self, **kwargs):
            self.chat = type("C", (), {"completions": _AuthFailCompletions()})()
        async def close(self):
            pass

    monkeypatch.setattr("app.llm.AsyncOpenAI", _AuthFailClient)
    with pytest.raises(LLMError) as exc_info:
        asyncio.run(LLMClient(retry_delays=(0.0, 0.0)).chat_html(cfg, "sys", "usr"))
    assert exc_info.value.status_code == 502 and auth_attempts["n"] == 1
