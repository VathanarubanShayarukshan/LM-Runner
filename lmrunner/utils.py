"""Small shared utilities."""
from __future__ import annotations

import json
import math
import os
import re
import socket
import subprocess
import sys
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def human_size(num: float | int | None, compact: bool = False) -> str:
    if num is None:
        return "—"
    num = float(num)
    if num < 0:
        return "—"
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    while num >= 1024 and i < len(units) - 1:
        num /= 1024.0
        i += 1
    if i == 0:
        return f"{int(num)} {units[i]}"
    return f"{num:.1f} {units[i]}" if compact or num < 10 else f"{num:.0f} {units[i]}"


def human_duration(seconds: float | int | None) -> str:
    if seconds is None:
        return "—"
    seconds = int(max(0, seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {sec}s"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h"


def slugify(value: str, maxlen: int = 80) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    value = re.sub(r"[^a-zA-Z0-9._-]+", "-", value).strip("-._").lower()
    return (value or "item")[:maxlen].strip("-._") or "item"


def repo_slug(repo_id: str) -> str:
    return repo_id.replace("/", "__").replace("\\", "__")


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    # Reasonable mixed-language approximation; exact counts come from llama.cpp.
    return max(1, int(len(text) / 3.6) + text.count(" ") // 8)


def truncate(text: str, limit: int, suffix: str = "…") -> str:
    text = text or ""
    return text if len(text) <= limit else text[: max(0, limit - 1)] + suffix


def free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def safe_join(root: Path, user_path: str) -> Path:
    root = Path(root).resolve()
    candidate = (root / user_path).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError("Path escapes the allowed workspace")
    return candidate


def which(name: str) -> str | None:
    from shutil import which as _which

    return _which(name)


def creation_flags() -> int:
    if sys.platform == "win32":
        return 0x08000000  # CREATE_NO_WINDOW
    return 0


def run_streaming(
    args: list[str],
    cwd: Path | str | None = None,
    on_line: Callable[[str], None] | None = None,
    env: dict | None = None,
    cancel: threading.Event | None = None,
    input_text: str | None = None,
    timeout: float | None = None,
) -> int:
    """Run a child process, streaming stdout/stderr line-by-line.

    Handles both newline and carriage-return progress output (pip, tqdm, llama-quantize).
    """
    started = time.time()
    proc = subprocess.Popen(
        args,
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.PIPE if input_text is not None else None,
        text=False,
        bufsize=0,
        env={**os.environ, **(env or {})},
        creationflags=creation_flags(),
    )
    assert proc.stdout is not None
    if input_text is not None and proc.stdin is not None:
        try:
            proc.stdin.write(input_text.encode("utf-8"))
            proc.stdin.close()
        except Exception:
            pass

    buffer = ""
    try:
        while True:
            if cancel is not None and cancel.is_set():
                proc.terminate()
                break
            if timeout and time.time() - started > timeout:
                proc.kill()
                raise TimeoutError(f"Process timed out after {timeout}s")
            chunk = os.read(proc.stdout.fileno(), 8192)
            if not chunk:
                break
            buffer += chunk.decode("utf-8", errors="replace")
            while "\n" in buffer or "\r" in buffer:
                idx_n = buffer.find("\n")
                idx_r = buffer.find("\r")
                indexes = [i for i in (idx_n, idx_r) if i >= 0]
                idx = min(indexes)
                line = buffer[:idx]
                buffer = buffer[idx + 1 :]
                if line.strip() and on_line:
                    on_line(line.rstrip())
    finally:
        if buffer.strip() and on_line:
            on_line(buffer.strip())
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    return int(proc.returncode or 0)


def pct(value: float | None) -> float:
    if value is None:
        return 0.0
    return round(max(0.0, min(100.0, float(value))), 1)


def exponential_progress(elapsed: float, estimated_seconds: float, start: float, end: float) -> float:
    if estimated_seconds <= 0:
        return end
    factor = 1.0 - math.exp(-max(0.0, elapsed) / estimated_seconds)
    return start + (end - start) * min(1.0, factor)


def open_path(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def parse_size(text: str) -> int:
    m = re.match(r"^\s*([0-9.]+)\s*([kmgt]?i?b?)?\s*$", text, re.I)
    if not m:
        raise ValueError(f"Invalid size: {text}")
    value = float(m.group(1))
    unit = (m.group(2) or "b").lower()
    factors = {
        "b": 1,
        "k": 1024,
        "kb": 1024,
        "kib": 1024,
        "m": 1024**2,
        "mb": 1024**2,
        "mib": 1024**2,
        "g": 1024**3,
        "gb": 1024**3,
        "gib": 1024**3,
        "t": 1024**4,
        "tb": 1024**4,
        "tib": 1024**4,
    }
    return int(value * factors.get(unit, 1))


def strip_html(html: str) -> str:
    from html import unescape

    html = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?is)<br\s*/?>", "\n", html)
    html = re.sub(r"(?is)</(p|div|li|h[1-6]|tr)>", "\n", html)
    html = re.sub(r"(?is)<[^>]+>", " ", html)
    text = unescape(html)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def json_safe(value):
    """Convert Paths/tuples and other odd values into JSON-safe structures."""
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple, set)):
        return [json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    return value


def batched(iterable: Iterable, size: int):
    batch = []
    for item in iterable:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch
