"""Model management, Hugging Face, quantization and backend routes."""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, UploadFile, File
from pydantic import BaseModel

from . import config, hf, model_registry, quantizer
from .api_utils import model_compatibility, public_model, system_snapshot
from .jobs import job_manager
from .llama_backend import (
    BackendError,
    choose_backend,
    install_backend,
    installed_backends,
    latest_release,
    server,
)
from .store import get_store
from .utils import human_size, open_path, slugify, truncate

router = APIRouter(prefix="/api")
_HF_CACHE: dict[str, tuple[float, dict]] = {}
_HF_CACHE_TTL = 600


def _resolve_repo(body) -> tuple[str, str | None]:
    repo_id = getattr(body, "repo_id", None) or ""
    url = getattr(body, "url", None) or ""
    filename = getattr(body, "filename", None) or None
    if url:
        parsed = hf.parse_hf_url(url)
        repo_id = parsed["repo_id"]
        filename = filename or parsed.get("filename")
    if not repo_id:
        raise HTTPException(400, "Provide a Hugging Face repo id or URL")
    return repo_id.strip().strip("/"), filename


def _get_info(repo_id: str) -> dict:
    key = repo_id.lower()
    cached = _HF_CACHE.get(key)
    if cached and time.time() - cached[0] < _HF_CACHE_TTL:
        return cached[1]
    try:
        info = hf.get_model_info(repo_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"Could not fetch repository info: {exc}") from exc
    _HF_CACHE[key] = (time.time(), info)
    return info


def _summary(info: dict) -> dict:
    files = []
    for f in info.get("files", []):
        files.append(
            {
                "name": f["name"],
                "size": f.get("size", 0),
                "size_human": human_size(f.get("size", 0)),
                "quant": f.get("quant", ""),
                "gguf": f.get("gguf", False),
            }
        )
    return {
        "repo_id": info["repo_id"],
        "author": info.get("author", ""),
        "format": info.get("format", ""),
        "params": info.get("params", 0),
        "params_human": f"{info.get('params', 0) / 1e9:.2f}B" if info.get("params") else "unknown",
        "weight_bytes": info.get("weight_bytes", 0),
        "weight_human": human_size(info.get("weight_bytes", 0)),
        "files": files[:120],
        "gguf_files": info.get("gguf_files", []),
        "recommended_file": info.get("recommended_file", ""),
        "tags": (info.get("tags") or [])[:20],
        "pipeline_tag": info.get("pipeline_tag", ""),
        "library_name": info.get("library_name", ""),
        "downloads": info.get("downloads", 0),
        "likes": info.get("likes", 0),
        "gated": info.get("gated", False),
        "last_modified": info.get("last_modified", ""),
        "config": info.get("config", {}),
    }


# ---------------------------------------------------------------------- models
class ImportBody(BaseModel):
    path: str
    copy: bool = True
    name: str | None = None


class LoadBody(BaseModel):
    gpu_only: bool | None = None
    context: int | None = None
    threads: int | None = None
    no_mmap: bool | None = None
    allow_cpu: bool = False
    timeout: float | None = None


class RenameBody(BaseModel):
    name: str


@router.get("/models")
async def list_models():
    store = get_store()
    return {"models": [public_model(m) for m in store.list_models()]}


@router.get("/models/{model_id}")
async def get_model(model_id: str):
    model = get_store().get_model(model_id)
    if not model:
        raise HTTPException(404, "Model not found")
    return public_model(model)


@router.get("/models/{model_id}/compatibility")
async def model_compat(
    model_id: str,
    context: int = Query(4096, ge=512, le=131072),
    gpu_only: bool = Query(True),
):
    model = get_store().get_model(model_id)
    if not model:
        raise HTTPException(404, "Model not found")
    return model_compatibility(model, context=context, gpu_only=gpu_only)


