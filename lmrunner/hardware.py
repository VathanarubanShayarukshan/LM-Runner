"""Hardware detection and model compatibility estimation."""
from __future__ import annotations

import math
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import psutil

from . import config

_CACHE: dict = {"at": 0.0, "value": None}
_CACHE_TTL = 30.0


def _run(cmd: list[str], timeout: float = 10) -> str:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
        return (proc.stdout or "") + (proc.stderr or "")
    except Exception:
        return ""


def _cpu_name() -> str:
    if sys.platform == "win32":
        try:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            )
            value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            return str(value).strip()
        except Exception:
            pass
    name = platform.processor() or platform.machine()
    if sys.platform == "linux":
        try:
            for line in Path("/proc/cpuinfo").read_text(errors="ignore").splitlines():
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
        except Exception:
            pass
    return name or "CPU"


def _nvidia_gpus() -> list[dict]:
    out = _run(
        [
            "nvidia-smi",
            "--query-gpu=name,memory.total,memory.free,driver_version,compute_cap",
            "--format=csv,noheader,nounits",
        ]
    )
    gpus = []
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        try:
            total = float(parts[1])
            free = float(parts[2])
        except ValueError:
            continue
        gpus.append(
            {
                "name": parts[0],
                "vendor": "NVIDIA",
                "vram_bytes": int(total * 1024 * 1024),
                "vram_free_bytes": int(free * 1024 * 1024),
                "driver": parts[3],
                "compute": parts[4] if len(parts) > 4 else "",
            }
        )
    return gpus


def _windows_video_controllers() -> list[dict]:
    if sys.platform != "win32":
        return []
    script = (
        "Get-CimInstance Win32_VideoController | "
        "Select-Object Name,AdapterRAM,DriverVersion | ConvertTo-Json -Compress"
    )
    out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=15)
    import json

    try:
        data = json.loads(out.strip() or "[]")
    except Exception:
        return []
    if isinstance(data, dict):
        data = [data]
    gpus = []
    for item in data:
        name = str(item.get("Name") or "GPU")
        ram = int(item.get("AdapterRAM") or 0)
        # AdapterRAM is capped at 4 GB and often wrong; skip generic values.
        if ram <= 0 or ram >= 4 * 1024**3:
            continue
        if "Microsoft Basic" in name:
            continue
        gpus.append(
            {
                "name": name,
                "vendor": "AMD" if "Radeon" in name else ("Intel" if "Intel" in name else "GPU"),
                "vram_bytes": ram,
                "vram_free_bytes": ram,
                "driver": str(item.get("DriverVersion") or ""),
                "compute": "",
            }
        )
    return gpus


def detect(refresh: bool = False) -> dict:
    now = time.time()
    if not refresh and _CACHE["value"] and now - _CACHE["at"] < _CACHE_TTL:
        return _CACHE["value"]

    vm = psutil.virtual_memory()
    gpus = _nvidia_gpus()
    if not gpus:
        gpus = _windows_video_controllers()
    disk = shutil.disk_usage(config.MODELS_DIR)
    backend_dir = config.BIN_DIR
    installed_variants = []
    if backend_dir.exists():
        for child in backend_dir.iterdir():
            if child.is_dir() and any(child.rglob("llama-server*")):
                installed_variants.append(child.name)

    value = {
        "platform": platform.platform(),
        "os": sys.platform,
        "arch": platform.machine(),
        "cpu": _cpu_name(),
        "cpu_physical_cores": psutil.cpu_count(logical=False) or 1,
        "cpu_logical_cores": psutil.cpu_count(logical=True) or 1,
        "ram_total_bytes": int(vm.total),
        "ram_available_bytes": int(vm.available),
        "ram_total_gb": round(vm.total / 1024**3, 1),
        "ram_available_gb": round(vm.available / 1024**3, 1),
        "gpus": gpus,
        "vram_total_bytes": sum(g["vram_bytes"] for g in gpus),
        "vram_free_bytes": sum(g["vram_free_bytes"] for g in gpus),
        "vram_total_gb": round(sum(g["vram_bytes"] for g in gpus) / 1024**3, 1),
        "vram_free_gb": round(sum(g["vram_free_bytes"] for g in gpus) / 1024**3, 1),
        "disk_total_bytes": int(disk.total),
        "disk_free_bytes": int(disk.free),
        "disk_free_gb": round(disk.free / 1024**3, 1),
        "installed_backends": installed_variants,
        "python": sys.version.split()[0],
        "checked_at": time.time(),
    }
    if gpus:
        value["gpu"] = gpus[0]["name"]
        value["recommended_backend"] = "vulkan" if sys.platform == "win32" else "cpu"
    else:
        value["gpu"] = ""
        value["recommended_backend"] = "cpu"
    _CACHE.update({"at": now, "value": value})
    return value


