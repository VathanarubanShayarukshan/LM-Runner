"""FastAPI application: web UI, management API and OpenAI-compatible endpoints."""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import Body, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import (
    attachments,
    config,
    desktop,
    engine,
    hardware,
    hf,
    model_registry,
    quantizer,
    rag,
    skills,
    websearch,
)
from .events import bus
from .gguf import read_gguf
from .job_runners import dispatch
from .jobs import _public_job, job_manager
from .llama_backend import BackendError, choose_backend, installed_backends, server
from .model_registry import register_gguf, register_repo
from .store import get_store
from .utils import human_size, json_safe, slugify, utcnow

STARTED = time.time()
_HF_CACHE: dict[str, tuple[float, dict]] = {}


def cached_model_info(repo_id: str, refresh: bool = False) -> dict:
    now = time.time()
    cached = _HF_CACHE.get(repo_id)
    if cached and not refresh and now - cached[0] < 600:
        return cached[1]
    info = hf.get_model_info(repo_id)
    _HF_CACHE[repo_id] = (now, info)
    if len(_HF_CACHE) > 40:
        oldest = sorted(_HF_CACHE.items(), key=lambda item: item[1][0])[:10]
        for key, _ in oldest:
            _HF_CACHE.pop(key, None)
    return info


def _verdict_for(model: dict, context: int, gpu_only: bool) -> dict:
    path = Path(model["path"])
    size = int(model.get("size_bytes") or 0)
    gguf = (model.get("manifest") or {}).get("gguf") or {}
    params = int(model.get("params") or 0)
    layers = int(gguf.get("block_count") or 0)
    kv_heads = int(gguf.get("head_count_kv") or 0)
    head_dim = 0
    if gguf.get("embedding_length") and gguf.get("head_count"):
        head_dim = int(gguf["embedding_length"]) // max(1, int(gguf["head_count"]))
    verdict = hardware.estimate(
        params=params,
        quant=model.get("quant") or "Q4_K_M",
        context=context,
        layers=layers,
        kv_heads=kv_heads,
        head_dim=head_dim,
        model_bytes=size,
        gpu_only=gpu_only,
        disk_needed=0,
    )
    backend = choose_backend()
    is_gpu = bool(backend and backend.get("variant") != "cpu")
    if gpu_only and not is_gpu:
        verdict["can_load"] = False
        verdict["headline"] = "No GPU backend selected"
        verdict["reasons"].append(
            "Install the Vulkan/CUDA llama.cpp backend in Settings, or turn off GPU-only mode."
        )
    verdict["backend_ready"] = bool(backend)
    verdict["backend"] = backend.get("variant", "") if backend else ""
    return verdict


