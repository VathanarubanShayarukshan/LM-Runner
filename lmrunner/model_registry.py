"""Register, import, inspect and remove local models."""
from __future__ import annotations

import json
import re
import shutil
import threading
from pathlib import Path

from . import config
from .gguf import read_gguf
from .store import get_store
from .utils import human_size, repo_slug, slugify, utcnow, write_json


def _shards(path: Path) -> list[Path]:
    match = re.match(r"^(.*)-\d{5}-of-\d{5}\.gguf$", path.name, re.I)
    if not match:
        return [path]
    prefix = match.group(1)
    pattern = re.compile(rf"^{re.escape(prefix)}-\d{{5}}-of-\d{{5}}\.gguf$", re.I)
    return sorted([p for p in path.parent.iterdir() if p.is_file() and pattern.match(p.name)])


def total_size(path: Path) -> int:
    path = Path(path)
    if path.is_file():
        if path.suffix.lower() == ".gguf":
            return sum(p.stat().st_size for p in _shards(path))
        return path.stat().st_size
    total = 0
    for child in path.rglob("*"):
        try:
            if child.is_file():
                total += child.stat().st_size
        except OSError:
            continue
    return total


def register_gguf(
    path: str | Path,
    *,
    source: str = "local",
    source_url: str = "",
    name: str | None = None,
    extra: dict | None = None,
) -> dict:
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError(f"GGUF file not found: {path}")
    info = read_gguf(path)
    if info.get("error") and "Not a GGUF" in str(info.get("error")):
        raise ValueError(f"Not a valid GGUF file: {info['error']}")
    store = get_store()
    existing = store.get_model_by_path(str(path))
    size = total_size(path)
    display_name = name or info.get("name") or path.stem
    manifest = {
        "format": "gguf",
        "path": str(path),
        "main_file": str(path),
        "name": display_name,
        "quant": info.get("quant") or "",
        "arch": info.get("arch") or "",
        "context_length": info.get("context_length") or 0,
        "params": info.get("params") or 0,
        "size_bytes": size,
        "source": source_url or source,
        "gguf": info,
        **(extra or {}),
    }
    data = {
        "name": display_name,
        "path": str(path),
        "format": "gguf",
        "quant": info.get("quant") or "",
        "size_bytes": size,
        "params": info.get("params") or 0,
        "arch": info.get("arch") or "",
        "context_length": info.get("context_length") or 0,
        "source": source,
        "source_url": source_url,
        "status": "ready",
        "manifest": manifest,
    }
    if existing:
        model = store.update_model(existing["id"], **data) or existing
    else:
        model = store.add_model(data)
    manifest["id"] = model["id"]
    # Keep a portable manifest next to the model (only inside our models dir).
    try:
        if config.MODELS_DIR in path.parents:
            write_json(path.parent / "model.json", manifest)
    except Exception:
        pass
    return model


def register_repo(
    folder: str | Path,
    *,
    source: str = "huggingface",
    source_url: str = "",
    info: dict | None = None,
    name: str | None = None,
) -> dict:
    folder = Path(folder).resolve()
    if not folder.is_dir():
        raise ValueError(f"Model folder not found: {folder}")
    info = info or {}
    store = get_store()
    existing = store.get_model_by_path(str(folder))
    config_data = info.get("config") or {}
    if not config_data:
        cfg = folder / "config.json"
        if cfg.exists():
            try:
                config_data = json.loads(cfg.read_text(encoding="utf-8"))
            except Exception:
                config_data = {}
    params = int(info.get("params") or 0)
    if not params:
        weight_bytes = sum(
            p.stat().st_size
            for p in folder.rglob("*.safetensors")
            if p.is_file()
        )
        params = int(weight_bytes / 2) if weight_bytes else 0
    arch = str(config_data.get("model_type") or config_data.get("architectures", [""])[0] if config_data else "")
    context = int(
        config_data.get("max_position_embeddings")
        or config_data.get("max_sequence_length")
        or config_data.get("n_positions")
        or 0
    )
    size = total_size(folder)
    manifest = {
        "format": "repo",
        "path": str(folder),
        "main_file": str(folder),
        "name": name or info.get("repo_id") or folder.name,
        "quant": "",
        "arch": arch,
        "context_length": context,
        "params": params,
        "size_bytes": size,
        "source": source,
        "source_url": source_url,
        "config": config_data,
        "params_human": human_size(params * 2) if params else "",
    }
    data = {
        "name": manifest["name"],
        "path": str(folder),
        "format": "repo",
        "quant": "",
        "size_bytes": size,
        "params": params,
        "arch": arch,
        "context_length": context,
        "source": source,
        "source_url": source_url,
        "status": "ready",
        "manifest": manifest,
    }
    if existing:
        model = store.update_model(existing["id"], **data) or existing
    else:
        model = store.add_model(data)
    manifest["id"] = model["id"]
    try:
        if config.MODELS_DIR in folder.parents:
            write_json(folder / "model.json", manifest)
    except Exception:
        pass
    return model