def _kv_cache_gb(layers: int, kv_heads: int, head_dim: int, context: int) -> float:
    if not layers or not context:
        return 0.0
    if not kv_heads or not head_dim:
        return 0.0
    # K and V, f16, plus ~10% allocator overhead.
    return (2 * layers * kv_heads * head_dim * context * 2 * 1.1) / 1024**3


def _fallback_kv_gb(params: int, context: int) -> float:
    if not params:
        return 0.0
    return max(0.05, params * 0.035 / 1e9 * (context / 4096))


def estimate(
    *,
    params: int = 0,
    quant: str = "Q4_K_M",
    bpw: float = 4.85,
    context: int = 4096,
    layers: int = 0,
    kv_heads: int = 0,
    head_dim: int = 0,
    model_bytes: int = 0,
    gpu_only: bool = True,
    disk_needed: int | None = None,
    hw: dict | None = None,
) -> dict:
    hw = hw or detect()
    ram_total = hw["ram_total_bytes"]
    vram_total = hw["vram_total_bytes"]
    disk_free = hw["disk_free_bytes"]

    weights_gb = (model_bytes / 1024**3) if model_bytes else (params * bpw / 8 / 1e9)
    weights_gb = max(0.0, weights_gb)
    kv_gb = _kv_cache_gb(layers, kv_heads, head_dim, context)
    if kv_gb <= 0:
        kv_gb = _fallback_kv_gb(params, context)
    overhead_gb = 0.55 + min(0.9, 0.00012 * max(0, context - 2048))
    required_gb = weights_gb + kv_gb + overhead_gb

    vram_avail = max(0.0, vram_total / 1024**3 - 0.45)
    ram_avail = max(0.0, ram_total / 1024**3 * 0.72)
    combined_avail = vram_avail + ram_avail

    need_disk = int(disk_needed if disk_needed is not None else model_bytes * 1.15)
    reasons: list[str] = []
    suggestions: list[str] = []
    recommended_quant = quant

    if weights_gb <= 0:
        level = "unknown"
        headline = "Size unknown — check after download"
        reasons.append("The model size could not be determined from metadata.")
    elif need_disk > disk_free:
        level = "blocked"
        headline = "Not enough disk space"
        reasons.append(
            f"Needs about {need_disk / 1024**3:.1f} GB free, only {disk_free / 1024**3:.1f} GB available."
        )
    elif required_gb <= vram_avail:
        level = "excellent"
        headline = "Fits fully in VRAM — fast"
        reasons.append(
            f"Weights + context need ~{required_gb:.1f} GB of {vram_avail:.1f} GB usable VRAM."
        )
    elif required_gb <= combined_avail:
        # Includes the GPU-only preference: a request that only fits with
        # CPU/RAM offload runs, but we say clearly that it will be slower
        # instead of blocking the model like LM Studio's "medium" rating.
        level = "slow"
        if gpu_only:
            headline = "Runs with partial CPU offload — GPU-only cannot fit this model"
            reasons.append(
                f"GPU-only mode has {vram_avail:.1f} GB usable VRAM, but this model needs ~{required_gb:.1f} GB. "
                f"It still runs using {ram_avail:.1f} GB of system RAM, just slower."
            )
            suggestions.append(
                "Keep GPU-only mode only for models that fit in VRAM; for this one, allow CPU offload "
                "(or use a smaller quant) for a smoother experience."
            )
        else:
            headline = "Runs with CPU/RAM offload — expect slower responses"
            reasons.append(
                f"Needs ~{required_gb:.1f} GB; {vram_avail:.1f} GB VRAM + {ram_avail:.1f} GB usable RAM is enough."
            )
            if weights_gb > vram_avail:
                suggestions.append("Use GPU-only mode with a smaller model for full VRAM speed.")
        smaller = _best_fitting_quant(params, context, layers, kv_heads, head_dim, vram_avail, overhead_gb)
        if smaller and smaller != quant:
            recommended_quant = smaller
            suggestions.append(f"{smaller} would fit fully in VRAM for faster generation.")
    elif weights_gb <= ram_avail:
        level = "slow"
        headline = "CPU-only — usable but slow"
        reasons.append(
            f"Weights need ~{weights_gb:.1f} GB RAM; only {vram_avail:.1f} GB VRAM is available."
        )
    else:
        level = "blocked"
        headline = "Too large for this machine"
        reasons.append(
            f"Needs ~{required_gb:.1f} GB; this machine can provide about {combined_avail:.1f} GB."
        )
        smaller = _best_fitting_quant(
            params, context, layers, kv_heads, head_dim, combined_avail, overhead_gb
        )
        if smaller:
            recommended_quant = smaller
            suggestions.append(f"A smaller quant like {smaller} may fit.")

    if params and level != "unknown":
        sizes = [f"{weights_gb:.2f} GB weights", f"{kv_gb:.2f} GB KV cache at {context} ctx"]
        memory_note = " · ".join(sizes)
    else:
        memory_note = ""

    if level in ("slow", "ok"):
        tps = _estimate_tps(weights_gb, vram_avail, required_gb, hw)
        speed = f"~{tps:.1f} tok/s estimate" if tps else "speed unknown"
        if tps and tps < 6 and level == "ok":
            level = "slow"
    elif level == "excellent":
        speed = "GPU accelerated"
    elif level == "blocked":
        speed = "not recommended"
    else:
        speed = "unknown"

    return {
        "level": level,
        "headline": headline,
        "reasons": reasons,
        "suggestions": suggestions,
        "recommended_quant": recommended_quant,
        "weights_gb": round(weights_gb, 2),
        "kv_cache_gb": round(kv_gb, 2),
        "required_gb": round(required_gb, 2),
        "vram_available_gb": round(vram_avail, 2),
        "ram_available_gb": round(ram_avail, 2),
        "combined_available_gb": round(combined_avail, 2),
        "disk_needed_gb": round(need_disk / 1024**3, 2),
        "disk_free_gb": round(disk_free / 1024**3, 2),
        "context": context,
        "gpu_only": gpu_only,
        "speed": speed,
        "memory_note": memory_note,
        "can_download": level != "blocked",
        "can_load": level in ("excellent", "ok", "slow"),
        "hardware": {
            "cpu": hw["cpu"],
            "ram_gb": hw["ram_total_gb"],
            "gpu": hw.get("gpu", ""),
            "vram_gb": hw["vram_total_gb"],
        },
    }