async def _auto_load_last() -> None:
    await asyncio.sleep(2.5)
    try:
        store = get_store()
        settings = store.get_settings()
        if not settings.get("auto_load_last"):
            return
        model = store.get_model(settings.get("last_model_id") or "")
        if model and model.get("format") == "gguf":
            await server.load(
                model,
                {
                    "gpu_only": settings.get("gpu_only", True),
                    "context": settings.get("context_size", 4096),
                    "no_mmap": settings.get("no_mmap", True),
                },
            )
            bus.publish("log", level="info", message=f"Auto-loaded {model['name']}")
    except Exception as exc:
        bus.publish("log", level="warning", message=f"Auto-load failed: {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    skills.ensure_default_skills()
    store = get_store()
    store.interrupt_active_jobs()
    store.prune_jobs()
    try:
        model_registry.scan_models_dir()
    except Exception as exc:
        bus.publish("log", level="warning", message=f"Model scan failed: {exc}")
    loop = asyncio.get_running_loop()
    bus.bind(loop)
    job_manager.bind(loop, dispatch)
    auto_task = asyncio.create_task(_auto_load_last())
    bus.publish("server", status="started", version=config.VERSION)
    try:
        yield
    finally:
        auto_task.cancel()
        await job_manager.shutdown()
        try:
            await server.unload()
        except Exception:
            pass
        store.close()
        bus.publish("server", status="stopped")


app = FastAPI(
    title="LM Runner API",
    version=config.VERSION,
    description="Local LLM runner with Hugging Face downloads, GGUF quantization and an agentic chat API.",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def api_key_guard(request: Request, call_next):
    path = request.url.path
    if not (path == "/api" or path.startswith("/api/") or path.startswith("/v1")):
        return await call_next(request)
    if path == "/api/health":
        return await call_next(request)
    try:
        expected = str(get_store().get_setting("api_key", "") or "")
    except Exception:
        expected = ""
    if not expected:
        return await call_next(request)
    provided = request.headers.get("x-api-key") or request.query_params.get("key") or ""
    auth = request.headers.get("authorization") or ""
    if not provided and auth.lower().startswith("bearer "):
        provided = auth[7:].strip()
    if provided != expected:
        return JSONResponse({"detail": "API key required"}, status_code=401)
    return await call_next(request)


@app.middleware("http")
async def web_asset_no_cache(request: Request, call_next):
    """The UI is served from local disk, so always revalidate after edits/updates."""
    response = await call_next(request)
    path = request.url.path
    if not (path == "/api" or path.startswith("/api/") or path.startswith("/v1")):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


def _store():
    return get_store()


# --------------------------------------------------------------------- health
@app.get("/api/health")
async def health():
    settings = _store().get_settings()
    return {
        "ok": True,
        "version": config.VERSION,
        "uptime": round(time.time() - STARTED, 1),
        "loaded": server.state()["status"] == "loaded",
        "auth_required": bool(settings.get("api_key")),
        "time": utcnow(),
    }


@app.get("/api/system")
async def system():
    store = _store()
    hw = hardware.detect()
    settings = store.get_settings()
    toolchain = quantizer.toolchain_status()
    desktop_installed = False
    try:
        desktop_installed = desktop.shortcut_path().exists()
    except Exception:
        pass
    return {
        "version": config.VERSION,
        "hardware": hw,
        "backend": server.state(),
        "backends": installed_backends(),
        "toolchain": toolchain,
        "stats": store.stats(),
        "settings_public": {
            "gpu_only": settings.get("gpu_only"),
            "context_size": settings.get("context_size"),
            "backend_preference": settings.get("backend_preference"),
            "port": settings.get("port"),
            "host": settings.get("host"),
            "auto_load_last": settings.get("auto_load_last"),
            "allow_unsafe_download": settings.get("allow_unsafe_download"),
        },
        "paths": {
            "home": str(config.HOME_DIR),
            "models": str(config.MODELS_DIR),
            "data": str(config.DATA_DIR),
            "logs": str(config.LOGS_DIR),
            "workspace": str(config.WORKSPACE_DIR),
        },
        "desktop_shortcut": desktop_installed,
        "auth_required": bool(settings.get("api_key")),
        "started_at": STARTED,
    }


# ------------------------------------------------------------------- settings
SETTING_KEYS = set(config.DEFAULT_SETTINGS) | {
    "workspace",
    "skills_enabled",
    "quant_keep_intermediate",
    "conversion_outtype",
}


@app.get("/api/settings")
async def get_settings():
    return _store().get_settings()


@app.patch("/api/settings")
async def patch_settings(payload: dict = Body(...)):
    store = _store()
    changed = {k: v for k, v in payload.items() if k in SETTING_KEYS}
    if "providers" in changed:
        providers = []
        seen = set()
        for item in changed["providers"] or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("id") or "Provider").strip()
            pid = slugify(item.get("id") or name) or f"provider-{len(providers) + 1}"
            base = pid
            idx = 2
            while pid in seen:
                pid = f"{base}-{idx}"
                idx += 1
            seen.add(pid)
            providers.append(
                {
                    "id": pid,
                    "name": name or pid,
                    "type": str(item.get("type") or "openai"),
                    "base_url": str(item.get("base_url") or ""),
                    "api_key": str(item.get("api_key") or ""),
                    "models": item.get("models") if isinstance(item.get("models"), list) else [],
                }
            )
        changed["providers"] = providers
    if "port" in changed:
        try:
            changed["port"] = int(changed["port"])
            if not (1 <= changed["port"] <= 65535):
                raise ValueError
        except Exception:
            raise HTTPException(400, "Invalid port")
    if "context_size" in changed:
        changed["context_size"] = max(512, min(131072, int(changed["context_size"])))
    if "api_key" in changed:
        changed["api_key"] = str(changed["api_key"] or "")
    if "theme" in changed:
        changed["theme"] = str(changed["theme"]).lower()
        if changed["theme"] not in {"dark", "light", "system"}:
            raise HTTPException(400, "theme must be dark, light or system")
    if "accent" in changed:
        accent = str(changed["accent"] or "").strip()
        if not re.match(r"^#[0-9a-fA-F]{6}$", accent):
            raise HTTPException(400, "accent must be a hex colour like #24d4ee")
        changed["accent"] = accent.lower()
    if "font_scale" in changed:
        changed["font_scale"] = max(0.85, min(1.25, float(changed["font_scale"])))
    if "ui_density" in changed:
        changed["ui_density"] = (
            "compact" if str(changed["ui_density"]).lower() == "compact" else "comfortable"
        )
    if "chat_width" in changed:
        changed["chat_width"] = max(640, min(1400, int(changed["chat_width"])))
    current = store.get_settings()
    changed = {key: value for key, value in changed.items() if current.get(key) != value}
    if not changed:
        return {"ok": True, "settings": current, "restart_required": False, "changed": []}
    settings = store.set_settings(changed)
    bus.publish("settings", changed=sorted(changed))
    return {
        "ok": True,
        "settings": settings,
        "restart_required": bool({"host", "port"} & set(changed)),
        "changed": sorted(changed),
    }


# --------------------------------------------------------------------- models
def _model_public(model: dict) -> dict:
    loaded_id = (server.model or {}).get("id") if server.status == "loaded" else ""
    return {
        **model,
        "size_human": human_size(model.get("size_bytes")),
        "params_human": _params_human(model.get("params")),
        "loaded": bool(loaded_id and loaded_id == model["id"]),
        "exists": Path(model["path"]).exists(),
        "source_url": model.get("source_url") or "",
        "can_chat": model.get("format") == "gguf",
    }


def _params_human(params: int | None) -> str:
    params = int(params or 0)
    if not params:
        return "—"
    if params >= 1e12:
        return f"{params / 1e12:.1f}T"
    if params >= 1e9:
        return f"{params / 1e9:.1f}B"
    return f"{params / 1e6:.0f}M"


@app.get("/api/models")
async def list_models():
    return {"models": [_model_public(m) for m in _store().list_models()]}


@app.get("/api/models/{model_id}")
async def get_model(model_id: str):
    model = _store().get_model(model_id)
    if not model:
        raise HTTPException(404, "Model not found")
    return _model_public(model)


@app.get("/api/models/{model_id}/check")
async def check_model_load(model_id: str, context: int | None = None, gpu_only: bool | None = None):
    model = _store().get_model(model_id)
    if not model:
        raise HTTPException(404, "Model not found")
    settings = _store().get_settings()
    verdict = _verdict_for(
        model,
        context or int(settings.get("context_size") or 4096),
        settings.get("gpu_only", True) if gpu_only is None else gpu_only,
    )
    return {"model": _model_public(model), "verdict": verdict}


@app.post("/api/models/import")
async def import_model(payload: dict = Body(...)):
    path = str(payload.get("path") or "").strip()
    if not path:
        raise HTTPException(400, "Path is required")
    copy = bool(payload.get("copy", True))
    name = payload.get("name") or None
    job = job_manager.create(
        "import",
        f"Import {Path(path).name}",
        {"path": str(Path(path).expanduser()), "copy": copy, "name": name},
    )
    return {"ok": True, "job": _public_job(job, include_result=True)}


@app.post("/api/models/upload")
async def upload_model(
    file: UploadFile = File(...),
    name: str = "",
    copy: bool = True,
):
    """Browser-friendly import: receive a GGUF file and register it."""
    safe = re.sub(r"[^A-Za-z0-9._ -]+", "_", Path(file.filename or "model.gguf").name)
    if not safe.lower().endswith(".gguf"):
        raise HTTPException(400, "Upload a .gguf file. For raw HF repos, use the local folder path.")
    target = config.TMP_DIR / f"upload-{uuid.uuid4().hex[:10]}-{safe}"
    target.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    try:
        with target.open("wb") as handle:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > 64 * 1024**3:
                    raise HTTPException(413, "File is too large")
                handle.write(chunk)
    except HTTPException:
        target.unlink(missing_ok=True)
        raise
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(400, f"Upload failed: {exc}") from exc
    job = job_manager.create(
        "import",
        f"Import {safe}",
        {"path": str(target), "copy": bool(copy), "name": name or None},
    )
    return {"ok": True, "job": _public_job(job, include_result=True)}


@app.post("/api/models/scan")
async def scan_models():
    count = await asyncio.to_thread(model_registry.scan_models_dir)
    return {"ok": True, "registered": count}


@app.post("/api/models/{model_id}/load")
async def load_model(model_id: str, payload: dict = Body(default={})):
    model = _store().get_model(model_id)
    if not model:
        raise HTTPException(404, "Model not found")
    if model["format"] != "gguf":
        raise HTTPException(400, "This is a raw HF repository. Quantize it to GGUF before loading.")
    settings = _store().get_settings()
    options = {
        "gpu_only": bool(payload.get("gpu_only", settings.get("gpu_only", True))),
        "context": int(payload.get("context") or settings.get("context_size") or 4096),
        "threads": int(payload.get("threads") or settings.get("threads") or 0),
        "no_mmap": bool(payload.get("no_mmap", settings.get("no_mmap", True))),
        "allow_cpu": bool(payload.get("allow_cpu", False)),
        "gpu_layers": payload.get("gpu_layers"),
        "timeout": payload.get("timeout") or 900,
    }
    try:
        state = await server.load(model, options)
    except BackendError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "backend": state}


