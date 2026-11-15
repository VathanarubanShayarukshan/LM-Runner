"""Windows desktop shortcut, Edge app window, background server launcher and icon."""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

import httpx

from . import config
from .utils import creation_flags

APP_ID = "LM Runner"


def desktop_dir() -> Path:
    if sys.platform == "win32":
        try:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            )
            value, _ = winreg.QueryValueEx(key, "Desktop")
            return Path(os.path.expandvars(value))
        except Exception:
            pass
    return Path.home() / "Desktop"


def start_menu_dir() -> Path:
    return Path(os.environ.get("APPDATA", str(Path.home()))) / (
        "Microsoft/Windows/Start Menu/Programs/Startup"
    )


def shortcut_path() -> Path:
    return desktop_dir() / f"{APP_ID}.lnk"


def autostart_path() -> Path:
    return start_menu_dir() / f"{APP_ID} Server.lnk"


def _pythonw() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe":
        candidate = exe.with_name("pythonw.exe")
        if candidate.exists():
            return str(candidate)
    return str(exe)


def _powershell(script: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=creation_flags(),
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except Exception as exc:
        return 1, str(exc)


def _create_lnk(path: Path, target: str, arguments: str, working_dir: str, icon: str, description: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    script = f"""
$ws = New-Object -ComObject WScript.Shell
$sc = $ws.CreateShortcut({_ps_quote(str(path))})
$sc.TargetPath = {_ps_quote(target)}
$sc.Arguments = {_ps_quote(arguments)}
$sc.WorkingDirectory = {_ps_quote(working_dir)}
$sc.IconLocation = {_ps_quote(icon)}
$sc.Description = {_ps_quote(description)}
$sc.WindowStyle = 7
$sc.Save()
"""
    code, output = _powershell(script)
    if code != 0 or not path.exists():
        raise RuntimeError(f"Could not create shortcut: {output.strip()}")


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def install_shortcut() -> dict:
    if sys.platform != "win32":
        raise RuntimeError("Desktop shortcuts are only supported on Windows")
    icon = ensure_icon()
    target = _pythonw()
    args = "-m lmrunner open"
    _create_lnk(
        shortcut_path(),
        target,
        args,
        str(config.HOME_DIR),
        str(icon),
        "LM Runner — local LLM studio, quantizer and agent",
    )
    from .store import get_store

    get_store().set_setting("desktop_shortcut_installed", True)
    return {"path": str(shortcut_path()), "target": target, "icon": str(icon)}


def remove_shortcut() -> dict:
    path = shortcut_path()
    if path.exists():
        path.unlink()
    from .store import get_store

    get_store().set_setting("desktop_shortcut_installed", False)
    return {"path": str(path), "removed": True}


def set_autostart(enabled: bool) -> dict:
    path = autostart_path()
    if enabled:
        icon = ensure_icon()
        _create_lnk(
            path,
            _pythonw(),
            "-m lmrunner serve --no-open --tray",
            str(config.HOME_DIR),
            str(icon),
            "Start the LM Runner background server at login",
        )
    else:
        if path.exists():
            path.unlink()
    from .store import get_store

    get_store().set_setting("autostart_installed", bool(enabled))
    return {"path": str(path), "enabled": bool(enabled)}


def _health_host(host: str) -> str:
    return "127.0.0.1" if host in {"0.0.0.0", "::"} else host


def server_url() -> str:
    from .store import get_store

    settings = get_store().get_settings()
    return f"http://{_health_host(str(settings.get('host') or '127.0.0.1'))}:{int(settings.get('port') or 8765)}"


def server_healthy(timeout: float = 1.5) -> bool:
    try:
        resp = httpx.get(f"{server_url()}/api/health", timeout=timeout)
        return resp.status_code == 200 and resp.json().get("ok")
    except Exception:
        return False


def spawn_server() -> subprocess.Popen:
    config.ensure_dirs()
    log = config.LOG_PATH.open("a", encoding="utf-8")
    log.write(f"\n\n=== starting server {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
    log.flush()
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    flags = 0
    if sys.platform == "win32":
        flags = 0x00000008 | 0x08000000  # DETACHED_PROCESS | CREATE_NO_WINDOW
    proc = subprocess.Popen(
        [_pythonw(), "-m", "lmrunner", "serve", "--no-open", "--tray"],
        cwd=str(config.HOME_DIR),
        stdout=log,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        env=env,
        close_fds=True,
        creationflags=flags,
    )
    try:
        config.PID_PATH.write_text(str(proc.pid), encoding="utf-8")
    except Exception:
        pass
    return proc


def wait_for_server(timeout: float = 90.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if server_healthy():
            return True
        time.sleep(0.5)
    return False


def find_edge() -> str | None:
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    found = shutil.which("msedge")
    if found:
        return found
    chrome = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
    ]
    for candidate in chrome:
        if candidate.exists():
            return str(candidate)
    return shutil.which("chrome")


def open_window() -> dict:
    url = server_url()
    edge = find_edge()
    if edge:
        profile = config.DATA_DIR / "browser-profile"
        profile.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            [
                edge,
                f"--app={url}",
                "--window-size=1480,940",
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--disable-features=msEdgeSidebarV2",
            ],
            close_fds=True,
        )
        return {"mode": "edge-app", "url": url}
    import webbrowser

    webbrowser.open(url)
    return {"mode": "browser", "url": url}


def open_app() -> dict:
    started = False
    if not server_healthy():
        spawn_server()
        started = True
        if not wait_for_server(90):
            raise RuntimeError(
                f"The LM Runner server did not start. Check the log at {config.LOG_PATH}"
            )
    result = open_window()
    result["started_server"] = started
    return result


def stop_server() -> dict:
    """Ask a locally running server to shut down using its PID file."""
    pid = None
    if config.PID_PATH.exists():
        try:
            pid = int(config.PID_PATH.read_text(encoding="utf-8").strip())
        except Exception:
            pid = None
    if not pid:
        return {"stopped": False, "reason": "No PID file found"}
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                creationflags=creation_flags(),
            )
        else:
            os.kill(pid, 15)
        config.PID_PATH.unlink(missing_ok=True)
        return {"stopped": True, "pid": pid}
    except Exception as exc:
        return {"stopped": False, "reason": str(exc), "pid": pid}


# ----------------------------------------------------------------------- icon
def ensure_icon() -> Path:
    config.ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    path = config.ASSETS_DIR / "lmrunner.ico"
    if path.exists() and path.stat().st_size > 1000:
        return path
    try:
        png = make_icon_png(256)
        ico = build_ico(png)
        path.write_bytes(ico)
    except Exception:
        path.write_bytes(b"")
    return path


def _inside_polygon(x: float, y: float, points: list[tuple[float, float]]) -> bool:
    inside = False
    j = len(points) - 1
    for i in range(len(points)):
        xi, yi = points[i]
        xj, yj = points[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def make_icon_png(size: int = 256) -> bytes:
    scale = 2
    s = size * scale
    pixels = bytearray(s * s * 4)
    # Colors (r, g, b, a)
    def blend(dst_idx, color):
        r, g, b, a = color
        if a <= 0:
            return
        af = a / 255
        dr, dg, db, da = pixels[dst_idx], pixels[dst_idx + 1], pixels[dst_idx + 2], pixels[dst_idx + 3]
        pixels[dst_idx] = int(r * af + dr * (1 - af))
        pixels[dst_idx + 1] = int(g * af + dg * (1 - af))
        pixels[dst_idx + 2] = int(b * af + db * (1 - af))
        pixels[dst_idx + 3] = min(255, int(a + da * (1 - af)))

    radius = s * 0.24
    inset = s * 0.04
    bolt = [
        (0.56, 0.14),
        (0.28, 0.54),
        (0.47, 0.54),
        (0.42, 0.86),
        (0.73, 0.44),
        (0.53, 0.44),
    ]
    bolt_px = [(x * s, y * s) for x, y in bolt]
    for y in range(s):
        for x in range(s):
            idx = (y * s + x) * 4
            # rounded square
            cx = min(max(x, inset + radius), s - inset - radius)
            cy = min(max(y, inset + radius), s - inset - radius)
            dist = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
            if dist <= radius:
                # diagonal gradient #0b1220 → #1e293b with cyan edge glow
                t = (x / s + y / s) / 2
                r = int(8 + 18 * t)
                g = int(15 + 30 * t)
                b = int(30 + 60 * t)
                edge = radius - dist
                if edge < s * 0.018:
                    glow = (1 - edge / (s * 0.018)) * 0.55
                    r = int(r * (1 - glow) + 34 * glow)
                    g = int(g * (1 - glow) + 211 * glow)
                    b = int(b * (1 - glow) + 238 * glow)
                blend(idx, (r, g, b, 255))
            # lightning bolt with gradient fill
            if _inside_polygon(x + 0.5, y + 0.5, bolt_px):
                t = (y / s)
                r = int(34 + 40 * t)
                g = int(211 + 20 * t)
                b = int(238)
                blend(idx, (r, g, b, 255))
            # small orbit dot
            ox, oy = s * 0.76, s * 0.24
            if (x - ox) ** 2 + (y - oy) ** 2 <= (s * 0.035) ** 2:
                blend(idx, (167, 139, 250, 255))

    # Downsample with a simple box filter.
    out = bytearray(size * size * 4)
    for y in range(size):
        for x in range(size):
            totals = [0, 0, 0, 0]
            for dy in range(scale):
                for dx in range(scale):
                    idx = ((y * scale + dy) * s + (x * scale + dx)) * 4
                    for c in range(4):
                        totals[c] += pixels[idx + c]
            out_idx = (y * size + x) * 4
            for c in range(4):
                out[out_idx + c] = totals[c] // (scale * scale)
    return encode_png(size, size, bytes(out))


def encode_png(width: int, height: int, rgba: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)
        raw.extend(rgba[y * stride : (y + 1) * stride])
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


def build_ico(png: bytes, size: int = 256) -> bytes:
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png), 22)
    return header + entry + png
