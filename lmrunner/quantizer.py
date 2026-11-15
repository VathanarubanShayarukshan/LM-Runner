"""HF → F16 GGUF → any-bit GGUF quantization pipeline, with optional imatrix."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from collections import deque
from pathlib import Path

import httpx

from . import config
from . import hf
from .gguf import read_gguf
from .llama_backend import BackendError, latest_release, quantize_path
from .model_registry import register_gguf
from .utils import (
    creation_flags,
    human_size,
    run_streaming,
    slugify,
    truncate,
    write_json,
)

QUANTS = [
    {"id": "Q2_K", "bits": 2, "bpw": 2.63, "label": "2-bit · tiny", "note": "Smallest usable. Use imatrix for best quality."},
    {"id": "Q3_K_S", "bits": 3, "bpw": 3.0, "label": "3-bit small", "note": "Very small, some quality loss."},
    {"id": "Q3_K_M", "bits": 3, "bpw": 3.35, "label": "3-bit balanced", "note": "Recommended for low-VRAM laptops."},
    {"id": "Q3_K_L", "bits": 3, "bpw": 3.6, "label": "3-bit large", "note": "Better quality, slightly larger."},
    {"id": "IQ2_XXS", "bits": 2, "bpw": 2.06, "label": "IQ 2-bit", "note": "Extreme compression. Imatrix strongly recommended."},
    {"id": "IQ2_XS", "bits": 2, "bpw": 2.31, "label": "IQ 2-bit", "note": "Imatrix recommended."},
    {"id": "IQ2_S", "bits": 2, "bpw": 2.5, "label": "IQ 2-bit", "note": "Imatrix recommended."},
    {"id": "IQ3_XXS", "bits": 3, "bpw": 3.06, "label": "IQ 3-bit", "note": "Imatrix recommended."},
    {"id": "IQ3_S", "bits": 3, "bpw": 3.44, "label": "IQ 3-bit", "note": "Imatrix recommended."},
    {"id": "IQ3_M", "bits": 3, "bpw": 3.66, "label": "IQ 3-bit balanced", "note": "Imatrix recommended."},
    {"id": "IQ4_XS", "bits": 4, "bpw": 4.25, "label": "IQ 4-bit", "note": "Great size/quality balance."},
    {"id": "Q4_K_M", "bits": 4, "bpw": 4.85, "label": "4-bit balanced", "note": "The usual default for most machines."},
    {"id": "Q5_K_M", "bits": 5, "bpw": 5.67, "label": "5-bit", "note": "Higher quality, larger."},
    {"id": "Q6_K", "bits": 6, "bpw": 6.56, "label": "6-bit", "note": "Near-original quality."},
    {"id": "Q8_0", "bits": 8, "bpw": 8.5, "label": "8-bit", "note": "Almost lossless, large."},
]
QUANT_MAP = {q["id"]: q for q in QUANTS}

CALIBRATION_SAMPLE = """LM Runner calibration text.
Local language models run on laptops and small GPUs. Quantization reduces the size of model weights while preserving as much quality as possible.
The quick brown fox jumps over the lazy dog. Artificial intelligence helps people write, translate, summarize and search information.
தமிழ் மொழி மிகவும் பழமையான மொழிகளில் ஒன்று. செயற்கை நுண்ணறிவு தொழில்நுட்பம் தமிழ் எழுத்துகள், இலக்கணம் மற்றும் மொழிபெயர்ப்பில் உதவுகிறது.
A well calibrated quantization sample should match the domain where the model will be used: code, chat, medical text, legal text, or creative writing.
Models are trained on billions of tokens. Converting a model to GGUF first creates an F16 file, then llama-quantize reduces precision to 2, 3, 4, 5, 6 or 8 bits per weight.
Memory usage depends on the number of parameters, context length and KV cache. GPU VRAM is faster than system RAM. CPU offload is slower but works on machines with more RAM.
Good answers require clear instructions, relevant context, and a model that fits the available memory.
"""


def quant_info(quant: str) -> dict:
    return QUANT_MAP.get(quant, {"id": quant, "bits": 0, "bpw": 4.85, "label": quant, "note": ""})


def estimate_size(params: int, quant: str) -> int:
    if not params:
        return 0
    bpw = float(quant_info(quant)["bpw"])
    return int(params * bpw / 8 * 1.02)


def _download(url: str, dest: Path, on_progress=None, cancel=None, label: str = "") -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=None, follow_redirects=True, headers={"User-Agent": "LM-Runner/0.1"}) as client:
        with client.stream("GET", url) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length") or 0)
            done = 0
            last = 0.0
            with dest.open("wb") as fh:
                for chunk in resp.iter_bytes(1024 * 1024):
                    if cancel is not None and cancel.is_set():
                        raise RuntimeError("Canceled")
                    fh.write(chunk)
                    done += len(chunk)
                    now = time.time()
                    if on_progress and now - last > 0.3:
                        last = now
                        on_progress(done, total, label or dest.name)


def _venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def toolchain_status() -> dict:
    marker = config.TOOLCHAIN_DIR / "ready.json"
    data = {}
    if marker.exists():
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    venv = Path(data.get("venv") or config.TOOLCHAIN_DIR / "venv")
    python = _venv_python(venv)
    source = Path(data.get("source") or "")
    return {
        "ready": bool(data.get("ready") and python.exists() and (source / "convert_hf_to_gguf.py").exists()),
        "tag": data.get("tag", ""),
        "venv": str(venv),
        "source": str(source),
        "installed_at": data.get("installed_at", ""),
    }


def ensure_toolchain(on_progress=None, cancel=None) -> dict:
    release = latest_release()
    tag = release["tag"]
    marker = config.TOOLCHAIN_DIR / "ready.json"
    status = toolchain_status()
    if status["ready"] and status["tag"] == tag:
        return status

    if on_progress:
        on_progress(2, "Preparing quantizer toolchain (one-time setup)…")
    src_zip = config.TMP_DIR / f"llama.cpp-{tag}.zip"
    source = config.TOOLCHAIN_DIR / f"llama.cpp-{tag}"
    if not (source / "convert_hf_to_gguf.py").exists():
        if not src_zip.exists() or src_zip.stat().st_size < 1_000_000:
            url = f"https://github.com/ggml-org/llama.cpp/archive/refs/tags/{tag}.zip"
            _download(
                url,
                src_zip,
                on_progress=lambda done, total, _name: on_progress(
                    3 + (done / total * 12 if total else 0),
                    f"Downloading llama.cpp source ({human_size(done)}/{human_size(total)})…",
                )
                if on_progress
                else None,
                cancel=cancel,
                label=src_zip.name,
            )
        if on_progress:
            on_progress(16, "Extracting llama.cpp source…")
        extract_to = config.TOOLCHAIN_DIR / "_src_extract"
        if extract_to.exists():
            shutil.rmtree(extract_to, ignore_errors=True)
        extract_to.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(src_zip) as zf:
            zf.extractall(extract_to)
        roots = [p for p in extract_to.iterdir() if p.is_dir()]
        if not roots:
            raise RuntimeError("Could not extract llama.cpp source")
        if source.exists():
            shutil.rmtree(source, ignore_errors=True)
        shutil.move(str(roots[0]), str(source))
        shutil.rmtree(extract_to, ignore_errors=True)

    converter = source / "convert_hf_to_gguf.py"
    if not converter.exists():
        raise RuntimeError("convert_hf_to_gguf.py not found in llama.cpp source")

    venv = config.TOOLCHAIN_DIR / "venv"
    python = _venv_python(venv)
    if not python.exists():
        if on_progress:
            on_progress(20, "Creating Python toolchain environment…")
        uv = shutil.which("uv")
        if uv:
            code = run_streaming(
                [uv, "venv", str(venv), "--python", "3.13"],
                on_line=lambda line: None,
                cancel=cancel,
            )
            if code != 0:
                raise RuntimeError("Could not create the toolchain virtual environment with uv")
        else:
            base_python = getattr(sys, "_base_executable", None) or sys.executable
            code = run_streaming(
                [base_python, "-m", "venv", str(venv)],
                on_line=lambda line: None,
                cancel=cancel,
            )
            if code != 0:
                raise RuntimeError("Could not create the toolchain virtual environment")
        python = _venv_python(venv)

    req_dir = source / "requirements"
    req_file = req_dir / "requirements-convert_hf_to_gguf.txt"
    if not req_file.exists():
        raise RuntimeError("llama.cpp conversion requirements not found")

    if on_progress:
        on_progress(25, "Installing conversion packages (torch + transformers, ~1–2 GB, one time)…")
    uv = shutil.which("uv")
    if uv:
        cmd = [uv, "pip", "install", "--python", str(python), "-r", str(req_file)]
    else:
        cmd = [str(python), "-m", "pip", "install", "-r", str(req_file)]
    started = time.time()

    def line_handler(line: str) -> None:
        if on_progress:
            elapsed = time.time() - started
            value = min(88, 27 + elapsed / 180 * 55)
            on_progress(value, truncate(line, 160) or "Installing packages…")

    code = run_streaming(cmd, cwd=req_dir, on_line=line_handler, cancel=cancel)
    if code != 0:
        raise RuntimeError("Failed to install conversion packages. Check the logs and try again.")
    # Extra tokenizer helpers used by some architectures.
    if on_progress:
        on_progress(90, "Verifying toolchain…")
    extra = [uv, "pip", "install", "--python", str(python), "safetensors", "tiktoken", "einops"] if uv else [
        str(python),
        "-m",
        "pip",
        "install",
        "safetensors",
        "tiktoken",
        "einops",
    ]
    run_streaming(extra, on_line=lambda line: None, cancel=cancel)
    verify = run_streaming(
        [str(python), "-c", "import torch, transformers, gguf, sentencepiece; print('ok')"],
        on_line=lambda line: None,
        cancel=cancel,
    )
    if verify != 0:
        raise RuntimeError("Toolchain verification failed. Try reinstalling it from Settings.")
    status = {
        "ready": True,
        "tag": tag,
        "venv": str(venv),
        "source": str(source),
        "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    write_json(marker, status)
    if on_progress:
        on_progress(100, "Quantizer toolchain ready")
    return status


SPECIAL_TOKEN_KEYS = (
    "bos_token_id",
    "eos_token_id",
    "pad_token_id",
    "unk_token_id",
    "sep_token_id",
    "cls_token_id",
    "mask_token_id",
)


def _sanitize_special_tokens(config: dict) -> bool:
    """Remove invalid negative special-token ids.

    A few Hugging Face repos contain values like ``"pad_token_id": -1``.
    llama.cpp's converter treats that as a hard error ("invalid value for
    special token type pad: -1") even though the model itself is fine.
    Dropping the invalid field lets the converter fall back to the tokenizer.
    """
    changed = False
    targets = [config]
    text_config = config.get("text_config")
    if isinstance(text_config, dict):
        targets.append(text_config)
    for target in targets:
        for key in SPECIAL_TOKEN_KEYS:
            value = target.get(key)
            if isinstance(value, int) and value < 0:
                target.pop(key, None)
                changed = True
    return changed


def _prepare_repo_for_conversion(repo_dir: Path) -> tuple[Path, Path | None, list[str]]:
    """Return a usable model directory plus an optional temp shadow to clean up.

    If config.json / tokenizer_config.json contain invalid special-token ids we
    build a shadow folder of hard links (falling back to copies) with the
    sanitized JSON. The user's model folder is never modified.
    """
    notes: list[str] = []
    patches: dict[str, dict] = {}
    for filename in ("config.json", "tokenizer_config.json"):
        source = repo_dir / filename
        if not source.is_file():
            continue
        try:
            data = json.loads(source.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict) and _sanitize_special_tokens(data):
            patches[filename] = data

    if not patches:
        return repo_dir, None, notes

    config.TMP_DIR.mkdir(parents=True, exist_ok=True)
    shadow = Path(tempfile.mkdtemp(prefix="lmr-convert-", dir=str(config.TMP_DIR)))
    try:
        for root, _dirs, files in os.walk(repo_dir):
            relative = Path(root).relative_to(repo_dir)
            target_dir = shadow / relative
            target_dir.mkdir(parents=True, exist_ok=True)
            for name in files:
                if relative == Path(".") and name in patches:
                    continue
                source = Path(root) / name
                target = target_dir / name
                try:
                    os.link(source, target)
                except OSError:
                    shutil.copy2(source, target)
        for filename, data in patches.items():
            (shadow / filename).write_text(json.dumps(data, indent=2), encoding="utf-8")
            notes.append(f"Removed invalid negative ids from {filename} for conversion")
    except Exception:
        shutil.rmtree(shadow, ignore_errors=True)
        raise
    return shadow, shadow, notes


def _supports_flag(python: Path, script: Path, flag: str) -> bool:
    try:
        proc = subprocess.run(
            [str(python), str(script), "--help"],
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=creation_flags(),
        )
        return flag in (proc.stdout or "") + (proc.stderr or "")
    except Exception:
        return False


def convert_to_f16(
    repo_dir: Path,
    outfile: Path,
    *,
    outtype: str = "f16",
    expected_params: int = 0,
    on_progress=None,
    cancel=None,
) -> dict:
    toolchain = ensure_toolchain(on_progress, cancel)
    source = Path(toolchain["source"])
    python = _venv_python(Path(toolchain["venv"]))
    converter = source / "convert_hf_to_gguf.py"
    # convert_hf_to_gguf.py runs with cwd=<llama.cpp source>, so any relative
    # model/output path would be resolved against the toolchain instead of the
    # user's workspace. Always hand the converter absolute paths.
    repo_dir = Path(repo_dir).expanduser().resolve()
    outfile = Path(outfile).expanduser().resolve()
    if not repo_dir.is_dir():
        raise RuntimeError(f"Model directory not found: {repo_dir}")
    outfile.parent.mkdir(parents=True, exist_ok=True)
    outfile.unlink(missing_ok=True)

    convert_dir, shadow, notes = _prepare_repo_for_conversion(repo_dir)
    for note in notes:
        if on_progress:
            on_progress(None, note)
    cmd = [
        str(python),
        str(converter),
        str(convert_dir),
        "--outfile",
        str(outfile),
        "--outtype",
        outtype,
    ]
    if _supports_flag(python, converter, "--use-temp-file"):
        cmd.append("--use-temp-file")
    expected_bytes = int(expected_params * (2 if outtype in {"f16", "bf16"} else 4)) if expected_params else 0
    stop = threading.Event()
    last_emit = [0.0]
    output_tail: deque[str] = deque(maxlen=60)

    def poll_size() -> None:
        while not stop.wait(1.0):
            if cancel is not None and cancel.is_set():
                return
            try:
                size = outfile.stat().st_size if outfile.exists() else 0
            except OSError:
                size = 0
            if on_progress and size:
                if expected_bytes:
                    pct = min(68, 18 + size / expected_bytes * 48)
                else:
                    pct = min(68, 18 + math_log_growth(size))
                now = time.time()
                if now - last_emit[0] > 1.0:
                    last_emit[0] = now
                    on_progress(pct, f"Converting to {outtype.upper()} GGUF — {human_size(size)} written…")

    poller = threading.Thread(target=poll_size, daemon=True)
    poller.start()
    if on_progress:
        on_progress(18, "Loading model and converting to GGUF (this can take a while)…")

    def line_handler(line: str) -> None:
        if cancel is not None and cancel.is_set():
            return
        output_tail.append(line)
        if on_progress and any(
            word in line.lower() for word in ("error", "loading model", "writing", "converting", "tokenizer")
        ):
            on_progress(None, truncate(line, 180))

    try:
        code = run_streaming(cmd, cwd=source, on_line=line_handler, cancel=cancel)
    finally:
        stop.set()
        if shadow is not None:
            shutil.rmtree(shadow, ignore_errors=True)
    if code != 0 or not outfile.exists():
        detail = ""
        if output_tail:
            detail = "\n\nLast converter output:\n" + "\n".join(list(output_tail)[-25:])
        raise RuntimeError("GGUF conversion failed. Check the job logs for details." + detail)
    if on_progress:
        on_progress(70, f"F16 GGUF ready — {human_size(outfile.stat().st_size)}")
    return {"path": str(outfile), "size": outfile.stat().st_size}


def math_log_growth(size: int) -> float:
    import math

    if size <= 0:
        return 0.0
    return min(48.0, math.log10(max(1, size / 1024**2)) * 9)


def run_imatrix(
    f16_path: Path,
    calibration_file: Path,
    imatrix_path: Path,
    *,
    on_progress=None,
    cancel=None,
) -> dict:
    backend = quantize_path()
    if not backend:
        raise RuntimeError("llama-quantize backend is not installed")
    imatrix_exe = backend.parent / config.exe("llama-imatrix")
    if not imatrix_exe.exists():
        found = list(backend.parent.rglob(config.exe("llama-imatrix")))
        if not found:
            raise RuntimeError("llama-imatrix was not included in this backend build")
        imatrix_exe = found[0]
    imatrix_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(imatrix_exe),
        "-m",
        str(f16_path),
        "-f",
        str(calibration_file),
        "-o",
        str(imatrix_path),
        "-c",
        "512",
        "-b",
        "512",
        "-ngl",
        "0",
    ]
    if on_progress:
        on_progress(70, "Generating imatrix from calibration text…")
    started = time.time()
    output_tail: deque[str] = deque(maxlen=60)

    def line_handler(line: str) -> None:
        output_tail.append(line)
        if on_progress:
            on_progress(None, truncate(line, 180))
        if cancel is not None and cancel.is_set():
            return

    code = run_streaming(cmd, cwd=backend.parent, on_line=line_handler, cancel=cancel)
    if code != 0 or not imatrix_path.exists():
        detail = "\n\nLast llama-imatrix output:\n" + "\n".join(list(output_tail)[-25:]) if output_tail else ""
        raise RuntimeError("imatrix generation failed" + detail)
    return {"path": str(imatrix_path), "seconds": round(time.time() - started, 1)}


def quantize_gguf(
    src: Path,
    dest: Path,
    quant: str,
    *,
    imatrix: Path | None = None,
    threads: int = 0,
    params: int = 0,
    requantize: bool = False,
    on_progress=None,
    cancel=None,
) -> dict:
    exe = quantize_path()
    if not exe:
        raise BackendError("llama-quantize is not installed. Install a llama.cpp backend in Settings.")
    # Keep every path absolute: llama-quantize runs with cwd=<backend folder>.
    src = Path(src).expanduser().resolve()
    dest = Path(dest).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.unlink(missing_ok=True)
    flags: list[str] = []
    if requantize:
        flags.append("--allow-requantize")
    if imatrix:
        flags += ["--imatrix", str(imatrix)]
    cmd = [str(exe), *flags, str(src), str(dest), quant]
    if not threads:
        threads = max(2, (os.cpu_count() or 4) - 1)
    # llama-quantize takes the thread count as a positional argument after the
    # quant type. Newer builds removed the old `--threads` spelling, and passing
    # `--threads` makes the binary treat it as the nthreads value and fail.
    cmd.append(str(int(threads)))
    expected = estimate_size(params, quant) if params else 0
    stop = threading.Event()
    started = time.time()
    output_tail: deque[str] = deque(maxlen=60)

    def poll_size() -> None:
        while not stop.wait(0.7):
            if cancel is not None and cancel.is_set():
                return
            try:
                size = dest.stat().st_size if dest.exists() else 0
            except OSError:
                size = 0
            if on_progress and size:
                pct = 72 + (size / expected * 25 if expected else math_log_growth(size))
                on_progress(min(97, pct), f"Quantizing to {quant} — {human_size(size)} written…")

    poller = threading.Thread(target=poll_size, daemon=True)
    poller.start()
    if on_progress:
        on_progress(72, f"Quantizing to {quant}…")

    def line_handler(line: str) -> None:
        output_tail.append(line)
        if on_progress and any(word in line.lower() for word in ("quantiz", "error", "imatrix", "size")):
            on_progress(None, truncate(line, 180))

    try:
        code = run_streaming(cmd, cwd=exe.parent, on_line=line_handler, cancel=cancel)
    finally:
        stop.set()
    if code != 0 or not dest.exists() or dest.stat().st_size == 0:
        detail = ""
        if output_tail:
            detail = "\n\nLast llama-quantize output:\n" + "\n".join(list(output_tail)[-25:])
        raise RuntimeError("Quantization failed. Check the job logs for details." + detail)
    if on_progress:
        on_progress(99, f"Quantized GGUF ready — {human_size(dest.stat().st_size)}")
    return {"path": str(dest), "size": dest.stat().st_size, "seconds": round(time.time() - started, 1)}


def pipeline(
    *,
    source: dict,
    quant: str,
    out_name: str = "",
    use_imatrix: bool = False,
    calibration_text: str = "",
    calibration_path: str = "",
    threads: int = 0,
    on_progress=None,
    on_log=None,
    cancel=None,
) -> dict:
    """source: {kind: 'repo'|'gguf', path, name, params, repo_id}."""
    quant = quant.strip()
    if quant not in QUANT_MAP:
        if not re.match(r"^[A-Za-z0-9_]+$", quant):
            raise ValueError("Invalid quantization type")
    kind = source.get("kind")
    path = Path(source["path"]).expanduser().resolve()
    name = source.get("name") or path.stem
    params = int(source.get("params") or 0)
    if not path.exists():
        raise ValueError("Source model files not found")
    if on_progress:
        on_progress(2, f"Preparing {name}…")

    from .store import get_store

    settings = get_store().get_settings()
    outtype = str(settings.get("conversion_outtype") or "f16")
    keep_intermediate = bool(settings.get("quant_keep_intermediate", False))

    tmp_root = config.TMP_DIR / f"quant-{slugify(name)}-{int(time.time())}"
    tmp_root.mkdir(parents=True, exist_ok=True)
    f16_path: Path | None = None
    requantize = False
    try:
        if kind == "repo":
            expected = params * 2 if params else 0
            free = shutil.disk_usage(config.MODELS_DIR).free
            if expected and free < expected * 2.2:
                raise ValueError(
                    f"Not enough disk space: need about {human_size(expected * 2.2)} free for the intermediate F16 + output."
                )
            f16_path = tmp_root / f"{slugify(name)}-{outtype}.gguf"
            if on_log:
                on_log(f"Converting raw repo to F16 GGUF: {f16_path}")
            convert_to_f16(
                path,
                f16_path,
                outtype=outtype,
                expected_params=params,
                on_progress=on_progress,
                cancel=cancel,
            )
            src_gguf = f16_path
            src_quant = "F16"
        elif kind == "gguf":
            info = read_gguf(path)
            src_quant = str(info.get("quant") or "")
            requantize = src_quant.upper() not in {"F16", "BF16", "F32", "F32", ""}
            if requantize and on_log:
                on_log(
                    f"Warning: source is already {src_quant or 'quantized'}. Re-quantizing to {quant} "
                    "works but loses quality; an F16 source gives the best result."
                )
            src_gguf = path
            params = params or int(info.get("params") or 0)
        else:
            raise ValueError("Unsupported source")
        if not params:
            try:
                params = int(read_gguf(src_gguf).get("params") or 0)
            except Exception:
                params = 0

        imatrix_path = None
        if use_imatrix:
            text = calibration_text.strip()
            calib = Path(calibration_path) if calibration_path else tmp_root / "calibration.txt"
            if text and not calibration_path:
                calib.write_text(text, encoding="utf-8")
            elif not calib.exists():
                raise ValueError("Choose a calibration file or paste calibration text for imatrix")
            imatrix_path = tmp_root / f"{slugify(name)}-imatrix.dat"
            run_imatrix(src_gguf, calib, imatrix_path, on_progress=on_progress, cancel=cancel)

        safe_name = slugify(out_name or f"{name}-{quant}")
        dest = config.MODELS_DIR / "gguf" / safe_name / f"{safe_name}.gguf"
        if on_log:
            on_log(f"Quantizing {src_quant} → {quant}: {dest}")
        result = quantize_gguf(
            src_gguf,
            dest,
            quant,
            imatrix=imatrix_path,
            threads=int(threads or settings.get("threads") or 0),
            params=params,
            requantize=requantize,
            on_progress=on_progress,
            cancel=cancel,
        )
        model = register_gguf(
            dest,
            source="quantized",
            source_url=source.get("repo_id", ""),
            name=out_name or f"{name} ({quant})",
            extra={
                "quantized_from": str(path),
                "source_quant": src_quant,
                "imatrix": bool(use_imatrix),
                "quant_type": quant,
            },
        )
        if on_progress:
            on_progress(100, f"{quant} model ready")
        return {
            "model": model,
            "path": str(dest),
            "size": result["size"],
            "quant": quant,
            "seconds": result["seconds"],
            "imatrix": bool(use_imatrix),
        }
    finally:
        if not keep_intermediate:
            shutil.rmtree(tmp_root, ignore_errors=True)