@app.post("/api/models/{model_id}/unload")
async def unload_model(model_id: str):
    if server.model and server.model.get("id") == model_id:
        await server.unload()
    return {"ok": True, "backend": server.state()}


@app.delete("/api/models/{model_id}")
async def delete_model(model_id: str, delete_files: bool = False):
    model = _store().get_model(model_id)
    if not model:
        raise HTTPException(404, "Model not found")
    if server.model and server.model.get("id") == model_id:
        await server.unload()
    try:
        result = await asyncio.to_thread(model_registry.delete_model, model_id, delete_files)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **result}


@app.post("/api/models/{model_id}/export")
async def export_model(model_id: str):
    try:
        result = await asyncio.to_thread(model_registry.export_zip, model_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **result}


# ------------------------------------------------------------------ llama.cpp
@app.get("/api/backend/logs")
async def backend_logs(limit: int = 200):
    return {"logs": server.logs[-max(1, min(800, limit)) :], "state": server.state()}


@app.post("/api/backend/install")
async def install_backend_route(payload: dict = Body(...)):
    variant = str(payload.get("variant") or "cpu").lower()
    if variant not in {"cpu", "vulkan", "cuda"}:
        raise HTTPException(400, "Unknown backend variant")
    job = job_manager.create(
        "backend_install", f"Install {variant.upper()} backend", {"variant": variant}
    )
    return {"ok": True, "job": _public_job(job, include_result=True)}


@app.get("/api/backend/toolchain")
async def toolchain_route():
    return quantizer.toolchain_status()


@app.post("/api/backend/toolchain/install")
async def install_toolchain_route():
    job = job_manager.create(
        "toolchain_install", "Install quantizer toolchain", {}
    )
    return {"ok": True, "job": _public_job(job, include_result=True)}


# ------------------------------------------------------------- Hugging Face
@app.get("/api/hf/search")
async def hf_search(q: str = "", limit: int = 24, gguf_only: bool = False):
    return await asyncio.to_thread(hf.search_models, q, limit, gguf_only)


@app.get("/api/hf/model")
async def hf_model(id: str):
    try:
        info = await asyncio.to_thread(cached_model_info, id, False)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    summary = {k: info.get(k) for k in (
        "repo_id", "author", "format", "params", "downloads", "likes", "tags", "gated",
        "pipeline_tag", "last_modified", "recommended_file", "weight_bytes", "files",
        "gguf_files", "config",
    )}
    return {"ok": True, "info": summary}


@app.get("/api/hf/check")
async def hf_check(
    id: str,
    filename: str | None = None,
    quant: str = "Q4_K_M",
    context: int | None = None,
    gpu_only: bool | None = None,
):
    settings = _store().get_settings()
    try:
        info = await asyncio.to_thread(cached_model_info, id, False)
        verdict = await asyncio.to_thread(
            hf.check_model,
            id,
            filename=filename,
            quant=quant,
            context=context or int(settings.get("context_size") or 4096),
            gpu_only=settings.get("gpu_only", True) if gpu_only is None else gpu_only,
            info=info,
        )
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "verdict": verdict}


