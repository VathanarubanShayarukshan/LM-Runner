"""llama.cpp binary management and live llama-server process supervision."""
from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from functools import lru_cache
from pathlib import Path

import httpx

from . import config, hardware
from .events import bus
from .gguf import read_gguf
from .utils import creation_flags, exponential_progress, free_port, human_size, write_json

GITHUB_API = "https://api.github.com/repos/ggml-org/llama.cpp/releases"
RELEASE_CACHE = config.DATA_DIR / "llama-release.json"

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


@lru_cache(maxsize=8)
def _server_help(server_path: str) -> str:
    """Read `llama-server --help` once per binary to detect renamed flags."""
    try:
        proc = subprocess.run(
            [server_path, "--help"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=creation_flags() if sys.platform == "win32" else 0,
        )
        return (proc.stdout or "") + (proc.stderr or "")
    except Exception:
        return ""


class BackendError(RuntimeError):
    pass


def _machine() -> str:
    machine = platform.machine().lower()
    if machine in {"amd64", "x86_64", "x64"}:
        return "x64"
    if machine in {"arm64", "aarch64"}:
        return "arm64"
    return machine


def _variant_assets(tag: str, variant: str) -> list[tuple[str, str]]:
    """Return [(asset_name, archive_type)] for the requested backend variant."""
    machine = _machine()
    system = sys.platform
    if system == "win32":
        suffix = "arm64" if machine == "arm64" else "x64"
        mapping = {
            "cpu": f"llama-{tag}-bin-win-cpu-{suffix}.zip",
            "vulkan": f"llama-{tag}-bin-win-vulkan-{suffix}.zip",
            "cuda": f"llama-{tag}-bin-win-cuda-12.4-x64.zip",
        }
        files = []
        if variant == "cuda":
            files.append((f"cudart-llama-{tag}-bin-win-cuda-12.4-x64.zip", "zip"))
        files.append((mapping.get(variant, mapping["cpu"]), "zip"))
        return files
    if system == "darwin":
        suffix = "arm64" if machine == "arm64" else "x64"
        return [(f"llama-{tag}-bin-macos-{suffix}.tar.gz", "tar")]
    # Linux / VPS
    suffix = "arm64" if machine == "arm64" else "x64"
    mapping = {
        "cpu": f"llama-{tag}-bin-ubuntu-{suffix}.tar.gz",
        "vulkan": f"llama-{tag}-bin-ubuntu-vulkan-{suffix}.tar.gz",
        "cuda": f"llama-{tag}-bin-ubuntu-cuda-12.8-x64.tar.gz",
    }
    return [(mapping.get(variant, mapping["cpu"]), "tar")]


def latest_release(force: bool = False) -> dict:
    cached = None
    if RELEASE_CACHE.exists():
        try:
            cached = json.loads(RELEASE_CACHE.read_text(encoding="utf-8"))
        except Exception:
            cached = None
    if cached and not force and time.time() - cached.get("at", 0) < 3600:
        return cached
    try:
        with httpx.Client(timeout=30, headers={"User-Agent": "LM-Runner/0.1"}) as client:
            resp = client.get(GITHUB_API, params={"per_page": 1})
            resp.raise_for_status()
            release = resp.json()[0]
        data = {
            "at": time.time(),
            "tag": release.get("tag_name"),
            "name": release.get("name"),
            "assets": [a.get("name") for a in release.get("assets", [])],
        }
        write_json(RELEASE_CACHE, data)
        return data
    except Exception as exc:
        if cached:
            return cached
        raise BackendError(f"Could not reach GitHub releases: {exc}") from exc


def installed_backends() -> list[dict]:
    result = []
    if not config.BIN_DIR.exists():
        return result
    for folder in sorted(config.BIN_DIR.iterdir()):
        if not folder.is_dir():
            continue
        server = _find_server(folder)
        if server:
            variant = "cpu"
            for candidate in ("vulkan", "cuda", "cpu", "metal", "rocm"):
                if candidate in folder.name.lower():
                    variant = candidate
                    break
            result.append(
                {
                    "variant": variant,
                    "name": folder.name,
                    "dir": str(folder),
                    "server": str(server),
                    "size": _dir_size(folder),
                }
            )
    return result


def _find_server(folder: Path) -> Path | None:
    name = config.exe("llama-server")
    direct = folder / name
    if direct.exists():
        return direct
    for path in folder.rglob(name):
        if path.is_file():
            return path
    return None


def _dir_size(folder: Path) -> int:
    total = 0
    for path in folder.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            pass
    return total


def choose_backend(preference: str | None = None) -> dict | None:
    installed = installed_backends()
    if not installed:
        return None
    if preference is None:
        from .store import get_store

        preference = str(get_store().get_setting("backend_preference", "auto") or "auto")
    preference = (preference or "auto").lower()
    if preference not in {"auto", ""}:
        for item in installed:
            if item["variant"] == preference:
                return item
    order = ["cuda", "vulkan", "metal", "rocm", "cpu"]
    if hardware.detect()["vram_total_bytes"] == 0:
        order = ["cpu", "vulkan", "metal", "cuda", "rocm"]
    for variant in order:
        for item in installed:
            if item["variant"] == variant:
                return item
    return installed[0]


def server_path() -> Path | None:
    backend = choose_backend()
    return Path(backend["server"]) if backend else None


def quantize_path() -> Path | None:
    backend = choose_backend()
    if not backend:
        return None
    folder = Path(backend["server"]).parent
    path = folder / config.exe("llama-quantize")
    if path.exists():
        return path
    found = list(folder.rglob(config.exe("llama-quantize")))
    return found[0] if found else None


def install_backend(variant: str, on_progress=None, cancel: threading.Event | None = None) -> dict:
    variant = (variant or "cpu").lower()
    if variant not in {"cpu", "vulkan", "cuda"}:
        raise BackendError("Unknown backend variant")
    release = latest_release()
    tag = release["tag"]
    assets = _variant_assets(tag, variant)
    dest = config.BIN_DIR / f"{tag}-{variant}"
    if _find_server(dest):
        return {"variant": variant, "dir": str(dest), "already": True, "tag": tag}

    config.TMP_DIR.mkdir(parents=True, exist_ok=True)
    stage = config.TMP_DIR / f"backend-{tag}-{variant}"
    if stage.exists():
        shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True, exist_ok=True)
    total_expected = 0
    downloaded_assets = []
    with httpx.Client(timeout=None, follow_redirects=True, headers={"User-Agent": "LM-Runner/0.1"}) as client:
        for index, (asset_name, kind) in enumerate(assets):
            if cancel is not None and cancel.is_set():
                raise RuntimeError("Backend install canceled")
            url = f"https://github.com/ggml-org/llama.cpp/releases/download/{tag}/{asset_name}"
            archive = stage / asset_name
            if on_progress:
                on_progress(2 + index * 5, f"Downloading {asset_name}")
            try:
                with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    total = int(resp.headers.get("content-length") or 0)
                    done = 0
                    last = 0.0
                    with archive.open("wb") as fh:
                        for chunk in resp.iter_bytes(1024 * 1024):
                            if cancel is not None and cancel.is_set():
                                raise RuntimeError("Backend install canceled")
                            fh.write(chunk)
                            done += len(chunk)
                            now = time.time()
                            if on_progress and now - last > 0.3 and total:
                                last = now
                                base = 5 + index * 20
                                on_progress(min(60, base + done / total * 20), f"Downloading {asset_name} ({human_size(done)}/{human_size(total)})")
            except Exception as exc:
                raise BackendError(f"Download failed for {asset_name}: {exc}") from exc
            downloaded_assets.append(archive)
            total_expected += archive.stat().st_size

        if on_progress:
            on_progress(65, "Extracting binaries…")
        extract_dir = stage / "extract"
        extract_dir.mkdir(exist_ok=True)
        for archive in downloaded_assets:
            if archive.name.endswith(".zip"):
                with zipfile.ZipFile(archive) as zf:
                    zf.extractall(extract_dir)
            else:
                with tarfile.open(archive, "r:gz") as tf:
                    tf.extractall(extract_dir)
        server = _find_server(extract_dir)
        if not server:
            raise BackendError("llama-server was not found in the downloaded archive")
        root = server.parent
        dest.mkdir(parents=True, exist_ok=True)
        if on_progress:
            on_progress(85, "Installing binaries…")
        for child in root.iterdir():
            target = dest / child.name
            if child.is_dir():
                shutil.copytree(child, target, dirs_exist_ok=True)
            else:
                shutil.copy2(child, target)
        # Executables on Linux/macOS need the bit even after zip.
        for path in dest.rglob("*"):
            if path.is_file() and (path.suffix in {"", ".so", ".dylib"} or config.is_windows() is False):
                try:
                    path.chmod(path.stat().st_mode | 0o755)
                except OSError:
                    pass
        shutil.rmtree(stage, ignore_errors=True)
    if on_progress:
        on_progress(100, "Backend installed")
    return {
        "variant": variant,
        "dir": str(dest),
        "tag": tag,
        "size": _dir_size(dest),
    }


