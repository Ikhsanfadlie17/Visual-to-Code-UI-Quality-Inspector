import asyncio
import io
import httpx
import pytest
from openai import BadRequestError
from PIL import Image
from pydantic import BaseModel

from app.llm import (
    LLMClient,
    LLMError,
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