@app.post("/api/hf/download")
async def hf_download(payload: dict = Body(...)):
    repo_id = str(payload.get("repo_id") or "").strip()
    if not repo_id:
        raise HTTPException(400, "repo_id is required")
    filename = payload.get("filename") or None
    quant = str(payload.get("quant") or "Q4_K_M")
    mode = str(payload.get("mode") or "convert")
    force = bool(payload.get("force"))
    settings = _store().get_settings()
    context = int(payload.get("context") or settings.get("context_size") or 4096)
    gpu_only = bool(payload.get("gpu_only", settings.get("gpu_only", True)))
    try:
        info = await asyncio.to_thread(cached_model_info, repo_id, False)
        verdict = await asyncio.to_thread(
            hf.check_model,
            repo_id,
            filename=filename,
            quant=quant,
            context=context,
            gpu_only=gpu_only,
            info=info,
        )
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    allow_unsafe = bool(settings.get("allow_unsafe_download")) and force
    if not verdict["can_download"] and not allow_unsafe:
        return JSONResponse(
            status_code=409,
            content={
                "detail": f"Blocked by hardware check: {verdict['headline']}",
                "verdict": verdict,
                "blocked": True,
            },
        )
    actual_mode = "gguf" if info["format"] == "gguf" else mode
    job = job_manager.create(
        "download",
        f"Download {repo_id}",
        {
            "repo_id": repo_id,
            "filename": filename or verdict.get("filename") or None,
            "mode": actual_mode,
            "quant": quant,
            "context": context,
            "gpu_only": gpu_only,
            "force": allow_unsafe,
        },
    )
    return {"ok": True, "job": _public_job(job, include_result=True), "verdict": verdict}


@app.post("/api/hf/resolve")
async def hf_resolve(payload: dict = Body(...)):
    try:
        return {"ok": True, **hf.parse_hf_url(str(payload.get("url") or ""))}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ------------------------------------------------------------------ quantize
@app.get("/api/quantize/options")
async def quantize_options():
    models = _store().list_models()
    sources = []
    for model in models:
        # Every repo and every GGUF can be converted/re-quantized. Already
        # quantized GGUF files are flagged so the UI can show a quality warning.
        entry = _model_public(model)
        src_quant = (model.get("quant") or "").upper()
        entry["requantize"] = model["format"] == "gguf" and src_quant not in {
            "F16",
            "BF16",
            "F32",
            "",
        }
        sources.append(entry)
    return {
        "quants": quantizer.QUANTS,
        "sources": sources,
        "toolchain": quantizer.toolchain_status(),
        "hf_space": "https://huggingface.co/spaces/ggml-org/gguf-my-repo",
        "note": "Any HF repo or GGUF → any GGUF bit width (2/3/4/5/6/8-bit, IQ quants, or a custom llama-quantize type). "
        "Re-quantizing an already-quantized file is allowed but loses quality — F16 gives the best result.",
    }


@app.post("/api/quantize")
async def quantize_route(payload: dict = Body(...)):
    source_type = str(payload.get("source_type") or "model")
    quant = str(payload.get("quant") or "Q3_K_M").strip()
    if not quant or not quant.replace("_", "").isalnum():
        raise HTTPException(400, "Invalid quantization type")
    out_name = str(payload.get("out_name") or "").strip()
    settings = _store().get_settings()
    context = int(payload.get("context") or settings.get("context_size") or 4096)
    gpu_only = bool(payload.get("gpu_only", settings.get("gpu_only", True)))
    if source_type == "model":
        model = _store().get_model(str(payload.get("source_model_id") or ""))
        if not model:
            raise HTTPException(404, "Source model not found")
        # Re-quantization is deliberately allowed for every GGUF. The job logs
        # a quality warning and llama-quantize uses --allow-requantize.
        source_model_id = model["id"]
        repo_id = ""
    elif source_type == "hf":
        repo_id = str(payload.get("repo_id") or "").strip()
        if not repo_id:
            raise HTTPException(400, "repo_id is required")
        try:
            info = await asyncio.to_thread(cached_model_info, repo_id, False)
            verdict = await asyncio.to_thread(
                hf.check_model,
                repo_id,
                filename=payload.get("filename"),
                quant=quant,
                context=context,
                gpu_only=gpu_only,
                info=info,
            )
        except Exception as exc:
            raise HTTPException(400, str(exc)) from exc
        if not verdict["can_download"] and not settings.get("allow_unsafe_download"):
            raise HTTPException(409, f"Blocked by hardware check: {verdict['headline']}")
        source_model_id = ""
    else:
        raise HTTPException(400, "source_type must be `model` or `hf`")
    job = job_manager.create(
        "quantize",
        f"Quantize to {quant}",
        {
            "source_type": source_type,
            "source_model_id": source_model_id,
            "repo_id": repo_id,
            "filename": payload.get("filename"),
            "quant": quant,
            "out_name": out_name,
            "imatrix": bool(payload.get("imatrix")),
            "calibration_text": str(payload.get("calibration_text") or "")[:200000],
            "calibration_path": str(payload.get("calibration_path") or ""),
            "threads": int(payload.get("threads") or 0),
            "context": context,
            "gpu_only": gpu_only,
        },
    )
    return {"ok": True, "job": _public_job(job, include_result=True)}


# --------------------------------------------------------------- attachments
@app.post("/api/attachments")
async def upload_attachments(files: list[UploadFile] = File(...)):
    saved = []
    for file in files:
        data = await file.read()
        try:
            saved.append(await asyncio.to_thread(attachments.save_bytes, file.filename or "file", data))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "attachments": saved}


@app.get("/api/attachments/{attachment_id}/download")
async def download_attachment(attachment_id: str):
    meta = attachments.get(attachment_id)
    if not meta:
        raise HTTPException(404, "Attachment not found")
    path = Path(str(meta.get("stored") or ""))
    if not path.is_file():
        raise HTTPException(404, "Attachment file is missing")
    return FileResponse(path, filename=meta.get("name") or path.name)


@app.delete("/api/attachments/{attachment_id}")
async def delete_attachment(attachment_id: str):
    attachments.delete(attachment_id)
    return {"ok": True}


# ------------------------------------------------------------------- projects
@app.get("/api/projects")
async def list_projects():
    return {"projects": _store().list_projects()}


@app.post("/api/projects")
async def create_project(payload: dict = Body(...)):
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "Project name is required")
    project = _store().create_project(
        name=name,
        description=str(payload.get("description") or ""),
        instructions=str(payload.get("instructions") or ""),
        model=str(payload.get("model") or ""),
        kb_ids=list(payload.get("kb_ids") or []),
    )
    return {"ok": True, "project": project}


