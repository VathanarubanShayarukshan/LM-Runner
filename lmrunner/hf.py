"""Hugging Face search, metadata, compatibility checks and resumable downloads."""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx

from . import config
from .gguf import quant_from_filename
from .hardware import estimate, estimate_hf, detect
from .store import get_store
from .utils import human_size, repo_slug, truncate

API = "https://huggingface.co/api"
BASE = "https://huggingface.co"

QUANT_BPW = {
    "IQ1_S": 1.56,
    "IQ1_M": 1.75,
    "IQ2_XXS": 2.06,
    "IQ2_XS": 2.31,
    "IQ2_S": 2.5,
    "IQ2_M": 2.7,
    "Q2_K": 2.63,
    "Q2_K_S": 2.63,
    "IQ3_XXS": 3.06,
    "IQ3_XS": 3.3,
    "IQ3_S": 3.44,
    "IQ3_M": 3.66,
    "Q3_K_S": 3.0,
    "Q3_K_M": 3.35,
    "Q3_K_L": 3.6,
    "IQ4_XS": 4.25,
    "IQ4_NL": 4.5,
    "Q4_0": 4.55,
    "Q4_1": 5.0,
    "Q4_K_S": 4.3,
    "Q4_K_M": 4.85,
    "Q5_0": 5.54,
    "Q5_1": 6.0,
    "Q5_K_S": 5.2,
    "Q5_K_M": 5.67,
    "Q6_K": 6.56,
    "Q8_0": 8.5,
    "F16": 16.0,
    "BF16": 16.0,
    "F32": 32.0,
}

RECOMMENDED_GGUF_ORDER = [
    "Q4_K_M",
    "Q4_K_S",
    "IQ4_XS",
    "Q4_0",
    "Q5_K_M",
    "Q5_K_S",
    "Q6_K",
    "Q8_0",
    "Q3_K_M",
    "Q3_K_S",
    "Q2_K",
]

WEIGHT_EXTENSIONS = (".safetensors", ".bin", ".pt", ".pth")
CONFIG_FILES = (
    "config.json",
    "generation_config.json",
    "tokenizer_config.json",
    "tokenizer.json",
    "special_tokens_map.json",
    "added_tokens.json",
    "vocab.json",
    "merges.txt",
    "vocab.txt",
    "chat_template.jinja",
    "chat_template.json",
    "preprocessor_config.json",
    "processor_config.json",
)


def _token() -> str:
    return str(get_store().get_setting("hf_token", "") or "")


def _headers() -> dict:
    headers = {"User-Agent": "LM-Runner/0.1", "Accept": "application/json"}
    token = _token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _client(timeout: float = 30) -> httpx.Client:
    return httpx.Client(timeout=timeout, follow_redirects=True, headers=_headers())


def search_models(query: str, limit: int = 24, gguf_only: bool = False, sort: str = "downloads") -> dict:
    params = {
        "search": query,
        "limit": str(max(1, min(60, limit))),
        "sort": sort or "downloads",
        "direction": "-1",
        "full": "false",
    }
    if gguf_only:
        params["filter"] = "gguf"
    try:
        with _client() as client:
            resp = client.get(f"{API}/models", params=params)
            resp.raise_for_status()
            items = resp.json()
    except Exception as exc:
        return {"ok": False, "error": str(exc), "models": []}
    models = []
    for item in items or []:
        tags = item.get("tags") or []
        models.append(
            {
                "id": item.get("id") or item.get("modelId") or "",
                "author": item.get("author") or "",
                "downloads": item.get("downloads") or 0,
                "likes": item.get("likes") or 0,
                "pipeline_tag": item.get("pipeline_tag") or "",
                "tags": tags[:12],
                "last_modified": item.get("lastModified") or "",
                "gated": bool(item.get("gated")),
                "private": bool(item.get("private")),
                "gguf": "gguf" in tags or "GGUF" in tags,
            }
        )
    return {"ok": True, "query": query, "models": models, "count": len(models)}