def _estimate_tps(weights_gb: float, vram_avail: float, required_gb: float, hw: dict) -> float:
    if weights_gb <= 0:
        return 0.0
    if required_gb <= vram_avail and hw["vram_total_bytes"] > 0:
        # VRAM bandwidth is typically much higher than system RAM.
        return min(60.0, max(8.0, 45.0 / max(0.5, weights_gb / 4)))
    bandwidth = 22.0  # GB/s, conservative for laptops / VPS
    return min(35.0, max(0.3, bandwidth / max(0.2, weights_gb) * 0.65))


def _best_fitting_quant(
    params: int,
    context: int,
    layers: int,
    kv_heads: int,
    head_dim: int,
    max_gb: float,
    overhead_gb: float,
) -> str:
    if not params:
        return ""
    options = [
        ("Q2_K", 2.63),
        ("Q3_K_S", 3.0),
        ("IQ3_XS", 3.3),
        ("Q4_K_S", 4.3),
        ("Q4_K_M", 4.85),
        ("Q5_K_M", 5.67),
        ("Q6_K", 6.56),
        ("Q8_0", 8.5),
    ]
    kv = _kv_cache_gb(layers, kv_heads, head_dim, context) or _fallback_kv_gb(params, context)
    for name, bpw in options:
        if params * bpw / 8 / 1e9 + kv + overhead_gb <= max_gb * 0.98:
            return name
    return ""


def estimate_hf(info: dict, *, quant: str = "Q4_K_M", bpw: float = 4.85, context: int = 4096, gpu_only: bool = True) -> dict:
    """Estimate compatibility for a Hugging Face repository or GGUF file."""
    hw = detect()
    params = int(info.get("params") or 0)
    config_data = info.get("config") or {}
    layers = int(
        config_data.get("num_hidden_layers")
        or config_data.get("num_layers")
        or config_data.get("n_layer")
        or 0
    )
    heads = int(
        config_data.get("num_attention_heads")
        or config_data.get("n_head")
        or 0
    )
    kv_heads = int(
        config_data.get("num_key_value_heads")
        or config_data.get("n_head_kv")
        or heads
        or 0
    )
    hidden = int(config_data.get("hidden_size") or config_data.get("n_embd") or 0)
    head_dim = int(config_data.get("head_dim") or (hidden // heads if heads and hidden else 0))
    model_context = int(
        config_data.get("max_position_embeddings")
        or config_data.get("max_sequence_length")
        or config_data.get("n_positions")
        or 0
    )
    effective_context = context
    if model_context:
        effective_context = min(context, model_context)
    model_bytes = int(info.get("model_bytes") or 0)
    if not params and model_bytes:
        # If it is unquantized safetensors, fp16 → params ≈ bytes/2.
        params = int(model_bytes / 2) if info.get("unquantized", True) else 0
    return estimate(
        params=params,
        quant=quant,
        bpw=bpw,
        context=effective_context,
        layers=layers,
        kv_heads=kv_heads,
        head_dim=head_dim,
        model_bytes=model_bytes,
        gpu_only=gpu_only,
        hw=hw,
    )