@app.get("/api/projects/{project_id}")
async def get_project(project_id: str):
    store = _store()
    project = store.get_project(project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    chats = store.list_chats(limit=100, project_id=project_id)
    return {"project": project, "chats": chats}


@app.patch("/api/projects/{project_id}")
async def patch_project(project_id: str, payload: dict = Body(...)):
    fields: dict = {}
    for key in ("name", "description", "instructions", "model"):
        if key in payload:
            fields[key] = str(payload[key] or "")
    if "kb_ids" in payload:
        fields["kb_ids"] = [str(item) for item in (payload.get("kb_ids") or [])]
    project = _store().update_project(project_id, **fields)
    if not project:
        raise HTTPException(404, "Project not found")
    return {"ok": True, "project": project}


@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str):
    store = _store()
    if not store.get_project(project_id):
        raise HTTPException(404, "Project not found")
    store.delete_project(project_id)
    return {"ok": True}


# ---------------------------------------------------------------------- chat
@app.get("/api/chats")
async def list_chats(project_id: str | None = None):
    store = _store()
    chats = store.list_chats(project_id=project_id)
    for chat in chats:
        messages = store.list_messages(chat["id"])
        last = next((m for m in reversed(messages) if m.get("content")), None)
        chat["preview"] = (last or {}).get("content", "")[:140] if last else ""
        chat["message_count"] = len(messages)
        active = store.active_generation_for_chat(chat["id"])
        chat["active_job"] = _public_job(active, include_result=False) if active else None
    return {"chats": chats}


@app.post("/api/chats")
async def create_chat(payload: dict = Body(default={})):
    project_id = str(payload.get("project_id") or "")
    project = _store().get_project(project_id) if project_id else None
    chat = _store().create_chat(
        title=str(payload.get("title") or "New chat"),
        model=str(payload.get("model") or (project or {}).get("model") or ""),
        settings=payload.get("settings") or {},
        project_id=project_id if project else "",
    )
    return {"ok": True, "chat": chat}


@app.get("/api/chats/{chat_id}")
async def get_chat(chat_id: str):
    store = _store()
    chat = store.get_chat(chat_id)
    if not chat:
        raise HTTPException(404, "Chat not found")
    messages = store.list_messages(chat_id)
    active = store.active_generation_for_chat(chat_id)
    return {
        "chat": chat,
        "messages": messages,
        "active_job": _public_job(active, include_result=True) if active else None,
    }


@app.patch("/api/chats/{chat_id}")
async def patch_chat(chat_id: str, payload: dict = Body(...)):
    store = _store()
    if not store.get_chat(chat_id):
        raise HTTPException(404, "Chat not found")
    fields = {}
    if "title" in payload:
        fields["title"] = str(payload["title"])[:120]
    if "model" in payload:
        fields["model"] = str(payload["model"])
    if "project_id" in payload:
        project_id = str(payload["project_id"] or "")
        fields["project_id"] = project_id if (not project_id or store.get_project(project_id)) else ""
    if "settings" in payload and isinstance(payload["settings"], dict):
        current = store.get_chat(chat_id)["settings"]
        fields["settings"] = {**current, **payload["settings"]}
    chat = store.update_chat(chat_id, **fields)
    return {"ok": True, "chat": chat}


@app.delete("/api/chats/{chat_id}")
async def delete_chat(chat_id: str):
    store = _store()
    if not store.get_chat(chat_id):
        raise HTTPException(404, "Chat not found")
    active = store.active_generation_for_chat(chat_id)
    if active:
        job_manager.cancel(active["id"])
    store.delete_chat(chat_id)
    return {"ok": True}


@app.post("/api/chat")
async def chat_send(payload: dict = Body(...)):
    store = _store()
    message = str(payload.get("message") or "").strip()
    if not message:
        raise HTTPException(400, "Message is required")
    chat_id = payload.get("chat_id")
    chat = store.get_chat(chat_id) if chat_id else None
    if chat:
        active = store.active_generation_for_chat(chat["id"])
        if active and active["status"] in {"queued", "running"}:
            raise HTTPException(409, f"A response is already generating in this chat ({active['status']}). Pause it first or open another chat.")
    attachment_ids = [str(item) for item in (payload.get("attachment_ids") or []) if item]
    uploaded = attachments.resolve(attachment_ids)
    if not chat:
        title = message.replace("\n", " ")[:60] or (uploaded[0]["name"] if uploaded else "New chat")
        project_id = str(payload.get("project_id") or "")
        project = store.get_project(project_id) if project_id else None
        chat = store.create_chat(
            title=title,
            model=str(payload.get("model") or (project or {}).get("model") or ""),
            settings={},
            project_id=project_id if project else "",
        )
    project = store.get_project(chat.get("project_id") or "") if chat.get("project_id") else None
    settings = store.get_settings()
    defaults = {
        "temperature": settings.get("temperature", 0.7),
        "top_p": settings.get("top_p", 0.95),
        "max_tokens": settings.get("max_tokens", 1024),
        "repeat_penalty": settings.get("repeat_penalty", 1.05),
        "agent": False,
        "web": False,
        "rag": bool(payload.get("options", {}).get("kb_ids")),
        "kb_ids": [],
        "skill_ids": [],
        "gpu_only": settings.get("gpu_only", True),
        "context": settings.get("context_size", 4096),
        "system_prompt": "",
        "agent_max_steps": settings.get("agent_max_steps", 6),
        "rag_top_k": settings.get("rag_top_k", 5),
    }
    options = {**defaults, **(chat.get("settings") or {}), **(payload.get("options") or {})}
    if project:
        # Project defaults fill gaps; an explicit chat/request choice wins.
        if not options.get("kb_ids") and project.get("kb_ids"):
            options["kb_ids"] = list(project["kb_ids"])
            options["rag"] = True
        if not str(options.get("system_prompt") or "").strip() and project.get("instructions"):
            options["system_prompt"] = str(project["instructions"])
    model_ref = str(
        payload.get("model") or chat.get("model") or (project or {}).get("model") or ""
    )
    if not model_ref:
        loaded = (server.model or {}).get("id") if server.status == "loaded" else ""
        model_ref = f"local:{loaded}" if loaded else ""
    if not model_ref:
        raise HTTPException(400, "Choose a model first")
    user_meta = {"attachments": uploaded} if uploaded else {}
    user_message = store.add_message(chat["id"], "user", message, meta=user_meta)
    history = [
        {"role": m["role"], "content": attachments.message_content(m)}
        for m in store.list_messages(chat["id"])
        if m["role"] in {"user", "assistant"} and (m.get("content") or (m.get("meta") or {}).get("attachments"))
    ]
    assistant = store.add_message(
        chat["id"],
        "assistant",
        "",
        meta={"status": "queued", "model": model_ref},
    )
    job = job_manager.create(
        "generation",
        f"Chat: {chat['title'][:60]}",
        {
            "chat_id": chat["id"],
            "assistant_message_id": assistant["id"],
            "user_message_id": user_message["id"],
            "model": model_ref,
            "messages": history,
            "options": options,
        },
    )
    store.update_message(assistant["id"], meta={"status": "queued", "model": model_ref, "job_id": job["id"]})
    store.update_chat(chat["id"], model=model_ref)
    store.set_setting("last_chat_id", chat["id"])
    return {
        "ok": True,
        "chat_id": chat["id"],
        "user_message_id": user_message["id"],
        "assistant_message_id": assistant["id"],
        "attachments": uploaded,
        "project_id": chat.get("project_id") or "",
        "job": _public_job(job, include_result=True),
        "options": options,
    }