class LlamaServer:
    def __init__(self) -> None:
        self.process: asyncio.subprocess.Process | None = None
        self.model: dict | None = None
        self.backend: dict | None = None
        self.port = 0
        self.props: dict = {}
        self.logs: list[str] = []
        self._log_lock = threading.Lock()
        self.status = "idle"
        self.progress = 0.0
        self.message = "No model loaded"
        self.error = ""
        self.started_at = 0.0
        self._load_lock = asyncio.Lock()
        self._read_task: asyncio.Task | None = None
        self._ticker: asyncio.Task | None = None
        self._ready = asyncio.Event()
        self._gpu_layers = 0
        self._context = 0
        self._loading_started = 0.0
        self._model_size = 0

    # ------------------------------------------------------------------ state
    def state(self) -> dict:
        model = self.model or {}
        return {
            "status": self.status,
            "model_id": model.get("id", ""),
            "model_name": model.get("name", ""),
            "path": model.get("path", ""),
            "port": self.port,
            "progress": round(self.progress, 1),
            "message": self.message,
            "error": self.error,
            "context": self._context,
            "gpu_layers": self._gpu_layers,
            "backend": self.backend["variant"] if self.backend else "",
            "backend_dir": self.backend["dir"] if self.backend else "",
            "started_at": self.started_at,
            "props": {
                "n_ctx": self.props.get("default_generation_settings", {}).get("n_ctx")
                or self.props.get("n_ctx")
                or self._context,
                "chat_template": bool(self.props.get("chat_template")),
                "eos_token": self.props.get("eos_token", ""),
            },
        }

    def _emit(self) -> None:
        bus.publish("backend", backend=self.state())

    def add_log(self, line: str) -> None:
        line = ANSI_RE.sub("", line).strip()
        if not line:
            return
        with self._log_lock:
            self.logs.append(line)
            if len(self.logs) > 800:
                self.logs = self.logs[-800:]
        if any(word in line.lower() for word in ("error", "failed", "out of memory")):
            bus.publish("log", source="llama-server", level="error", message=line)
        self._parse_log(line)

    def _parse_log(self, line: str) -> None:
        lower = line.lower()
        if "load_tensors: loading model tensors" in lower or "loading model tensors" in lower:
            self.progress = max(self.progress, 28)
            self.message = "Loading model weights…"
            self._emit()
        elif "llama_model_load: model size" in lower:
            self.progress = max(self.progress, 50)
            m = re.search(r"model size\s*=\s*([\d.]+)\s*MiB", line, re.I)
            if m:
                self.message = f"Model size {m.group(1)} MiB — allocating buffers…"
            self._emit()
        elif "llama_kv_cache" in lower or "kv cache" in lower:
            self.progress = max(self.progress, 65)
            self.message = "Creating KV cache…"
            self._emit()
        elif "offloaded" in lower and "layers to gpu" in lower:
            m = re.search(r"offloaded\s+(\d+)/(\d+)\s+layers", line, re.I)
            if m:
                self._gpu_layers = int(m.group(1))
                self.message = f"Offloaded {m.group(1)}/{m.group(2)} layers to GPU"
                self._emit()
        elif "server is listening" in lower or "starting the main loop" in lower:
            self.progress = max(self.progress, 92)
            self.message = "Starting inference server…"
            self._emit()
        elif "n_ctx" in lower and "=" in lower:
            m = re.search(r"n_ctx\s*=\s*(\d+)", line)
            if m and not self._context:
                self._context = int(m.group(1))
        elif "using device" in lower:
            self.message = "Initializing backend…"
            self._emit()

    # ------------------------------------------------------------------- load
    async def load(self, model: dict, options: dict | None = None) -> dict:
        options = options or {}
        async with self._load_lock:
            if self.status == "loaded" and self.model and self.model.get("id") == model.get("id"):
                return self.state()
            if self.status in {"loading", "stopping"}:
                raise BackendError("A model operation is already in progress")
            await self._stop_process()

            from .store import get_store

            settings = get_store().get_settings()
            gpu_only = bool(options.get("gpu_only", settings.get("gpu_only", True)))
            context = int(options.get("context") or settings.get("context_size") or 4096)
            threads = int(options.get("threads") or settings.get("threads") or 0)
            no_mmap = bool(options.get("no_mmap", settings.get("no_mmap", True)))
            allow_cpu = bool(options.get("allow_cpu", False))

            path = Path(model["path"])
            if not path.exists():
                raise BackendError(f"Model file not found: {path}")
            backend = choose_backend()
            if not backend:
                raise BackendError(
                    "No llama.cpp backend installed. Open Settings → Backend and install the CPU or Vulkan build."
                )
            if gpu_only and backend["variant"] == "cpu":
                raise BackendError(
                    "GPU-only mode is on, but only the CPU backend is installed. "
                    "Install the Vulkan/CUDA backend in Settings, or disable GPU-only mode to load on CPU."
                )
            size = model.get("size_bytes") or (path.stat().st_size if path.is_file() else 0)
            manifest = model.get("manifest") or {}
            gguf = manifest.get("gguf") or {}
            params = int(model.get("params") or 0)
            layers = int(gguf.get("block_count") or manifest.get("block_count") or 0)
            kv_heads = int(gguf.get("head_count_kv") or 0)
            head_dim = 0
            if gguf.get("embedding_length") and gguf.get("head_count"):
                head_dim = int(gguf["embedding_length"]) // max(1, int(gguf["head_count"]))
            explicit_layers = options.get("gpu_layers")
            gpu_layers = int(explicit_layers or (999 if backend["variant"] != "cpu" else 0))
            if backend["variant"] == "cpu":
                gpu_layers = 0
            layer_warning = ""

            verdict = hardware.estimate(
                params=params,
                quant=model.get("quant") or "Q4_K_M",
                context=context,
                layers=layers,
                kv_heads=kv_heads,
                head_dim=head_dim,
                model_bytes=size,
                gpu_only=gpu_only and backend["variant"] != "cpu",
            )
            if not verdict["can_load"]:
                raise BackendError(
                    f"{verdict['headline']}. {verdict['reasons'][0] if verdict['reasons'] else ''} "
                    "Try a smaller quantization or a smaller model."
                )
            if backend["variant"] == "cpu" and gpu_only and not allow_cpu:
                raise BackendError(
                    "GPU-only mode is enabled. Install a GPU backend or disable GPU-only mode to use the CPU."
                )
            if backend["variant"] != "cpu" and not explicit_layers and layers:
                # Never blindly pass -ngl 999: on a small GPU llama-server can
                # fail to allocate. Compute how many layers actually fit and
                # keep the rest on CPU (LM Studio's "partial offload").
                if verdict["required_gb"] <= verdict["vram_available_gb"]:
                    gpu_layers = 999
                else:
                    per_layer = (verdict["weights_gb"] + verdict["kv_cache_gb"]) / max(1, layers)
                    budget = max(0.0, verdict["vram_available_gb"] - 0.35)
                    fit = int(budget / max(0.01, per_layer))
                    gpu_layers = max(0, min(layers, fit))
                    layer_warning = (
                        f"{layers} layers do not fit in {verdict['vram_available_gb']:.1f} GB VRAM; "
                        f"offloading {gpu_layers}/{layers} layers to GPU and the rest to CPU. "
                        "Generation will be slower."
                    )

            port = free_port()
            self.model = model
            self.backend = backend
            self.port = port
            self.props = {}
            self.status = "loading"
            self.progress = 5
            self.message = "Starting llama-server…"
            self.error = ""
            self.started_at = time.time()
            self._loading_started = time.time()
            self._model_size = int(size)
            self._context = context
            self._gpu_layers = gpu_layers
            with self._log_lock:
                self.logs = []
            if layer_warning:
                self.add_log("Warning: " + layer_warning)
                self.message = layer_warning
            self._ready.clear()
            self._emit()

            env = os.environ.copy()
            backend_dir = Path(backend["dir"])
            env["PATH"] = str(backend_dir) + os.pathsep + env.get("PATH", "")
            env["LLAMA_LOG_COLORS"] = "0"
            server = Path(backend["server"])
            cmd = [
                str(server),
                "-m",
                str(path),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "-c",
                str(context),
                "-ngl",
                str(gpu_layers),
                "--parallel",
                "1",
                "--jinja",
                "--metrics",
                "--alias",
                str(model.get("name") or "local-model"),
            ]
            threads = threads or hardware.detect()["cpu_physical_cores"]
            if threads:
                cmd += ["--threads", str(int(threads))]
            if no_mmap:
                # b12017+ replaced --no-mmap with --load-mode none.
                help_text = await asyncio.to_thread(_server_help, str(server))
                if "--load-mode" in help_text:
                    cmd += ["--load-mode", "none"]
                elif "--no-mmap" in help_text:
                    cmd += ["--no-mmap"]
            if gpu_layers == 0:
                cmd += ["--threads-batch", str(int(threads or 4))]
            mmproj = manifest.get("mmproj") or self._find_mmproj(path)
            if mmproj and Path(mmproj).exists():
                cmd += ["--mmproj", str(mmproj)]
                self.add_log(f"Using multimodal projector: {mmproj}")
            chat_template = manifest.get("chat_template_file")
            if chat_template and Path(chat_template).exists():
                cmd += ["--chat-template-file", str(chat_template)]

            try:
                self.process = await asyncio.create_subprocess_exec(
                    *cmd,
                    cwd=str(backend_dir),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    env=env,
                    creationflags=creation_flags() if sys.platform == "win32" else 0,
                )
            except Exception as exc:
                self.status = "error"
                self.message = f"Could not start llama-server: {exc}"
                self.error = self.message
                self._emit()
                raise BackendError(self.message) from exc

            self._read_task = asyncio.create_task(self._read_output())
            self._ticker = asyncio.create_task(self._progress_ticker())
            try:
                await self._wait_ready(timeout=float(options.get("timeout") or 900))
            except Exception as exc:
                await self._stop_process()
                self.status = "error"
                self.message = str(exc)
                self.error = str(exc)
                self._emit()
                raise
            self.status = "loaded"
            self.progress = 100
            self.message = "Ready"
            self.error = ""
            self._emit()
            self._save_last_model(model)
            return self.state()

    def _find_mmproj(self, path: Path) -> str:
        if not path.is_file():
            return ""
        for candidate in path.parent.glob("mmproj*.gguf"):
            return str(candidate)
        return ""

    def _save_last_model(self, model: dict) -> None:
        try:
            from .store import get_store

            get_store().set_setting("last_model_id", model.get("id", ""))
        except Exception:
            pass

    async def _read_output(self) -> None:
        assert self.process and self.process.stdout
        while True:
            try:
                raw = await self.process.stdout.readline()
            except Exception:
                break
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace")
            for part in line.replace("\r", "\n").split("\n"):
                if part.strip():
                    self.add_log(part)
        code = self.process.returncode if self.process else None
        if self.status in {"loading", "loaded"} and code not in (None, 0):
            self.status = "error"
            self.error = f"llama-server exited with code {code}"
            self.message = self.error
            self._emit()

    async def _progress_ticker(self) -> None:
        try:
            while self.status == "loading":
                await asyncio.sleep(1.5)
                if self.status != "loading":
                    break
                elapsed = time.time() - self._loading_started
                est = max(8.0, (self._model_size / 1024**3) * 3.0 + 6.0)
                value = exponential_progress(elapsed, est, 12, 90)
                if value > self.progress:
                    self.progress = value
                    if elapsed > 3 and self.progress > 30:
                        self.message = f"Loading model weights… ({int(elapsed)}s)"
                    self._emit()
        except asyncio.CancelledError:
            return

    async def _wait_ready(self, timeout: float = 900) -> None:
        deadline = time.time() + timeout
        async with httpx.AsyncClient(timeout=3) as client:
            while time.time() < deadline:
                if self.process and self.process.returncode is not None:
                    tail = "\n".join(self.logs[-8:])
                    raise BackendError(
                        f"llama-server exited unexpectedly (code {self.process.returncode}).\n{tail}"
                    )
                try:
                    resp = await client.get(f"http://127.0.0.1:{self.port}/health")
                    if resp.status_code == 200:
                        try:
                            props = await client.get(f"http://127.0.0.1:{self.port}/props")
                            if props.status_code == 200:
                                self.props = props.json()
                        except Exception:
                            self.props = {}
                        self.progress = 98
                        self.message = "Warming up…"
                        self._emit()
                        return
                except Exception:
                    pass
                await asyncio.sleep(0.5)
        tail = "\n".join(self.logs[-10:])
        raise BackendError(f"Timed out waiting for llama-server to become ready.\n{tail}")

    # ---------------------------------------------------------------- stopping
    async def unload(self) -> dict:
        async with self._load_lock:
            await self._stop_process()
            self.model = None
            self.status = "idle"
            self.progress = 0
            self.message = "No model loaded"
            self._context = 0
            self._gpu_layers = 0
            self.error = ""
            self.port = 0
            self._emit()
            return self.state()

    async def _stop_process(self) -> None:
        for task in (self._ticker, self._read_task):
            if task and not task.done():
                task.cancel()
        self._ticker = None
        self._read_task = None
        proc = self.process
        self.process = None
        if not proc or proc.returncode is not None:
            return
        try:
            self.status = "stopping"
            self.message = "Stopping model…"
            self._emit()
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=8)
            except asyncio.TimeoutError:
                if sys.platform == "win32":
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        capture_output=True,
                        creationflags=creation_flags(),
                    )
                else:
                    proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=5)
        except Exception:
            pass

    async def ensure_loaded(self, model: dict, options: dict | None = None) -> dict:
        if self.status == "loaded" and self.model and self.model.get("id") == model.get("id"):
            return self.state()
        return await self.load(model, options)

    # ------------------------------------------------------------------ client
    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def require_loaded(self) -> dict:
        if self.status != "loaded" or not self.port:
            raise BackendError("No model is loaded")
        return self.state()


server = LlamaServer()
