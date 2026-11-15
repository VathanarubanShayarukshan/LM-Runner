"""Central configuration and filesystem layout for LM Runner."""
from __future__ import annotations

import os
import sys
from pathlib import Path

VERSION = "0.1.0"
APP_NAME = "LM Runner"


def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    return Path(raw).expanduser().resolve() if raw else default


APP_ROOT = Path(__file__).resolve().parent.parent
HOME_DIR = _env_path("LMRUNNER_HOME", APP_ROOT)
DATA_DIR = _env_path("LMRUNNER_DATA", HOME_DIR / "data")
MODELS_DIR = _env_path("LMRUNNER_MODELS", HOME_DIR / "models")
WEB_DIR = HOME_DIR / "web"
SKILLS_DIR = HOME_DIR / "skills"
ASSETS_DIR = HOME_DIR / "assets"
LOGS_DIR = DATA_DIR / "logs"
TMP_DIR = DATA_DIR / "tmp"
BIN_DIR = DATA_DIR / "bin"
TOOLCHAIN_DIR = DATA_DIR / "toolchain"
WORKSPACE_DIR = DATA_DIR / "workspace"
KNOWLEDGE_DIR = DATA_DIR / "knowledge"
DB_PATH = DATA_DIR / "lmrunner.db"
LOG_PATH = LOGS_DIR / "server.log"
PID_PATH = DATA_DIR / "server.pid"

HOST_DEFAULT = "127.0.0.1"
PORT_DEFAULT = 8765

DEFAULT_SETTINGS: dict = {
    "host": HOST_DEFAULT,
    "port": PORT_DEFAULT,
    "api_key": "",
    "gpu_only": True,
    "context_size": 4096,
    "threads": 0,
    "max_tokens": 1024,
    "temperature": 0.7,
    "top_p": 0.95,
    "repeat_penalty": 1.05,
    "backend_preference": "auto",
    "hf_token": "",
    "web_search_provider": "duckduckgo",
    "web_search_api_key": "",
    "rag_top_k": 5,
    "rag_enabled": True,
    "agent_max_steps": 6,
    "providers": [],
    "allow_unsafe_download": False,
    "no_mmap": True,
    "auto_load_last": False,
    "last_model_id": "",
    "last_chat_id": "",
    "ui_key": "",
    "desktop_shortcut_installed": False,
    "autostart_installed": False,
    "quant_keep_intermediate": False,
    "conversion_outtype": "f16",
    # UI preferences (safe to change while the server runs)
    "theme": "system",
    "accent": "#24d4ee",
    "font_scale": 1.0,
    "ui_density": "comfortable",
    "show_timestamps": True,
    "chat_width": 900,
}


def ensure_dirs() -> None:
    for path in (
        HOME_DIR,
        DATA_DIR,
        MODELS_DIR,
        LOGS_DIR,
        TMP_DIR,
        BIN_DIR,
        TOOLCHAIN_DIR,
        WORKSPACE_DIR,
        KNOWLEDGE_DIR,
        SKILLS_DIR,
        ASSETS_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)


def resolve_models_dir() -> Path:
    return MODELS_DIR


def is_windows() -> bool:
    return sys.platform == "win32"


def exe(name: str) -> str:
    return f"{name}.exe" if is_windows() else name