def get_model_info(repo_id: str) -> dict:
    repo_id = repo_id.strip().strip("/")
    if not repo_id or "/" not in repo_id:
        raise ValueError("Use a full Hugging Face repo id like `Qwen/Qwen2.5-0.5B-Instruct-GGUF`")
    try:
        with _client(timeout=40) as client:
            resp = client.get(f"{API}/models/{repo_id}", params={"blobs": "true"})
            if resp.status_code == 401:
                raise ValueError("This repository is gated or private. Add a Hugging Face token in Settings.")
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise ValueError(f"Repository not found: {repo_id}") from exc
        raise
    siblings = data.get("siblings") or []
    files = []
    for sibling in siblings:
        name = sibling.get("rfilename") or ""
        if not name:
            continue
        size = int(sibling.get("size") or (sibling.get("lfs") or {}).get("size") or 0)
        files.append(
            {
                "name": name,
                "size": size,
                "quant": quant_from_filename(name) if name.lower().endswith(".gguf") else "",
                "gguf": name.lower().endswith(".gguf"),
            }
        )
    safetensors = data.get("safetensors") or {}
    params = int(safetensors.get("total") or 0)
    weight_bytes = sum(f["size"] for f in files if f["name"].lower().endswith(WEIGHT_EXTENSIONS))
    if not weight_bytes:
        weight_bytes = sum(f["size"] for f in files if f["name"].lower().endswith(".safetensors"))
    gguf_files = [f for f in files if f["gguf"]]
    is_gguf = bool(gguf_files)
    if not params and weight_bytes:
        params = int(weight_bytes / 2)
    config_data = {}
    try:
        with _client(timeout=20) as client:
            cfg = client.get(f"{BASE}/{repo_id}/resolve/main/config.json")
            if cfg.status_code == 200:
                config_data = cfg.json()
    except Exception:
        config_data = {}

    info = {
        "ok": True,
        "repo_id": data.get("id") or repo_id,
        "author": data.get("author") or repo_id.split("/")[0],
        "sha": data.get("sha") or "",
        "last_modified": data.get("lastModified") or "",
        "downloads": data.get("downloads") or 0,
        "likes": data.get("likes") or 0,
        "tags": data.get("tags") or [],
        "pipeline_tag": data.get("pipeline_tag") or "",
        "library_name": data.get("library_name") or "",
        "gated": bool(data.get("gated")),
        "private": bool(data.get("private")),
        "files": files,
        "gguf_files": sorted(gguf_files, key=lambda f: f["size"]),
        "format": "gguf" if is_gguf else "repo",
        "params": params,
        "weight_bytes": weight_bytes,
        "config": config_data,
        "unquantized": not is_gguf,
        "has_safetensors": any(f["name"].endswith(".safetensors") for f in files),
    }
    if is_gguf:
        recommended = recommend_gguf(info)
        info["recommended_file"] = recommended["name"] if recommended else ""
        if recommended:
            info["params"] = info["params"] or int(
                recommended["size"] * 8 / QUANT_BPW.get(recommended["quant"], 4.85)
            )
    return info


def recommend_gguf(info: dict) -> dict | None:
    files = [f for f in info.get("gguf_files", []) if f.get("size", 0) > 0]
    if not files:
        return None
    # Ignore projector files and tiny metadata files, prefer standalone first shards.
    candidates = [
        f
        for f in files
        if "mmproj" not in f["name"].lower()
        and "projector" not in f["name"].lower()
        and not re.search(r"-\d{5}-of-\d{5}\.gguf$", f["name"], re.I)
    ]
    if not candidates:
        candidates = files
    for quant in RECOMMENDED_GGUF_ORDER:
        matches = [f for f in candidates if f.get("quant") == quant]
        if matches:
            return min(matches, key=lambda f: f["size"])
    return min(candidates, key=lambda f: abs(f["size"] - 4.5e9))


def split_group(info: dict, filename: str) -> list[dict]:
    files = info.get("files", [])
    match = re.match(r"^(.*)-\d{5}-of-(\d{5})\.gguf$", filename, re.I)
    if not match:
        return [f for f in files if f["name"] == filename] or [
            {"name": filename, "size": 0, "quant": quant_from_filename(filename), "gguf": True}
        ]
    prefix, count = match.group(1), int(match.group(2))
    pattern = re.compile(rf"^{re.escape(prefix)}-\d{{5}}-of-\d{{5}}\.gguf$", re.I)
    group = [f for f in files if pattern.match(f["name"])]
    group.sort(key=lambda f: f["name"])
    if len(group) != count:
        shards = [
            {
                "name": f"{prefix}-{idx:05d}-of-{count:05d}.gguf",
                "size": 0,
                "quant": quant_from_filename(filename),
                "gguf": True,
            }
            for idx in range(1, count + 1)
        ]
        return shards
    return group


def selected_files(info: dict, filename: str | None, quant: str | None) -> list[dict]:
    if info["format"] == "gguf":
        name = filename
        if not name:
            recommended = recommend_gguf(info)
            if not recommended:
                raise ValueError("No GGUF file found in this repository")
            name = recommended["name"]
        return split_group(info, name)
    if filename:
        match = [f for f in info["files"] if f["name"] == filename]
        if match:
            return match
    return []