@router.post("/models/import")
async def import_model(body: ImportBody):
    path = Path(body.path).expanduser()
    if not path.exists():
        raise HTTPException(400, f"Path not found: {path}")
    job = job_manager.create(
        "import",
        f"Import {path.name}",
        {"path": str(path), "copy": body.copy, "name": body.name or ""},
    )
    return {"job_id": job["id"]}


@router.post("/models/scan")
async def scan_models():
    count = await asyncio.to_thread(model_registry.scan_models_dir)
    return {"registered": count}


@router.post("/models/{model_id}/load")
async def load_model(model_id: str, body: LoadBody):
    model = get_store().get_model(model_id)
    if not model:
        raise HTTPException(404, "Model not found")
    if model["format"] != "gguf":
        raise HTTPException(400, "Only GGUF models can be loaded. Convert this repo first.")
    options = body.model_dump(exclude_none=True)
    try:
        state = await server.load(model, options)
    except BackendError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, f"Model load failed: {exc}") from exc
    return {"ok": True, "backend": state}


@router.post("/models/{model_id}/unload")
async def unload_model(model_id: str):
    state = server.state()
    if state.get("model_id") != model_id:
        raise HTTPException(400, "This model is not the loaded model")
    return {"ok": True, "backend": await server.unload()}


@router.patch("/models/{model_id}")
async def rename_model(model_id: str, body: RenameBody):
    model = get_store().update_model(model_id, name=body.name.strip() or "Model")
    if not model:
        raise HTTPException(404, "Model not found")
    return public_model(model)


@router.delete("/models/{model_id}")
async def delete_model(model_id: str, delete_files: bool = Query(False)):
    model = get_store().get_model(model_id)
    if not model:
        raise HTTPException(404, "Model not found")
    if server.state().get("model_id") == model_id and server.state().get("status") == "loaded":
        await server.unload()
    try:
        result = await asyncio.to_thread(model_registry.delete_model, model_id, delete_files)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **result}


@router.post("/models/{model_id}/reveal")
async def reveal_model(model_id: str):
    model = get_store().get_model(model_id)
    if not model:
        raise HTTPException(404, "Model not found")
    path = Path(model["path"])
    target = path if path.is_dir() else path.parent
    try:
        open_path(target)
    except Exception as exc:
        raise HTTPException(400, f"Could not open folder: {exc}") from exc
    return {"ok": True, "path": str(target)}


@router.post("/models/{model_id}/export")
async def export_model(model_id: str):
    try:
        result = await asyncio.to_thread(model_registry.export_zip, model_id)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **result}


# --------------------------------------------------------------- hugging face
class HFCheckBody(BaseModel):
    repo_id: str | None = None
    url: str | None = None
    filename: str | None = None
    quant: str = "Q4_K_M"
    context: int = 4096
    gpu_only: bool = True


class HFSearchQuery(BaseModel):
    query: str = ""
    gguf_only: bool = False
    limit: int = 24


@router.get("/hf/search")
async def hf_search(
    q: str = Query("", min_length=0),
    gguf: bool = Query(False),
    limit: int = Query(24, ge=1, le=60),
):
    result = await asyncio.to_thread(hf.search_models, q, limit, gguf, "downloads")
    return result


@router.post("/hf/check")
async def hf_check(body: HFCheckBody):
    repo_id, filename = _resolve_repo(body)
    info = await asyncio.to_thread(_get_info, repo_id)
    try:
        verdict = await asyncio.to_thread(
            hf.check_model,
            repo_id,
            filename=filename,
            quant=body.quant,
            context=body.context,
            gpu_only=body.gpu_only,
            info=info,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "model": _summary(info), "check": verdict}


class HFDownloadBody(BaseModel):
    repo_id: str | None = None
    url: str | None = None
    filename: str | None = None
    mode: str = "convert"
    quant: str = "Q4_K_M"
    context: int = 4096
    gpu_only: bool = True
    force: bool = False