@app.post("/api/chats/{chat_id}/resume")
async def resume_chat(chat_id: str):
    store = _store()
    if not store.get_chat(chat_id):
        raise HTTPException(404, "Chat not found")
    job = store.active_generation_for_chat(chat_id)
    if not job:
        raise HTTPException(404, "No paused or interrupted response in this chat")
    if job["status"] in {"queued", "running"}:
        return {"ok": True, "job": _public_job(job, include_result=True)}
    if job["status"] not in {"paused", "interrupted", "error"}:
        raise HTTPException(400, f"Job is {job['status']} and cannot be resumed")
    resumed = job_manager.resume(job["id"])
    return {"ok": True, "job": _public_job(resumed, include_result=True) if resumed else None}


# ---------------------------------------------------------------------- jobs
@app.get("/api/jobs")
async def list_jobs(limit: int = 50, type: str | None = None, status: str | None = None):
    jobs = _store().list_jobs(limit=max(1, min(200, limit)), job_type=type, status=status)
    return {"jobs": [_public_job(job, include_result=False) for job in jobs]}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
    job = _store().get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return {"job": _public_job(job, include_result=True), "raw": job}


@app.get("/api/jobs/{job_id}/logs")
async def get_job_logs(job_id: str, limit: int = 400):
    job = _store().get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    lines = job_manager.log_tail(job_id, limit=limit)
    return {"job_id": job_id, "lines": lines, "count": len(lines)}


