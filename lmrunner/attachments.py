"""Chat attachments: save uploaded files, extract text for the prompt."""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

from . import config
from .store import new_id
from .utils import human_size, slugify

UPLOAD_DIR = config.DATA_DIR / "uploads"
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_TEXT_CHARS = 120_000
TEXT_SUFFIXES = {
    ".txt",
    ".md",
    ".markdown",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".csv",
    ".tsv",
    ".html",
    ".htm",
    ".xml",
    ".css",
    ".sql",
    ".sh",
    ".bat",
    ".ps1",
    ".java",
    ".c",
    ".cpp",
    ".h",
    ".hpp",
    ".rs",
    ".go",
    ".rb",
    ".php",
    ".tex",
    ".log",
    ".pdf",
    ".docx",
}


def _dir() -> Path:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    return UPLOAD_DIR


def _safe_name(name: str) -> str:
    base = Path(name or "file").name
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", base).strip(" .")
    return cleaned[:120] or "file"


def _meta_path(attachment_id: str) -> Path:
    return _dir() / f"{attachment_id}.json"


def _text_path(attachment_id: str) -> Path:
    return _dir() / f"{attachment_id}.txt"


def _public(meta: dict) -> dict:
    return {
        key: meta.get(key)
        for key in ("id", "name", "size", "chars", "kind", "created_at")
        if key in meta
    }


def save_bytes(name: str, data: bytes) -> dict:
    if not data:
        raise ValueError("Empty file")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"File is larger than {human_size(MAX_FILE_BYTES)}")
    attachment_id = new_id("a_")
    safe = _safe_name(name)
    path = _dir() / f"{attachment_id}_{safe}"
    path.write_bytes(data)
    suffix = path.suffix.lower()
    text = ""
    kind = "file"
    if suffix in TEXT_SUFFIXES:
        try:
            from . import rag

            text = rag.extract_text(path)
            kind = "text"
        except Exception as exc:  # pragma: no cover - extraction is best effort
            text = f"[Could not extract text: {exc}]"
    elif suffix.startswith(".png") or suffix in {".jpg", ".jpeg", ".webp", ".gif", ".bmp"}:
        kind = "image"
        text = "[Image attachment — this build does not send images to the model.]"
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS] + "\n\n[Attachment truncated]"
    if text:
        _text_path(attachment_id).write_text(text, encoding="utf-8")
    meta = {
        "id": attachment_id,
        "name": safe,
        "size": len(data),
        "chars": len(text),
        "kind": kind,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "stored": str(path),
    }
    _meta_path(attachment_id).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return _public(meta)


def get(attachment_id: str) -> dict | None:
    path = _meta_path(str(attachment_id or ""))
    if not path.exists():
        return None
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(meta, dict) or not meta.get("id"):
        return None
    return meta


def resolve(ids: list[str] | None) -> list[dict]:
    result = []
    for attachment_id in ids or []:
        meta = get(str(attachment_id))
        if meta:
            result.append(_public(meta))
    return result


def prompt_block(attachments: list[dict] | None) -> str:
    blocks: list[str] = []
    budget = MAX_TEXT_CHARS
    for item in attachments or []:
        attachment_id = str(item.get("id") or "")
        if not attachment_id:
            continue
        meta = get(attachment_id)
        if not meta:
            continue
        text_path = _text_path(attachment_id)
        text = ""
        if text_path.exists():
            try:
                text = text_path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                text = ""
        if not text:
            continue
        if len(text) > budget:
            text = text[:budget] + "\n\n[Attachment truncated]"
        budget -= min(len(text), budget)
        blocks.append(f'<attachment name="{meta.get("name", "file")}">\n{text}\n</attachment>')
        if budget <= 0:
            break
    return "\n\n".join(blocks)


def message_content(message: dict) -> str:
    """Return the model-facing content of a stored message (attachments included)."""
    content = str(message.get("content") or "")
    meta = message.get("meta") or {}
    block = prompt_block(meta.get("attachments") or [])
    if block:
        return f"{content}\n\nAttached files:\n{block}" if content else block
    return content


def delete(attachment_id: str, *, delete_file: bool = True) -> bool:
    meta = get(attachment_id)
    if not meta:
        return False
    if delete_file:
        try:
            Path(meta.get("stored") or "").unlink(missing_ok=True)
        except OSError:
            pass
        try:
            _text_path(attachment_id).unlink(missing_ok=True)
        except OSError:
            pass
    _meta_path(attachment_id).unlink(missing_ok=True)
    return True


def cleanup_orphans(keep_ids: set[str] | None = None) -> int:
    """Best-effort cleanup used by tests/maintenance; not called automatically."""
    if not UPLOAD_DIR.exists():
        return 0
    keep = keep_ids or set()
    removed = 0
    for path in UPLOAD_DIR.iterdir():
        stem = path.stem.split("_")[0] if path.suffix == ".json" else path.stem[:18]
        if stem not in keep and time.time() - path.stat().st_mtime > 7 * 86400:
            if path.is_file():
                path.unlink(missing_ok=True)
                removed += 1
    return removed