@router.post("/hf/download")
async def hf_download(body: HFDownloadBody):
    repo_id, filename = _resolve_repo(body)
    store = get_store()
    info = await asyncio.to_thread(_get_info, repo_id)
    try:
        verdict = await asyncio.to_thread(
            hf.check_model,
            repo_id,
            filename=filename,
            quant=body.quant,
            context=body.context,
            gpu_only=body.gpu_only,
            info=info,
        )
    except Exception as exc:
        verdict = {"level": "unknown", "headline": f"Compatibility check unavailable: {exc}", "can_download": True}
    if verdict.get("level") == "blocked":
        if body.force and store.get_setting("allow_unsafe_download", False):
            pass
        else:
            raise HTTPException(
                409,
                detail={
                    "error": verdict.get("headline", "Model is too large for this machine"),
                    "check": verdict,
                    "hint": "Choose a smaller quant/model, or enable unsafe downloads in Settings.",
                },
            )
    if body.mode == "full" and info["format"] == "repo":
        total_repo = sum(f.get("size", 0) for f in info.get("files", []))
        if total_repo > 0 and total_repo > verdict.get("disk_free_gb", 0) * 1024**3:
            raise HTTPException(409, detail={"error": "Not enough disk space for a full clone", "check": verdict})
    title = f"Download {repo_id}"
    if info["format"] == "gguf":
        title += f" ({filename or info.get('recommended_file') or 'GGUF'})"
    job = job_manager.create(
        "download",
        title,
        {
            "repo_id": repo_id,
            "filename": filename,
            "mode": body.mode,
            "quant": body.quant,
            "context": body.context,
        },
    )
    return {"ok": True, "job_id": job["id"], "check": verdict}


@router.post("/hf/info")
async def hf_info(body: HFCheckBody):
    repo_id, _ = _resolve_repo(body)
    info = await asyncio.to_thread(_get_info, repo_id)
    return {"ok": True, "model": _summary(info)}


# ------------------------------------------------------------------ quantization
class QuantizeBody(BaseModel):
    source_model_id: str | None = None
    repo_id: str | None = None
    quant: str = "Q3_K_M"
    out_name: str | None = None
    imatrix_mode: str = "none"  # none | generate | existing
    imatrix_path: str | None = None
    corpus_path: str | None = None
    imatrix_chunks: int = 100
    keep_intermediate: bool | None = None
    outtype: str = "f16"


class QuantEstimateBody(BaseModel):
    source_model_id: str | None = None
    repo_id: str | None = None
    quant: str = "Q3_K_M"


@router.get("/quantize/options")
async def quantize_options():
    return {"ok": True, **await asyncio.to_thread(quantizer.quant_options)}


@router.post("/quantize/estimate")
async def quantize_estimate(body: QuantEstimateBody):
    model = None
    if body.source_model_id:
        model = get_store().get_model(body.source_model_id)
    if not model and body.repo_id:
        info = await asyncio.to_thread(_get_info, body.repo_id)
        model = {
            "format": "repo",
            "params": info.get("params", 0),
            "size_bytes": info.get("weight_bytes", 0),
            "manifest": {"config": info.get("config", {})},
        }
    if not model:
        raise HTTPException(404, "Source model not found")
    estimate = quantizer.estimate_pipeline(model, body.quant)
    return {"ok": True, "estimate": estimate}