@app.post("/api/jobs/{job_id}/pause")
async def pause_job(job_id: str):
    job = job_manager.pause(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return {"ok": True, "job": _public_job(job, include_result=True)}


@app.post("/api/jobs/{job_id}/resume")
async def resume_job(job_id: str):
    job = _store().get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    if job["status"] not in {"paused", "interrupted", "error"}:
        raise HTTPException(400, f"Job is {job['status']} and cannot be resumed")
    resumed = job_manager.resume(job_id)
    return {"ok": True, "job": _public_job(resumed, include_result=True) if resumed else None}


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    job = job_manager.cancel(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return {"ok": True, "job": _public_job(job, include_result=True)}


@app.delete("/api/jobs/{job_id}")
async def delete_job(job_id: str):
    job = _store().get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    if job["status"] in {"queued", "running", "paused"}:
        raise HTTPException(400, "Cancel or finish the job first")
    _store().delete_job(job_id)
    return {"ok": True}


@app.get("/api/events")
async def events(request: Request):
    last = 0
    raw = request.headers.get("last-event-id") or request.query_params.get("last_event_id") or "0"
    try:
        last = int(raw)
    except ValueError:
        last = 0

    async def generator():
        yield ": connected\n\n"
        async for chunk in bus.stream(last):
            if await request.is_disconnected():
                break
            yield chunk

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ----------------------------------------------------------------------- RAG
@app.get("/api/rag/kbs")
async def list_kbs():
    return {"kbs": _store().list_kbs()}


@app.post("/api/rag/kbs")
async def create_kb(payload: dict = Body(...)):
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "Name is required")
    kb = _store().create_kb(name, str(payload.get("description") or ""))
    return {"ok": True, "kb": kb}


@app.delete("/api/rag/kbs/{kb_id}")
async def delete_kb(kb_id: str):
    if not _store().get_kb(kb_id):
        raise HTTPException(404, "Knowledge base not found")
    _store().delete_kb(kb_id)
    return {"ok": True}


@app.get("/api/rag/kbs/{kb_id}")
async def get_kb(kb_id: str):
    kb = _store().get_kb(kb_id)
    if not kb:
        raise HTTPException(404, "Knowledge base not found")
    return {"kb": kb, "documents": _store().list_documents(kb_id)}


@app.get("/api/rag/kbs/{kb_id}/documents")
async def list_documents(kb_id: str):
    return {"documents": _store().list_documents(kb_id)}


@app.post("/api/rag/kbs/{kb_id}/ingest")
async def ingest_path(kb_id: str, payload: dict = Body(...)):
    path = str(payload.get("path") or "").strip()
    if not path:
        raise HTTPException(400, "Path is required")
    try:
        doc = await asyncio.to_thread(
            rag.ingest_path, kb_id, path, payload.get("name"), bool(payload.get("copy", True))
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "document": doc}


@app.post("/api/rag/kbs/{kb_id}/upload")
async def upload_documents(kb_id: str, files: list[UploadFile] = File(...)):
    if not _store().get_kb(kb_id):
        raise HTTPException(404, "Knowledge base not found")
    results = []
    errors = []
    for upload in files:
        try:
            data = await upload.read()
            if len(data) > 200 * 1024 * 1024:
                errors.append({"file": upload.filename, "error": "File exceeds 200 MB"})
                continue
            doc = await asyncio.to_thread(rag.ingest_bytes, kb_id, upload.filename or "document", data)
            results.append(doc)
        except Exception as exc:
            errors.append({"file": upload.filename, "error": str(exc)})
    return {"ok": True, "documents": results, "errors": errors}


@app.delete("/api/rag/documents/{doc_id}")
async def delete_document(doc_id: str):
    ok = await asyncio.to_thread(rag.delete_document, doc_id)
    if not ok:
        raise HTTPException(404, "Document not found")
    return {"ok": True}


@app.post("/api/rag/search")
async def rag_search(payload: dict = Body(...)):
    kb_ids = payload.get("kb_ids") or []
    query = str(payload.get("query") or "").strip()
    if not kb_ids or not query:
        raise HTTPException(400, "kb_ids and query are required")
    results = await asyncio.to_thread(rag.search, kb_ids, query, int(payload.get("top_k") or 5))
    return {"ok": True, "results": results, "context": rag.build_context(results)}


# -------------------------------------------------------------------- skills
@app.get("/api/skills")
async def list_skills():
    return {"skills": skills.list_skills()}


@app.post("/api/skills")
async def create_skill(payload: dict = Body(...)):
    name = str(payload.get("id") or payload.get("name") or "").strip()
    body = str(payload.get("body") or "").strip()
    if not name or not body:
        raise HTTPException(400, "id/name and body are required")
    try:
        skill = skills.save_skill(name, body, str(payload.get("name") or ""), str(payload.get("description") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "skill": skill}


@app.put("/api/skills/{skill_id}")
async def update_skill(skill_id: str, payload: dict = Body(...)):
    body = str(payload.get("body") or payload.get("raw") or "").strip()
    if not body:
        raise HTTPException(400, "body is required")
    skill = skills.save_skill(skill_id, body, str(payload.get("name") or ""), str(payload.get("description") or ""))
    return {"ok": True, "skill": skill}


@app.patch("/api/skills/{skill_id}")
async def toggle_skill(skill_id: str, payload: dict = Body(...)):
    if not skills.get_skill(skill_id):
        raise HTTPException(404, "Skill not found")
    return {"ok": True, **skills.set_enabled(skill_id, bool(payload.get("enabled", True)))}


@app.delete("/api/skills/{skill_id}")
async def delete_skill(skill_id: str):
    if not skills.delete_skill(skill_id):
        raise HTTPException(404, "Skill not found")
    return {"ok": True}


# ----------------------------------------------------------------- web tools
@app.post("/api/websearch")
async def web_search(payload: dict = Body(...)):
    query = str(payload.get("query") or "").strip()
    if not query:
        raise HTTPException(400, "Query is required")
    return await asyncio.to_thread(websearch.search, query, int(payload.get("max_results") or 5))


@app.post("/api/fetch")
async def fetch_url(payload: dict = Body(...)):
    url = str(payload.get("url") or "").strip()
    if not url:
        raise HTTPException(400, "URL is required")
    return await asyncio.to_thread(websearch.fetch_page, url)


@app.post("/api/providers/test")
async def test_provider(payload: dict = Body(...)):
    provider = payload.get("provider") or {}
    model = str(payload.get("model") or (provider.get("models") or [""])[0] if isinstance(provider, dict) else "")
    if not isinstance(provider, dict) or not model:
        raise HTTPException(400, "provider and model are required")
    try:
        result = await engine.complete_chat(
            f"ext:{slugify(provider.get('id') or provider.get('name') or 'test')}:{model}",
            [{"role": "user", "content": "Reply with exactly: OK"}],
            {"max_tokens": 12, "temperature": 0},
            provider_override=provider,
        )
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "reply": result.get("content", "")[:200], "usage": result.get("usage", {})}


# ------------------------------------------------------------------- desktop
@app.post("/api/desktop/shortcut")
async def create_shortcut():
    try:
        result = desktop.install_shortcut()
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **result}


@app.post("/api/desktop/autostart")
async def set_autostart(payload: dict = Body(default={})):
    enabled = bool(payload.get("enabled", True))
    try:
        result = desktop.set_autostart(enabled)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **result}


@app.post("/api/open-folder")
async def open_folder(payload: dict = Body(...)):
    kind = str(payload.get("kind") or "models")
    mapping = {
        "models": config.MODELS_DIR,
        "data": config.DATA_DIR,
        "logs": config.LOGS_DIR,
        "workspace": config.WORKSPACE_DIR,
        "exports": config.DATA_DIR / "exports",
    }
    path = mapping.get(kind)
    if not path:
        raise HTTPException(400, "Unknown folder")
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception as exc:
        raise HTTPException(400, f"Could not open folder: {exc}") from exc
    return {"ok": True, "path": str(path)}


@app.get("/api/logs")
async def server_logs(lines: int = 200):
    path = config.LOG_PATH
    if not path.exists():
        return {"lines": []}
    text = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return {"lines": text[-max(1, min(2000, lines)) :]}


# ------------------------------------------------------- OpenAI compat (/v1)
def _model_slug(model: dict) -> str:
    """Stable OpenAI-friendly id derived from the display name."""
    base = str(model.get("name") or Path(model.get("path") or "").stem or model.get("id") or "model")
    slug = re.sub(r"[^a-z0-9._-]+", "-", base.lower()).strip("-.")
    return slug or model["id"]


def _normalize_model_ref(value: str | None) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    # Accept local:, lm-runner/..., and provider-prefixed forms such as
    # customendpoint/lm-runner/qwen2.5-0.5b-instruct.
    for prefix in ("local:", "lm-runner:", "lm-runner/"):
        if raw.startswith(prefix):
            raw = raw[len(prefix) :]
    raw = raw.split("/")[-1]
    return re.sub(r"[^a-z0-9._-]+", "-", raw).strip("-.")


