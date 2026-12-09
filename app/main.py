import json
import os
import traceback
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from app.llm import LLMClient, LLMError
from app.pipeline import (
    EXPORT_TARGETS,
    STYLE_PRESETS,
    export_run_code,
    run_audit_image_pipeline,
    run_audit_pipeline,
    run_baseline_pipeline,
    run_polish_pipeline,
)
from app.schemas import ProviderConfig, RunResult
from app.storage import RunStore

load_dotenv()

_ROOT = Path(__file__).resolve().parent.parent
_STATIC_DIR = _ROOT / "static"
_ALLOWED_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
_ALLOWED_MIMES = {"image/jpeg", "image/png", "image/webp"}
_MAX_IMAGE_BYTES = 10 * 1024 * 1024
_MAX_HTML_BYTES = 2 * 1024 * 1024


class AuditRequest(BaseModel):
    html: str
    notes: str = ""
    provider_config: ProviderConfig | None = None


class PolishRequest(BaseModel):
    refiner_provider_config: ProviderConfig
    inspector_provider_config: ProviderConfig | None = None
    style_preset: str = "clean_saas"
    extra_instructions: str = Field(default="", max_length=2000)


class ExportRequest(BaseModel):
    target: str = "nextjs"
    provider_config: ProviderConfig | None = None


def _apply_env_refiner_key(cfg: ProviderConfig) -> ProviderConfig:
    env_url = os.getenv("REFINER_BASE_URL", "").strip().rstrip("/")
    env_key = os.getenv("REFINER_API_KEY", "").strip()
    if not cfg.api_key and env_url and env_key and cfg.base_url.strip().rstrip("/") == env_url:
        return cfg.model_copy(update={"api_key": env_key})
    return cfg


def _default_provider() -> ProviderConfig:
    return ProviderConfig(
        base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
        model=os.getenv("OLLAMA_MODEL", "qwen3.5:9b"),
        api_key=os.getenv("OLLAMA_API_KEY", "ollama"),
    )


def _default_refiner_summary() -> dict[str, str]:
    return {
        "base_url": os.getenv("REFINER_BASE_URL", ""),
        "model": os.getenv("REFINER_MODEL", ""),
    }


async def _read_validated_image(image: UploadFile) -> bytes:
    ext = Path(image.filename or "").suffix.lower()
    if ext not in _ALLOWED_EXTS or (image.content_type and image.content_type.lower() not in _ALLOWED_MIMES):
        raise HTTPException(status_code=400, detail="Unsupported file type. Upload JPG, PNG, or WebP.")
    data = await image.read(_MAX_IMAGE_BYTES + 1)
    if len(data) > _MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image exceeds 10 MB limit.")
    if not data:
        raise HTTPException(status_code=400, detail="Empty image upload.")
    return data


def _parse_provider_config(raw: str | None) -> ProviderConfig:
    if not raw:
        return _default_provider()
    try:
        return ProviderConfig.model_validate_json(raw)
    except (ValidationError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid provider_config: {exc}") from exc


def create_app(store: RunStore | None = None, llm: LLMClient | None = None) -> FastAPI:
    app = FastAPI(title="SketchLens Studio — Visual-to-Code & UI Quality Inspector")
    run_store = store or RunStore(_ROOT / "runs")
    llm_client = llm or LLMClient()

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        traceback.print_exc()
        return JSONResponse(
            status_code=500,
            content={"detail": f"Internal server error ({type(exc).__name__}): {exc}"},
        )

    if _STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(_STATIC_DIR / "index.html")

    @app.get("/api/health")
    async def health() -> dict:
        default = _default_provider()
        ollama_ok = False
        try:
            async with httpx.AsyncClient(timeout=1.5) as client:
                r = await client.get(f"{default.base_url.rstrip('/')}/models")
                ollama_ok = r.status_code == 200
        except Exception:
            ollama_ok = False
        return {
            "status": "ok",
            "ollama_reachable": ollama_ok,
            "default_provider": default.to_summary().model_dump(),
            "default_refiner": _default_refiner_summary(),
            "style_presets": [
                {"id": key, "name": val["name"]} for key, val in STYLE_PRESETS.items()
            ],
        }

    @app.post("/api/runs/baseline", response_model=RunResult)
    async def create_baseline_run(
        image: UploadFile = File(...),
        notes: str = Form(""),
        provider_config: str | None = Form(None),
    ) -> RunResult:
        data = await _read_validated_image(image)
        cfg = _parse_provider_config(provider_config)
        try:
            return await run_baseline_pipeline(data, notes, cfg, run_store, llm_client)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LLMError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @app.post("/api/runs/audit-image", response_model=RunResult)
    async def create_audit_image_run(
        image: UploadFile = File(...),
        notes: str = Form(""),
        provider_config: str | None = Form(None),
    ) -> RunResult:
        data = await _read_validated_image(image)
        cfg = _parse_provider_config(provider_config)
        try:
            return await run_audit_image_pipeline(data, notes, cfg, run_store, llm_client)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LLMError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @app.post("/api/runs/audit", response_model=RunResult)
    async def create_audit_run(payload: AuditRequest) -> RunResult:
        html = payload.html.strip()
        if not html:
            raise HTTPException(status_code=400, detail="HTML input cannot be empty.")
        if len(html.encode("utf-8")) > _MAX_HTML_BYTES:
            raise HTTPException(status_code=413, detail="HTML exceeds 2 MB limit.")

        cfg = payload.provider_config or _default_provider()
        try:
            return await run_audit_pipeline(html, payload.notes, cfg, run_store, llm_client)
        except LLMError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @app.post("/api/runs/{run_id}/polish", response_model=RunResult)
    async def polish_run(run_id: str, payload: PolishRequest) -> RunResult:
        inspector_cfg = payload.inspector_provider_config or _default_provider()
        refiner_cfg = _apply_env_refiner_key(payload.refiner_provider_config)
        try:
            return await run_polish_pipeline(
                run_id=run_id,
                refiner_provider=refiner_cfg,
                inspector_provider=inspector_cfg,
                style_preset=payload.style_preset,
                extra_instructions=payload.extra_instructions,
                store=run_store,
                llm=llm_client,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except LLMError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @app.post("/api/runs/{run_id}/export")
    async def export_run(run_id: str, payload: ExportRequest) -> dict:
        cfg = _apply_env_refiner_key(payload.provider_config) if payload.provider_config else _default_provider()
        try:
            return await export_run_code(
                run_id=run_id,
                target=payload.target,
                provider=cfg,
                store=run_store,
                llm=llm_client,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except LLMError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}", response_model=RunResult)
    async def get_run(run_id: str) -> RunResult:
        try:
            return run_store.load_run(run_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/artifacts/{filename}")
    async def get_artifact(run_id: str, filename: str) -> FileResponse:
        try:
            path = run_store.resolve_artifact(run_id, filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not path.exists():
            raise HTTPException(status_code=404, detail="Artifact not found.")
        return FileResponse(path)

    return app


app = create_app()