def check_model(
    repo_id: str,
    *,
    filename: str | None = None,
    quant: str = "Q4_K_M",
    context: int = 4096,
    gpu_only: bool = True,
    info: dict | None = None,
) -> dict:
    """One hardware estimate for either a GGUF file or a raw safetensors repo."""
    info = info or get_model_info(repo_id)
    hw = detect()
    config_data = info.get("config") or {}
    model_bytes = 0
    file_names: list[str] = []
    if info["format"] == "gguf":
        files = selected_files(info, filename, quant)
        model_bytes = sum(int(f.get("size") or 0) for f in files)
        file_names = [f["name"] for f in files]
        if files:
            file_quant = (files[0].get("quant") or quant_from_filename(files[0]["name"]) or quant).upper()
        else:
            file_quant = quant.upper()
        bpw = QUANT_BPW.get(file_quant, 4.85)
        download_bytes = model_bytes
        disk_needed = int(model_bytes * 1.05) if model_bytes else None
    else:
        file_quant = quant.upper()
        bpw = QUANT_BPW.get(file_quant, 4.85)
        download_bytes = int(info.get("weight_bytes") or 0)
        disk_needed = int(download_bytes * 1.1) if download_bytes else None

    params = int(info.get("params") or 0)
    if not params and model_bytes and bpw:
        params = int(model_bytes * 8 / bpw)

    model_context = int(
        config_data.get("max_position_embeddings")
        or config_data.get("max_sequence_length")
        or config_data.get("n_positions")
        or 0
    )
    effective_context = min(context, model_context) if model_context else context
    layers = int(config_data.get("num_hidden_layers") or config_data.get("num_layers") or config_data.get("n_layer") or 0)
    heads = int(config_data.get("num_attention_heads") or config_data.get("n_head") or 0)
    kv_heads = int(
        config_data.get("num_key_value_heads")
        or config_data.get("n_head_kv")
        or heads
        or 0
    )
    hidden = int(config_data.get("hidden_size") or config_data.get("n_embd") or 0)
    head_dim = int(config_data.get("head_dim") or (hidden // heads if heads and hidden else 0))

    verdict = estimate(
        params=params,
        quant=file_quant,
        bpw=bpw,
        context=effective_context,
        layers=layers,
        kv_heads=kv_heads,
        head_dim=head_dim,
        model_bytes=model_bytes,
        gpu_only=gpu_only,
        disk_needed=disk_needed,
        hw=hw,
    )
    verdict.update(
        {
            "repo_id": info["repo_id"],
            "format": info["format"],
            "filename": file_names[0] if file_names else filename or "",
            "files": file_names,
            "quant": file_quant,
            "params": params,
            "params_human": _params_human(params),
            "download_bytes": download_bytes,
            "download_human": human_size(download_bytes),
            "disk_needed_gb": round(disk_needed / 1024**3, 2) if disk_needed else 0,
            "gated": info.get("gated", False),
            "context": effective_context,
        }
    )
    return verdict


def _params_human(params: int) -> str:
    if not params:
        return "unknown"
    if params >= 1e12:
        return f"{params / 1e12:.1f}T"
    if params >= 1e9:
        return f"{params / 1e9:.1f}B"
    return f"{params / 1e6:.0f}M"


def choose_repo_files(info: dict, mode: str = "convert") -> list[dict]:
    files = info.get("files", [])
    if mode == "full":
        return [
            f
            for f in files
            if f["name"] not in {".gitattributes", ".gitignore"}
            and not f["name"].startswith(".")
            and not f["name"].lower().endswith(".gguf")
        ]
    chosen = []
    for f in files:
        name = f["name"]
        lower = name.lower()
        if "/" in name and not lower.startswith(("onnx/", "original/")):
            continue
        if lower.endswith(".safetensors") or lower.endswith(".safetensors.index.json"):
            chosen.append(f)
        elif name in CONFIG_FILES or re.match(r"^(tokenizer|vocab|merges|special_tokens|added_tokens)", name, re.I):
            chosen.append(f)
        elif lower.endswith((".model", ".tiktoken")):
            chosen.append(f)
        elif lower.endswith(".json") and f.get("size", 0) < 2_000_000:
            chosen.append(f)
        elif lower.endswith((".py", ".jinja")) and f.get("size", 0) < 2_000_000:
            chosen.append(f)
    # Never download .bin duplicates when safetensors exist.
    if any(f["name"].endswith(".safetensors") for f in chosen):
        chosen = [f for f in chosen if not f["name"].endswith(".bin")]
    return chosen


def parse_hf_url(value: str) -> dict:
    raw = (value or "").strip()
    if not raw:
        raise ValueError("Enter a Hugging Face URL or repo id")
    if "huggingface.co" not in raw and "/" not in raw:
        raise ValueError("Expected a URL or `org/repo` id")
    if "huggingface.co" in raw:
        if not raw.startswith("http"):
            raw = "https://" + raw
        parsed = urlparse(raw)
        parts = [p for p in parsed.path.split("/") if p]
    else:
        parts = [p for p in raw.split("/") if p]
    parts = [p for p in parts if p not in {"tree", "blob", "main", "resolve", "models", "datasets", "spaces"}]
    if len(parts) < 2:
        raise ValueError("URL does not contain a repository id")
    repo_id = f"{parts[0]}/{parts[1]}"
    filename = None
    if len(parts) >= 3 and parts[-1].lower().endswith(".gguf"):
        filename = parts[-1]
    return {"repo_id": repo_id, "filename": filename}


def download_files(
    info: dict,
    files: list[dict],
    dest: Path,
    on_progress=None,
    cancel: threading.Event | None = None,
) -> dict:
    dest.mkdir(parents=True, exist_ok=True)
    total = sum(int(f.get("size") or 0) for f in files)
    done_before = 0
    headers = _headers()
    downloaded = []
    started = time.time()
    with httpx.Client(timeout=None, follow_redirects=True, headers=headers) as client:
        for file in files:
            if cancel is not None and cancel.is_set():
                raise RuntimeError("Download canceled")
            name = file["name"]
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            expected = int(file.get("size") or 0)
            if target.exists() and expected and target.stat().st_size == expected:
                downloaded.append({"name": name, "path": str(target), "size": expected, "skipped": True})
                continue
            part = target.with_suffix(target.suffix + ".part")
            offset = part.stat().st_size if part.exists() else 0
            if expected and offset > expected:
                offset = 0
                part.unlink(missing_ok=True)
            req_headers = {"Range": f"bytes={offset}-"} if offset else {}
            url = f"{BASE}/{info['repo_id']}/resolve/main/{quote(name, safe='/')}?download=true"
            try:
                with client.stream("GET", url, headers=req_headers) as resp:
                    if resp.status_code == 401:
                        raise RuntimeError(
                            "Access denied. This repo may be gated; add a Hugging Face token in Settings."
                        )
                    if resp.status_code == 416:
                        if expected and part.exists() and part.stat().st_size == expected:
                            part.replace(target)
                            downloaded.append({"name": name, "path": str(target), "size": expected})
                            continue
                        raise RuntimeError(f"Range request failed for {name}")
                    resp.raise_for_status()
                    mode = "ab" if offset and resp.status_code == 206 else "wb"
                    if mode == "wb":
                        offset = 0
                    with part.open(mode) as fh:
                        current = offset
                        last_emit = 0.0
                        for chunk in resp.iter_bytes(1024 * 1024):
                            if cancel is not None and cancel.is_set():
                                raise RuntimeError("Download canceled")
                            fh.write(chunk)
                            current += len(chunk)
                            now = time.time()
                            if on_progress and now - last_emit > 0.35:
                                last_emit = now
                                total_done = done_before + current
                                speed = total_done / max(0.5, now - started)
                                on_progress(
                                    total_done,
                                    total,
                                    name,
                                    current,
                                    expected,
                                    speed,
                                )
                    if expected and part.stat().st_size != expected:
                        raise RuntimeError(
                            f"Incomplete file {name}: {part.stat().st_size} of {expected} bytes"
                        )
                    part.replace(target)
                    downloaded.append({"name": name, "path": str(target), "size": target.stat().st_size})
                    done_before += target.stat().st_size
                    if on_progress:
                        on_progress(done_before, total, name, done_before, total, 0)
            except Exception:
                raise
    return {
        "dest": str(dest),
        "files": downloaded,
        "total_bytes": sum(f["size"] for f in downloaded),
        "elapsed": round(time.time() - started, 1),
    }


def download_repo(
    repo_id: str,
    *,
    filename: str | None = None,
    mode: str = "convert",
    on_progress=None,
    cancel: threading.Event | None = None,
) -> dict:
    info = get_model_info(repo_id)
    if info["format"] == "gguf":
        files = selected_files(info, filename, None)
        dest = config.MODELS_DIR / "gguf" / repo_slug(info["repo_id"])
        result = download_files(info, files, dest, on_progress=on_progress, cancel=cancel)
        result["kind"] = "gguf"
        result["info"] = info
        result["main_file"] = str(dest / files[0]["name"]) if files else ""
        result["total_bytes"] = sum(f.get("size", 0) for f in files)
        return result
    files = choose_repo_files(info, mode)
    if not files:
        # Fall back to every non-gguf file for unusual repositories.
        files = [f for f in info["files"] if not f["name"].lower().endswith(".gguf")]
    dest = config.MODELS_DIR / "repos" / repo_slug(info["repo_id"])
    result = download_files(info, files, dest, on_progress=on_progress, cancel=cancel)
    result["kind"] = "repo"
    result["info"] = info
    result["main_file"] = str(dest)
    result["repo_dir"] = str(dest)
    return result