def _find_local_model(model_name: str | None) -> dict | None:
    store = _store()
    if model_name:
        model = store.get_model(model_name)
        if model:
            return model
        wanted = _normalize_model_ref(model_name)
        candidates = [m for m in store.list_models() if m.get("format") == "gguf"]
        for candidate in candidates:
            fields = {
                candidate.get("id"),
                candidate.get("name"),
                _model_slug(candidate),
                Path(candidate.get("path") or "").stem,
                Path(candidate.get("path") or "").parent.name,
            }
            aliases = {_normalize_model_ref(f) for f in fields if f}
            if wanted in aliases:
                return candidate
    if server.status == "loaded" and server.model:
        return store.get_model(server.model.get("id"))
    return None


async def _ensure_api_model(model: dict) -> None:
    settings = _store().get_settings()
    if server.status == "loaded" and server.model and server.model.get("id") == model["id"]:
        return
    await server.load(
        model,
        {
            "gpu_only": settings.get("gpu_only", True),
            "context": settings.get("context_size", 4096),
            "no_mmap": settings.get("no_mmap", True),
        },
    )


@app.get("/v1/models")
async def v1_models():
    data = []
    for model in _store().list_models():
        if model.get("format") != "gguf":
            continue
        slug = _model_slug(model)
        data.append(
            {
                "id": slug,
                "object": "model",
                "created": 1700000000,
                "owned_by": "lm-runner",
                "name": model.get("name"),
                "root": model["id"],
                "aliases": [model["id"], f"lm-runner/{slug}"],
                "quant": model.get("quant"),
                "size": model.get("size_bytes"),
            }
        )
    return {"object": "list", "data": data}


@app.post("/v1/chat/completions")
async def v1_chat_completions(request: Request):
    body = await request.json()
    model = _find_local_model(body.get("model"))
    if not model:
        raise HTTPException(400, "Model not found. Pass a model id from /v1/models.")
    try:
        await _ensure_api_model(model)
    except BackendError as exc:
        raise HTTPException(400, str(exc)) from exc
    messages = body.get("messages") or []
    options = {
        "temperature": body.get("temperature", 0.7),
        "top_p": body.get("top_p", 0.95),
        "max_tokens": body.get("max_tokens") or 1024,
        "repeat_penalty": body.get("repeat_penalty") or 1.05,
    }
    completion_id = "chatcmpl-" + uuid.uuid4().hex[:24]
    created = int(time.time())
    model_name = model.get("name") or model["id"]

    if body.get("stream"):
        async def generator():
            try:
                async for kind, value, meta in engine.stream_chat(f"local:{model['id']}", messages, options):
                    if kind == "token":
                        chunk = {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": model_name,
                            "choices": [{"index": 0, "delta": {"content": value}, "finish_reason": None}],
                        }
                        yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                    elif kind == "done":
                        final = {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": model_name,
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                            "usage": meta,
                        }
                        yield f"data: {json.dumps(final, ensure_ascii=False)}\n\n"
                        yield "data: [DONE]\n\n"
            except Exception as exc:
                error = {"error": {"message": str(exc), "type": "server_error"}}
                yield f"data: {json.dumps(error, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"

        return StreamingResponse(generator(), media_type="text/event-stream")

    text = ""
    usage = {}
    try:
        async for kind, value, meta in engine.stream_chat(f"local:{model['id']}", messages, options):
            if kind == "token":
                text += value
            elif kind == "done":
                usage = meta or {}
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc
    return {
        "id": completion_id,
        "object": "chat.completion",
        "created": created,
        "model": model_name,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": usage,
    }


@app.post("/v1/completions")
async def v1_completions(request: Request):
    body = await request.json()
    prompt = body.get("prompt") or ""
    if isinstance(prompt, list):
        prompt = "\n".join(str(p) for p in prompt)
    messages = [{"role": "user", "content": str(prompt)}]
    body = {**body, "messages": messages, "stream": False}
    result = await v1_chat_completions_dict(body)
    text = result["choices"][0]["message"]["content"]
    return {
        "id": "cmpl-" + uuid.uuid4().hex[:24],
        "object": "text_completion",
        "created": int(time.time()),
        "model": result["model"],
        "choices": [{"index": 0, "text": text, "finish_reason": "stop"}],
        "usage": result["usage"],
    }


async def v1_chat_completions_dict(body: dict) -> dict:
    # Internal helper that reuses the chat logic without another HTTP hop.
    model = _find_local_model(body.get("model"))
    if not model:
        raise HTTPException(400, "Model not found")
    await _ensure_api_model(model)
    messages = body.get("messages") or []
    options = {
        "temperature": body.get("temperature", 0.7),
        "top_p": body.get("top_p", 0.95),
        "max_tokens": body.get("max_tokens") or 1024,
    }
    text = ""
    usage = {}
    async for kind, value, meta in engine.stream_chat(f"local:{model['id']}", messages, options):
        if kind == "token":
            text += value
        elif kind == "done":
            usage = meta or {}
    return {
        "model": model.get("name") or model["id"],
        "choices": [{"message": {"role": "assistant", "content": text}}],
        "usage": usage,
    }


@app.post("/v1/embeddings")
async def v1_embeddings(request: Request):
    body = await request.json()
    model = _find_local_model(body.get("model"))
    if not model:
        raise HTTPException(400, "Model not found")
    try:
        await _ensure_api_model(model)
    except BackendError as exc:
        raise HTTPException(400, str(exc)) from exc
    async with httpx.AsyncClient(timeout=None) as client:
        resp = await client.post(f"{server.base_url}/v1/embeddings", json=body)
    return JSONResponse(status_code=resp.status_code, content=resp.json())


# --------------------------------------------------------------------- static
if config.WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(config.WEB_DIR), html=True), name="web")
else:
    @app.get("/")
    async def index_placeholder():
        return {"ok": True, "message": "LM Runner API is running. Web UI files are missing."}
