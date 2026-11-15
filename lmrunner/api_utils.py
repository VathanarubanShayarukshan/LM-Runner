"""Shared API helpers."""
from __future__ import annotations

from pathlib import Path

from . import config, engine, hardware
from .llama_backend import installed_backends, server
from .store import get_store
from .utils import human_size

SENSITIVE_KEYS = {"api_key", "hf_token", "web_search_api_key"}


def params_human(params: int) -> str:
    if not params:
        return "—"
    if params >= 1e12:
        return f"{params / 1e12:.1f}T"
    if params >= 1e9:
        return f"{params / 1e9:.2f}B".rstrip("0").rstrip(".")
    return f"{params / 1e6:.0f}M"


def mask(value: str) -> str:
    value = str(value or "")
    if not value:
        return ""
    if len(value) <= 8:
        return "••••••••"
    return value[:2] + "••••" + value[-4:]


def public_settings(settings: dict) -> dict:
    data = dict(settings)
    for key in SENSITIVE_KEYS:
        if data.get(key):
            data[key] = mask(data[key])
    providers = []
    for provider in data.get("providers") or []:
        item = dict(provider)
        if item.get("api_key"):
            item["api_key"] = mask(item["api_key"])
        providers.append(item)
    data["providers"] = providers
    return data


def public_model(model: dict, loaded: dict | None = None) -> dict:
    loaded = loaded or server.state()
    data = {k: v for k, v in model.items() if k not in {"manifest"}}
    manifest = model.get("manifest") or {}
    data["size_human"] = human_size(model.get("size_bytes"))
    data["params_human"] = params_human(int(model.get("params") or 0))
    data["loaded"] = bool(
        loaded.get("status") == "loaded" and loaded.get("model_id") == model.get("id")
    )
    data["chat_ready"] = model.get("format") == "gguf" and Path(model.get("path", "")).exists()
    data["manifest_summary"] = {
        "base_model": manifest.get("base_model", ""),
        "imatrix": manifest.get("imatrix", False),
        "mmproj": manifest.get("mmproj", ""),
        "gguf": manifest.get("gguf", {}),
        "imported_from": manifest.get("imported_from", ""),
    }
    data["exists"] = Path(model.get("path", "")).exists()
    return data


def model_compatibility(model: dict, context: int = 4096, gpu_only: bool = True) -> dict:
    manifest = model.get("manifest") or {}
    gguf = manifest.get("gguf") or {}
    layers = int(gguf.get("block_count") or 0)
    kv_heads = int(gguf.get("head_count_kv") or 0)
    head_dim = 0
    if gguf.get("embedding_length") and gguf.get("head_count"):
        head_dim = int(gguf["embedding_length"]) // max(1, int(gguf["head_count"]))
    return hardware.estimate(
        params=int(model.get("params") or 0),
        quant=model.get("quant") or "Q4_K_M",
        context=context,
        layers=layers,
        kv_heads=kv_heads,
        head_dim=head_dim,
        model_bytes=int(model.get("size_bytes") or 0),
        gpu_only=gpu_only,
        hw=hardware.detect(),
    )


def system_snapshot() -> dict:
    store = get_store()
    settings = store.get_settings()
    hw = hardware.detect()
    state = server.state()
    backends = installed_backends()
    return {
        "version": config.VERSION,
        "app": config.APP_NAME,
        "home": str(config.HOME_DIR),
        "models_dir": str(config.MODELS_DIR),
        "data_dir": str(config.DATA_DIR),
        "workspace_dir": str(config.WORKSPACE_DIR),
        "hardware": hw,
        "loaded": state,
        "backends": backends,
        "backend_choice": state.get("backend") or "",
        "stats": store.stats(),
        "settings": public_settings(settings),
        "capabilities": {
            "gpu": hw["vram_total_bytes"] > 0,
            "gpu_backend_installed": any(b["variant"] in {"vulkan", "cuda", "rocm", "metal"} for b in backends),
            "cpu_backend_installed": any(b["variant"] == "cpu" for b in backends),
        },
    }


def normalize_model_ref(ref: str) -> str:
    ref = (ref or "").strip()
    if not ref:
        return ""
    if ref.startswith(("local:", "ext:")):
        return ref
    store = get_store()
    model = store.get_model(ref)
    if model:
        return f"local:{model['id']}"
    kind, provider_id, model_name = engine.parse_model_ref(ref)
    if kind == "external":
        return ref
    return f"local:{ref}"


def validate_model_ref(ref: str) -> str:
    ref = normalize_model_ref(ref)
    if not ref:
        raise ValueError("Choose a model")
    kind, target, model_name = engine.parse_model_ref(ref)
    if kind == "local":
        model = get_store().get_model(target)
        if not model:
            raise ValueError("Local model not found")
        if model["format"] != "gguf":
            raise ValueError("A Hugging Face repo must be converted to GGUF before chatting")
        if not Path(model["path"]).exists():
            raise ValueError("Model file is missing from disk")
    else:
        provider = engine.get_provider(target)
        if not provider:
            raise ValueError("External provider not found")
        if not model_name:
            raise ValueError("External model name is missing")
    return ref


def merge_provider_secrets(new_providers: list, old_providers: list) -> list:
    old = {p.get("id"): p for p in old_providers if p.get("id")}
    merged = []
    for provider in new_providers or []:
        item = dict(provider)
        if "••" in str(item.get("api_key", "")):
            item["api_key"] = (old.get(item.get("id")) or {}).get("api_key", "")
        merged.append(item)
    return merged