def import_path(
    path: str | Path,
    *,
    copy: bool = True,
    name: str | None = None,
    on_progress=None,
    cancel: threading.Event | None = None,
) -> dict:
    source = Path(path).expanduser().resolve()
    if not source.exists():
        raise ValueError(f"Path not found: {source}")

    if source.is_file():
        if source.suffix.lower() != ".gguf":
            raise ValueError("Import a .gguf file or a model folder")
        dest_file = source
        if copy and config.MODELS_DIR not in source.parents:
            folder = config.MODELS_DIR / "gguf" / slugify(name or source.stem)
            folder.mkdir(parents=True, exist_ok=True)
            dest_file = folder / source.name
            _copy_file(source, dest_file, on_progress, cancel)
        return register_gguf(dest_file, source="import", name=name, extra={"imported_from": str(source)})

    # Directory: find GGUF main files or a raw HF repo.
    ggufs = [p for p in source.glob("*.gguf") if p.is_file() and "mmproj" not in p.name.lower()]
    root_ggufs = [
        p
        for p in ggufs
        if not re.search(r"-\d{5}-of-\d{5}\.gguf$", p.name, re.I)
    ]
    if root_ggufs:
        main = max(root_ggufs, key=lambda p: p.stat().st_size)
        dest_dir = source
        if copy and config.MODELS_DIR not in source.parents:
            dest_dir = config.MODELS_DIR / "gguf" / slugify(name or source.name)
            _copy_tree(source, dest_dir, on_progress, cancel)
            main = dest_dir / main.name
        return register_gguf(
            main,
            source="import",
            name=name,
            extra={"imported_from": str(source)},
        )
    if (source / "config.json").exists():
        dest_dir = source
        if copy and config.MODELS_DIR not in source.parents:
            dest_dir = config.MODELS_DIR / "repos" / slugify(name or source.name)
            _copy_tree(source, dest_dir, on_progress, cancel)
        return register_repo(dest_dir, source="import", name=name, info={"repo_id": name or source.name})
    raise ValueError("Folder has no .gguf file or config.json — not a recognized model")


def _copy_file(src: Path, dest: Path, on_progress, cancel) -> None:
    total = src.stat().st_size
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    done = 0
    with src.open("rb") as r, tmp.open("wb") as w:
        while True:
            if cancel is not None and cancel.is_set():
                raise RuntimeError("Import canceled")
            chunk = r.read(4 * 1024 * 1024)
            if not chunk:
                break
            w.write(chunk)
            done += len(chunk)
            if on_progress:
                on_progress(done, total, src.name)
    tmp.replace(dest)


def _copy_tree(src: Path, dest: Path, on_progress, cancel) -> None:
    files = [p for p in src.rglob("*") if p.is_file()]
    total = sum(p.stat().st_size for p in files)
    done = 0
    for file in files:
        if cancel is not None and cancel.is_set():
            raise RuntimeError("Import canceled")
        rel = file.relative_to(src)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with file.open("rb") as r, target.open("wb") as w:
            while True:
                if cancel is not None and cancel.is_set():
                    raise RuntimeError("Import canceled")
                chunk = r.read(4 * 1024 * 1024)
                if not chunk:
                    break
                w.write(chunk)
                done += len(chunk)
                if on_progress:
                    on_progress(done, total, str(rel))


def delete_model(model_id: str, delete_files: bool = False) -> dict:
    store = get_store()
    model = store.get_model(model_id)
    if not model:
        raise ValueError("Model not found")
    removed = False
    if delete_files:
        path = Path(model["path"])
        try:
            if config.MODELS_DIR in path.parents or path == config.MODELS_DIR:
                if path.is_file() and path.suffix.lower() == ".gguf":
                    for shard in _shards(path):
                        shard.unlink(missing_ok=True)
                    manifest = path.parent / "model.json"
                    manifest.unlink(missing_ok=True)
                    if not any(path.parent.iterdir()):
                        path.parent.rmdir()
                elif path.is_dir():
                    shutil.rmtree(path)
                removed = True
        except Exception as exc:
            raise ValueError(f"Could not remove model files: {exc}") from exc
    store.delete_model(model_id)
    return {"id": model_id, "removed_files": removed}


def scan_models_dir() -> int:
    """Register portable model.json manifests found under models/."""
    store = get_store()
    known = {m["path"] for m in store.list_models()}
    count = 0
    for manifest_path in config.MODELS_DIR.rglob("model.json"):
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            path = Path(data.get("main_file") or data.get("path") or manifest_path.parent)
            if not path.exists():
                continue
            if str(path) in known:
                continue
            if data.get("format") == "repo":
                model = register_repo(path, source="scan", info={"repo_id": data.get("name")})
            else:
                model = register_gguf(path, source="scan", name=data.get("name"))
            # Preserve the original id when possible.
            if data.get("id") and model:
                store.update_model(model["id"], manifest={**data, "id": model["id"]})
            count += 1
        except Exception:
            continue
    return count


def model_files(model: dict) -> list[str]:
    path = Path(model["path"])
    if model["format"] == "gguf" and path.is_file():
        return [str(p) for p in _shards(path)]
    if path.is_dir():
        return [str(p) for p in path.rglob("*") if p.is_file()]
    return [str(path)] if path.exists() else []


def export_zip(model_id: str, dest: Path | None = None) -> dict:
    import zipfile

    store = get_store()
    model = store.get_model(model_id)
    if not model:
        raise ValueError("Model not found")
    files = model_files(model)
    if not files:
        raise ValueError("No files found for this model")
    dest = dest or (config.DATA_DIR / "exports" / f"{slugify(model['name'])}.zip")
    dest.parent.mkdir(parents=True, exist_ok=True)
    root = Path(model["path"])
    base = root.parent if root.is_file() else root
    manifest = {**model.get("manifest", {}), "id": model["id"], "name": model["name"]}
    manifest_path = base / "model.json"
    try:
        if config.MODELS_DIR in base.parents:
            write_json(manifest_path, manifest)
    except Exception:
        pass
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for file in files:
            file_path = Path(file)
            try:
                zf.write(file_path, file_path.relative_to(base))
            except Exception:
                continue
        if manifest_path.exists():
            zf.write(manifest_path, "model.json")
    return {"path": str(dest), "size": dest.stat().st_size, "files": len(files)}
