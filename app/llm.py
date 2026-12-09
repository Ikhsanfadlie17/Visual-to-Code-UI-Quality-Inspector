import asyncio
import base64
import io
import json
import re
from typing import TypeVar
from urllib.parse import urlparse

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI, BadRequestError
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ValidationError

from app.schemas import ProviderConfig

T = TypeVar("T", bound=BaseModel)

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_FENCE_BLOCK_RE = re.compile(r"```(?:html)?\s*(.*?)(?:```|$)", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:[a-zA-Z0-9_-]+)?\s*\n(.*?)(?:\n```|$)", re.DOTALL)
_DOCTYPE_FULL_RE = re.compile(r"<!DOCTYPE\s+html.*</html>", re.DOTALL | re.IGNORECASE)
_HTML_FULL_RE = re.compile(r"<html\b.*</html>", re.DOTALL | re.IGNORECASE)
_DOCTYPE_START_RE = re.compile(r"<!DOCTYPE\s+html", re.IGNORECASE)
_HTML_START_RE = re.compile(r"<html\b", re.IGNORECASE)
_FRAGMENT_START_RE = re.compile(r"<(?:body|main|div|section|header|nav|article|table)\b", re.IGNORECASE)


class LLMError(RuntimeError):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def resize_image_to_data_url(image_bytes: bytes, max_side: int = 1280) -> str:
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode != "RGB":
                img = img.convert("RGB")
            w, h = img.size
            longest = max(w, h)
            if longest > max_side:
                scale = max_side / longest
                img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=88)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError(f"Invalid image file: {exc}") from exc
    encoded = base64.b64encode(out.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def extract_json_text(raw: str) -> str:
    cleaned = _THINK_RE.sub("", raw or "").strip()
    m = _FENCED_JSON_RE.search(cleaned)
    if m:
        return m.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        return cleaned[start : end + 1].strip()
    raise ValueError("No JSON object found in model output")


def _close_truncated_html(doc: str) -> str:
    low = doc.lower()
    if low.count("<script") > low.count("</script>"):
        doc += "\n</script>"
    if "</body>" not in low:
        doc += "\n</body>"
    if "</html>" not in low:
        doc += "\n</html>"
    if not doc.lstrip().lower().startswith("<!doctype"):
        doc = "<!DOCTYPE html>\n" + doc
    return doc.strip()


def extract_html_document(raw: str) -> str:
    cleaned = _THINK_RE.sub("", raw or "").strip()
    candidate = cleaned
    fence = _FENCE_BLOCK_RE.search(cleaned)
    if fence and ("<" in fence.group(1)):
        candidate = fence.group(1).strip()

    for pattern in (_DOCTYPE_FULL_RE, _HTML_FULL_RE):
        m = pattern.search(candidate)
        if m:
            doc = m.group(0).strip()
            return doc if doc.lower().startswith("<!doctype") else f"<!DOCTYPE html>\n{doc}"

    # Recover truncated HTML that started normally but hit max output tokens before </html>
    for start_re in (_DOCTYPE_START_RE, _HTML_START_RE):
        m = start_re.search(candidate)
        if m:
            return _close_truncated_html(candidate[m.start() :].strip())

    # Recover HTML fragments emitted without <html> shell
    frag = _FRAGMENT_START_RE.search(candidate)
    if frag:
        body = candidate[frag.start() :].strip()
        if body.lower().startswith("<body"):
            return _close_truncated_html(
                '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8" />'
                '<meta name="viewport" content="width=device-width, initial-scale=1.0" />'
                '<script src="https://cdn.tailwindcss.com"></script></head>\n' + body
            )
        return (
            '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8" />'
            '<meta name="viewport" content="width=device-width, initial-scale=1.0" />'
            '<script src="https://cdn.tailwindcss.com"></script></head>'
            f'<body>\n{body}\n</body></html>'
        )

    preview = cleaned[:160].replace("\n", " ")
    raise ValueError(f"No HTML document found in model output (preview: {preview!r})")


def extract_code_block(raw: str) -> str:
    cleaned = _THINK_RE.sub("", raw or "").strip()
    m = _CODE_FENCE_RE.search(cleaned)
    code = m.group(1).strip() if m else cleaned
    if not code:
        raise ValueError("Model returned empty code output")
    return code


def _build_messages(system_prompt: str, user_prompt: str, images: list[str] | None) -> list[dict]:
    if not images:
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
    content: list[dict] = [{"type": "text", "text": user_prompt}]
    for url in images:
        content.append({"type": "image_url", "image_url": {"url": url}})
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": content},
    ]


def _is_ollama_url(base_url: str) -> bool:
    parsed = urlparse(base_url.strip())
    return parsed.port == 11434


def _ollama_chat_url(base_url: str) -> str:
    parsed = urlparse(base_url.strip())
    return f"{parsed.scheme}://{parsed.netloc}/api/chat"


def _to_ollama_messages(messages: list[dict]) -> list[dict]:
    converted: list[dict] = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            texts: list[str] = []
            imgs: list[str] = []
            for part in content:
                if part.get("type") == "text":
                    texts.append(part.get("text", ""))
                elif part.get("type") == "image_url":
                    url = part.get("image_url", {}).get("url", "")
                    b64 = url.split(",", 1)[1] if "," in url else url
                    if b64:
                        imgs.append(b64)
            entry: dict = {"role": msg["role"], "content": "\n".join(texts)}
            if imgs:
                entry["images"] = imgs
            converted.append(entry)
        else:
            converted.append({"role": msg["role"], "content": content or ""})
    return converted


class LLMClient:
    def __init__(self, timeout_seconds: float = 240.0, retry_delays: tuple[float, ...] = (2.0, 4.0)):
        self.timeout_seconds = timeout_seconds
        self.retry_delays = retry_delays

    async def _complete_ollama(self, provider: ProviderConfig, messages: list[dict], temperature: float) -> str:
        # Ollama /v1 ignores num_ctx and defaults to 32K (spilling 9B models to CPU on 8 GB GPUs);
        # native /api/chat honors num_ctx and think=False so 9B runs 100% on GPU.
        url = _ollama_chat_url(provider.base_url)
        payload = {
            "model": provider.model,
            "messages": _to_ollama_messages(messages),
            "stream": False,
            "think": not provider.fast_mode,
            "options": {
                "temperature": temperature,
                "num_ctx": provider.num_ctx,
                "num_predict": 4096,
                "repeat_penalty": 1.05,
            },
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                resp = await client.post(url, json=payload)
        except httpx.TimeoutException as exc:
            raise LLMError(f"Ollama request timed out ({provider.model}): {exc}", status_code=504) from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"Ollama connection failed ({provider.model}): {exc}", status_code=502) from exc

        if resp.status_code == 400:
            req = httpx.Request("POST", url)
            raise BadRequestError(resp.text[:300], response=httpx.Response(400, request=req), body=None)
        if resp.status_code >= 400:
            raise LLMError(f"Ollama error {resp.status_code} ({provider.model}): {resp.text[:300]}", status_code=502)
        try:
            body = resp.json()
        except ValueError as exc:
            raise LLMError(f"Ollama returned non-JSON response ({provider.model}): {resp.text[:200]}", status_code=502) from exc
        return (body.get("message", {}).get("content") or "").strip()

    async def _complete(self, provider: ProviderConfig, messages: list[dict], temperature: float) -> str:
        if _is_ollama_url(provider.base_url):
            return await self._complete_ollama(provider, messages, temperature)
        client = AsyncOpenAI(
            base_url=provider.base_url.rstrip("/"),
            api_key=provider.api_key or "ollama",
            timeout=self.timeout_seconds,
        )
        try:
            for attempt in range(len(self.retry_delays) + 1):
                try:
                    resp = await client.chat.completions.create(
                        model=provider.model,
                        messages=messages,
                        temperature=temperature,
                    )
                    break
                except APITimeoutError as exc:
                    raise LLMError(f"Model request timed out ({provider.model}): {exc}", status_code=504) from exc
                except BadRequestError:
                    raise
                except APIStatusError as exc:
                    if exc.status_code in (429, 503) and attempt < len(self.retry_delays):
                        await asyncio.sleep(self.retry_delays[attempt])
                        continue
                    raise LLMError(f"Model request failed ({provider.model}): {exc}", status_code=502) from exc
                except APIConnectionError as exc:
                    raise LLMError(f"Model request failed ({provider.model}): {exc}", status_code=502) from exc
        finally:
            await client.close()
        if not resp.choices:
            raise LLMError(f"Model returned empty choices ({provider.model})", status_code=502)
        return (resp.choices[0].message.content or "").strip()

    async def chat_json(
        self,
        provider: ProviderConfig,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        images: list[str] | None = None,
        temperature: float = 0.2,
    ) -> T:
        use_images = images if (images and provider.send_image) else None
        messages = _build_messages(system_prompt, user_prompt, use_images)
        try:
            raw = await self._complete(provider, messages, temperature)
        except BadRequestError as exc:
            raise LLMError(f"Provider rejected request ({provider.model}): {exc}", status_code=502) from exc

        try:
            return schema.model_validate_json(extract_json_text(raw))
        except (ValueError, ValidationError) as first_err:
            repair_prompt = (
                f"Your previous response failed JSON schema validation: {first_err}.\n"
                f"Return ONLY a valid JSON object matching this schema:\n"
                f"{json.dumps(schema.model_json_schema())}\n\n"
                f"Previous output:\n{raw[:3000]}"
            )
            repair_messages = _build_messages(system_prompt, repair_prompt, None)
            try:
                repaired = await self._complete(provider, repair_messages, 0.0)
                return schema.model_validate_json(extract_json_text(repaired))
            except (BadRequestError, ValueError, ValidationError) as second_err:
                raise LLMError(f"Model returned invalid JSON after repair: {second_err}", status_code=502) from second_err

    async def chat_html(
        self,
        provider: ProviderConfig,
        system_prompt: str,
        user_prompt: str,
        images: list[str] | None = None,
        temperature: float = 0.3,
        allow_text_fallback: bool = False,
    ) -> tuple[str, bool]:
        use_images = images if (images and provider.send_image) else None
        messages = _build_messages(system_prompt, user_prompt, use_images)
        used_vision = bool(use_images)
        try:
            raw = await self._complete(provider, messages, temperature)
        except BadRequestError as exc:
            if allow_text_fallback and use_images:
                used_vision = False
                try:
                    raw = await self._complete(provider, _build_messages(system_prompt, user_prompt, None), temperature)
                except BadRequestError as exc2:
                    raise LLMError(
                        f"Provider rejected HTML fallback request ({provider.model}): {exc2}",
                        status_code=502,
                    ) from exc2
            else:
                raise LLMError(f"Provider rejected HTML request ({provider.model}): {exc}", status_code=502) from exc
        try:
            return extract_html_document(raw), used_vision
        except ValueError as exc:
            raise LLMError(f"Model did not return a valid HTML document: {exc}", status_code=502) from exc

    async def chat_code(
        self,
        provider: ProviderConfig,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
    ) -> str:
        messages = _build_messages(system_prompt, user_prompt, None)
        try:
            raw = await self._complete(provider, messages, temperature)
        except BadRequestError as exc:
            raise LLMError(f"Provider rejected code export request ({provider.model}): {exc}", status_code=502) from exc
        try:
            return extract_code_block(raw)
        except ValueError as exc:
            raise LLMError(f"Model did not return valid code: {exc}", status_code=502) from exc