@router.post("/quantize")
async def start_quantize(body: QuantizeBody):
    store = get_store()
    quant = body.quant.strip().upper()
    if not re.match(r"^[A-Z0-9_]+$", quant):
        raise HTTPException(400, "Quant type must contain only A-Z, 0-9 and _")
    if body.imatrix_mode not in {"none", "generate", "existing"}:
        raise HTTPException(400, "Invalid imatrix mode")
    if body.imatrix_mode == "existing" and not body.imatrix_path:
        raise HTTPException(400, "Provide an imatrix file")
    if body.imatrix_path and not Path(body.imatrix_path).exists():
        raise HTTPException(400, f"Imatrix file not found: {body.imatrix_path}")
    if body.corpus_path and not Path(body.corpus_path).exists():
        raise HTTPException(400, f"Corpus file not found: {body.corpus_path}")
    if body.outtype not in {"f16", "bf16", "f32"}:
        raise HTTPException(400, "outtype must be f16, bf16 or f32")

    source = None
    if body.source_model_id:
        source = store.get_model(body.source_model_id)
        if not source:
            raise HTTPException(404, "Source model not found")
        if source["format"] == "gguf" and not Path(source["path"]).exists():
            raise HTTPException(400, "Source GGUF file is missing")
        if source["format"] == "repo" and not Path(source["path"]).is_dir():
            raise HTTPException(400, "Source model folder is missing")
    elif body.repo_id:
        body.repo_id = body.repo_id.strip().strip("/")
    else:
        raise HTTPException(400, "Choose a downloaded model or a Hugging Face repo")

    if source:
        estimate = quantizer.estimate_pipeline(source, quant)
        if not estimate["ok"]:
            raise HTTPException(
                400,
                f"Not enough disk space: need about {estimate['disk_needed_human']}, "
                f"free {human_size(estimate['disk_free_bytes'])}",
            )
    title = f"Quantize {source['name'] if source else body.repo_id} → {quant}"
    payload = {
        "source_model_id": source["id"] if source else None,
        "repo_id": body.repo_id if not source else None,
        "quant": quant,
        "out_name": body.out_name or "",
        "imatrix_mode": body.imatrix_mode,
        "imatrix_path": body.imatrix_path or "",
        "corpus_path": body.corpus_path or "",
        "imatrix_chunks": body.imatrix_chunks,
        "keep_intermediate": body.keep_intermediate,
        "outtype": body.outtype,
    }
    job = job_manager.create("quantize", title, payload)
    return {"ok": True, "job_id": job["id"]}


@router.post("/quantize/upload")
async def upload_quant_file(kind: str = Query("corpus"), file: UploadFile = File(...)):
    if kind not in {"corpus", "imatrix"}:
        raise HTTPException(400, "kind must be corpus or imatrix")
    uploads = config.DATA_DIR / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    name = slugify(Path(file.filename or "upload.txt").stem) + Path(file.filename or ".txt").suffix
    dest = uploads / f"{kind}-{int(time.time())}-{name}"
    with dest.open("wb") as fh:
        while True:
            chunk = await file.read(4 * 1024 * 1024)
            if not chunk:
                break
            fh.write(chunk)
    return {"ok": True, "path": str(dest), "name": dest.name, "size": dest.stat().st_size}


# ----------------------------------------------------------------------- backend
class BackendInstallBody(BaseModel):
    variant: str = "cpu"


@router.get("/backend/status")
async def backend_status():
    try:
        release = await asyncio.to_thread(latest_release)
        tag = release.get("tag", "")
    except Exception as exc:
        tag = f"unavailable: {exc}"
    return {
        "ok": True,
        "state": server.state(),
        "installed": installed_backends(),
        "choice": choose_backend(),
        "release": tag,
        "quantize": str(quantizer.quantize_path()) if quantizer.quantize_path() else "",
        "toolchain": quantizer.toolchain_status(),
        "logs": server.logs[-200:],
    }


@router.get("/backend/logs")
async def backend_logs(limit: int = Query(200, ge=1, le=800)):
    return {"logs": server.logs[-limit:], "state": server.state()}


@router.post("/backend/install")
async def backend_install(body: BackendInstallBody):
    if body.variant not in {"cpu", "vulkan", "cuda"}:
        raise HTTPException(400, "variant must be cpu, vulkan or cuda")
    job = job_manager.create(
        "backend_install", f"Install llama.cpp {body.variant} backend", {"variant": body.variant}
    )
    return {"ok": True, "job_id": job["id"]}


@router.post("/backend/unload")
async def backend_unload():
    return {"ok": True, "state": await server.unload()}
