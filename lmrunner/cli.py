"""Command line interface for LM Runner."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import httpx

from . import config, desktop
from .utils import human_duration, human_size


def _configure_console() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _url() -> str:
    return desktop.server_url()


def _headers() -> dict:
    from .store import get_store

    key = str(get_store().get_setting("api_key", "") or "")
    return {"X-API-Key": key} if key else {}


def _get(path: str, **params):
    with httpx.Client(timeout=60) as client:
        resp = client.get(f"{_url()}{path}", params=params, headers=_headers())
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail")
        except Exception:
            detail = resp.text
        raise SystemExit(f"Error {resp.status_code}: {detail}")
    return resp.json()


def _post(path: str, payload: dict | None = None):
    with httpx.Client(timeout=None) as client:
        resp = client.post(f"{_url()}{path}", json=payload or {}, headers=_headers())
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail")
        except Exception:
            detail = resp.text
        raise SystemExit(f"Error {resp.status_code}: {detail}")
    return resp.json()


def ensure_server(auto_start: bool = True) -> str:
    if desktop.server_healthy():
        return _url()
    if not auto_start:
        raise SystemExit(f"LM Runner server is not running at {_url()}. Start it with `lmrunner serve`.")
    print("Starting LM Runner server in the background…")
    desktop.spawn_server()
    if not desktop.wait_for_server(90):
        raise SystemExit(f"Server failed to start. See {config.LOG_PATH}")
    return _url()


def _progress_bar(pct: float, width: int = 28) -> str:
    pct = max(0.0, min(100.0, float(pct or 0)))
    filled = int(width * pct / 100)
    return "[" + "#" * filled + "-" * (width - filled) + f"] {pct:5.1f}%"


def wait_job(job_id: str, label: str = "Job", print_logs: bool = True) -> dict:
    last_message = ""
    last_pct = -1
    while True:
        data = _get(f"/api/jobs/{job_id}")
        job = data.get("job", {})
        status = job.get("status")
        pct = float(job.get("progress") or 0)
        message = job.get("message") or ""
        if pct != last_pct or message != last_message:
            line = f"\r{_progress_bar(pct)} {message[:90]}"
            print(line.ljust(120), end="", flush=True)
            last_pct, last_message = pct, message
        if status in {"done", "error", "canceled", "paused", "interrupted"}:
            print()
            if status == "done":
                result = (data.get("raw") or {}).get("result") or {}
                print(f"✔ {label} completed")
                return result
            if status == "paused":
                print(f"⏸ {label} paused. Resume: lmrunner jobs resume {job_id}")
            elif status == "interrupted":
                print(f"⏸ {label} interrupted. Resume: lmrunner jobs resume {job_id}")
            elif status == "error":
                print(f"✖ {label} failed: {job.get('error') or message}")
            else:
                print(f"✖ {label} canceled")
            raise SystemExit(1)
        time.sleep(1.0)


_NO_CONSOLE = False


def _ensure_std_streams() -> None:
    """pythonw.exe has no console: give logging/print a real file to write to."""
    global _NO_CONSOLE
    if sys.stdout is not None and sys.stderr is not None:
        return
    config.ensure_dirs()
    _NO_CONSOLE = True
    if sys.stdout is None:
        sys.stdout = config.LOG_PATH.open("a", encoding="utf-8", buffering=1)
    if sys.stderr is None:
        sys.stderr = config.LOG_PATH.open("a", encoding="utf-8", buffering=1)


def cmd_serve(args) -> int:
    import logging

    import uvicorn

    config.ensure_dirs()
    _ensure_std_streams()
    handlers: list[logging.Handler] = [logging.FileHandler(config.LOG_PATH, encoding="utf-8")]
    if sys.stderr is not None and not _NO_CONSOLE:
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.WARNING),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )
    if args.api_key is not None:
        from .store import get_store

        get_store().set_setting("api_key", args.api_key)
    config.PID_PATH.write_text(str(os.getpid()), encoding="utf-8")
    print(f"LM Runner {config.VERSION}")
    print(f"  Local UI:  http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}")
    print(f"  API docs:  http://127.0.0.1:{args.port}/docs")
    print(f"  Models:    {config.MODELS_DIR}")
    print("Press Ctrl+C to stop. Background jobs continue while the server runs.")
    try:
        if args.reload:
            uvicorn.run(
                "lmrunner.api:app",
                host=args.host,
                port=args.port,
                reload=True,
                log_level=args.log_level,
            )
            return 0

        from .api import app

        server = uvicorn.Server(
            uvicorn.Config(app, host=args.host, port=args.port, log_level=args.log_level)
        )
        use_tray = args.tray
        if use_tray is None:
            # pythonw / detached background launches have no console: show a
            # notification-area icon so the user can reopen or quit the app.
            use_tray = sys.platform == "win32" and _NO_CONSOLE
        tray_icon = None
        if use_tray and sys.platform == "win32":
            try:
                from .tray import TrayIcon, default_icon_path

                def _tray_open() -> None:
                    try:
                        desktop.open_window()
                    except Exception as exc:
                        logging.getLogger("lmrunner.tray").warning("Could not open app window: %s", exc)

                def _tray_models() -> None:
                    try:
                        os.startfile(str(config.MODELS_DIR))
                    except Exception as exc:
                        logging.getLogger("lmrunner.tray").warning("Could not open models folder: %s", exc)

                def _tray_quit() -> None:
                    server.should_exit = True

                tray_icon = TrayIcon(
                    icon_path=default_icon_path(),
                    on_open=_tray_open,
                    on_models=_tray_models,
                    on_quit=_tray_quit,
                )
                if not tray_icon.start():
                    logging.getLogger("lmrunner.tray").warning(
                        "System tray icon could not be created"
                    )
                    tray_icon = None
                else:
                    print("  Tray:      LM Runner is running in the notification area")
            except Exception as exc:
                logging.getLogger("lmrunner.tray").warning("Tray icon unavailable: %s", exc)
                tray_icon = None
        try:
            server.run()
        finally:
            if tray_icon is not None:
                tray_icon.stop()
    finally:
        config.PID_PATH.unlink(missing_ok=True)
    return 0


def cmd_open(args) -> int:
    try:
        result = desktop.open_app()
    except Exception as exc:
        raise SystemExit(str(exc))
    print(f"Opened {result.get('url')} ({result.get('mode')})")
    return 0


def cmd_stop(args) -> int:
    result = desktop.stop_server()
    print(json.dumps(result, indent=2))
    return 0 if result.get("stopped") else 1


def cmd_status(args) -> int:
    try:
        data = _get("/api/system")
    except SystemExit:
        print(f"Server: stopped ({_url()})")
        return 1
    hw = data.get("hardware", {})
    backend = data.get("backend", {})
    print(f"LM Runner {data.get('version')}")
    print(f"Server:  running at {_url()}")
    print(f"CPU:     {hw.get('cpu')}")
    print(f"RAM:     {hw.get('ram_total_gb')} GB")
    print(f"GPU:     {hw.get('gpu') or 'none'} ({hw.get('vram_total_gb', 0)} GB VRAM)")
    print(f"Backends:{', '.join(b['variant'] for b in data.get('backends', [])) or ' none'}")
    print(f"Model:   {backend.get('model_name') or 'none'} ({backend.get('status')})")
    print(f"Models:  {data.get('stats', {}).get('models', 0)}")
    return 0


def cmd_models(args) -> int:
    ensure_server()
    if args.action == "list":
        data = _get("/api/models")
        if not data.get("models"):
            print("No models installed.")
            return 0
        for model in data["models"]:
            flag = "●" if model.get("loaded") else " "
            print(
                f"{flag} {model['id'][:14]:14} {model['name'][:42]:42} "
                f"{model.get('quant') or model.get('format'):8} {model.get('size_human', ''):>9}"
            )
        return 0
    if args.action == "import":
        if not args.path:
            raise SystemExit("models import needs a path")
        job = _post("/api/models/import", {"path": args.path, "copy": not args.link, "name": args.name})["job"]
        wait_job(job["id"], "Import")
        return 0
    if args.action == "remove":
        if not args.id:
            raise SystemExit("models remove needs a model id")
        with httpx.Client(timeout=60) as client:
            resp = client.delete(
                f"{_url()}/api/models/{args.id}",
                params={"delete_files": args.delete_files},
                headers=_headers(),
            )
        if resp.status_code >= 400:
            raise SystemExit(resp.text)
        print("Removed.")
        return 0
    if args.action == "load":
        if not args.id:
            raise SystemExit("models load needs a model id")
        print("Loading (this may take a while)…")
        data = _post(
            f"/api/models/{args.id}/load",
            {"gpu_only": args.gpu_only, "context": args.context},
        )
        print(json.dumps(data.get("backend", {}), indent=2))
        return 0
    if args.action == "unload":
        if not args.id:
            raise SystemExit("models unload needs a model id")
        _post(f"/api/models/{args.id}/unload", {})
        print("Unloaded.")
        return 0
    if args.action == "export":
        if not args.id:
            raise SystemExit("models export needs a model id")
        print("Creating zip…")
        data = _post(f"/api/models/{args.id}/export", {})
        print(f"{data.get('path')} ({human_size(data.get('size'))})")
        return 0
    raise SystemExit("Unknown models action")


def cmd_search(args) -> int:
    ensure_server()
    data = _get("/api/hf/search", q=args.query, limit=args.limit, gguf_only=args.gguf)
    for model in data.get("models", []):
        tag = "GGUF" if model.get("gguf") else "repo"
        print(
            f"{model['id'][:70]:70} {tag:4} ↓{model.get('downloads', 0):>9,} "
            f"♥{model.get('likes', 0):>5}"
        )
    return 0


def cmd_pull(args) -> int:
    ensure_server()
    if args.url_or_repo.startswith("http") or "/" in args.url_or_repo:
        try:
            parsed = _post("/api/hf/resolve", {"url": args.url_or_repo})
            repo_id = parsed["repo_id"]
            filename = args.file or parsed.get("filename")
        except SystemExit:
            repo_id = args.url_or_repo
            filename = args.file
    else:
        raise SystemExit("Use a Hugging Face URL or org/repo id")
    check = _get("/api/hf/check", id=repo_id, filename=filename or "", quant=args.quant)
    verdict = check.get("verdict", {})
    print(f"Hardware check: {verdict.get('headline')}")
    print(f"  {verdict.get('required_gb')} GB needed · {verdict.get('speed')}")
    if not verdict.get("can_download") and not args.force:
        print("Blocked. Use --force with allow_unsafe_download enabled in Settings to override.")
        return 1
    payload = {
        "repo_id": repo_id,
        "filename": filename,
        "mode": args.mode,
        "quant": args.quant,
        "force": args.force,
    }
    data = _post("/api/hf/download", payload)
    result = wait_job(data["job"]["id"], "Download")
    model = result.get("model_name")
    print(f"Model: {model} ({human_size(result.get('size'))})")
    return 0


def cmd_quantize(args) -> int:
    ensure_server()
    payload: dict = {
        "quant": args.quant,
        "out_name": args.name or "",
        "imatrix": args.imatrix,
        "calibration_path": args.calibration or "",
    }
    if args.source.startswith("http") or ("/" in args.source and not Path(args.source).exists()):
        parsed = _post("/api/hf/resolve", {"url": args.source})
        payload.update({"source_type": "hf", "repo_id": parsed["repo_id"]})
    else:
        model = None
        models = _get("/api/models").get("models", [])
        for candidate in models:
            if candidate["id"] == args.source or candidate["name"] == args.source or candidate["path"] == args.source:
                model = candidate
                break
        if not model:
            raise SystemExit("Local model not found. Use a model id or an HF URL.")
        payload.update({"source_type": "model", "source_model_id": model["id"]})
    print(f"Quantizing to {args.quant}… (first run installs the toolchain)")
    data = _post("/api/quantize", payload)
    result = wait_job(data["job"]["id"], "Quantize")
    print(f"Created {result.get('model_name')} ({human_size(result.get('size'))})")
    return 0


def cmd_jobs(args) -> int:
    ensure_server()
    if args.action == "list":
        data = _get("/api/jobs", limit=args.limit)
        for job in data.get("jobs", []):
            print(
                f"{job['id'][:18]:18} {job['type']:12} {job['status']:11} "
                f"{job['progress']:5.1f}%  {job['title'][:42]}"
            )
        return 0
    if not args.id:
        raise SystemExit("This jobs action needs a job id")
    if args.action == "show":
        data = _get(f"/api/jobs/{args.id}")
        print(json.dumps(data.get("job"), indent=2, ensure_ascii=False)[:12000])
        return 0
    if args.action == "pause":
        job = _post(f"/api/jobs/{args.id}/pause")["job"]
        print(f"{job['status']}: {job['message']}")
        return 0
    if args.action == "resume":
        job = _post(f"/api/jobs/{args.id}/resume")["job"]
        print(f"{job['status']}: {job['message']}")
        wait_job(job["id"], "Job")
        return 0
    if args.action == "cancel":
        job = _post(f"/api/jobs/{args.id}/cancel")["job"]
        print(f"{job['status']}: {job['message']}")
        return 0
    raise SystemExit("Unknown jobs action")


def cmd_backend(args) -> int:
    ensure_server()
    if args.action == "status":
        data = _get("/api/system")
        print(json.dumps({"backends": data.get("backends"), "toolchain": data.get("toolchain")}, indent=2))
        return 0
    if args.action == "install":
        variant = args.variant or "cpu"
        data = _post("/api/backend/install", {"variant": variant})
        wait_job(data["job"]["id"], f"Backend {variant}")
        print("Installed.")
        return 0
    if args.action == "toolchain":
        data = _post("/api/backend/toolchain/install", {})
        wait_job(data["job"]["id"], "Toolchain")
        print("Installed.")
        return 0
    raise SystemExit("Unknown backend action")


def cmd_desktop(args) -> int:
    if args.action == "install":
        print(json.dumps(desktop.install_shortcut(), indent=2))
    elif args.action == "remove":
        print(json.dumps(desktop.remove_shortcut(), indent=2))
    elif args.action == "open":
        return cmd_open(args)
    elif args.action == "autostart":
        print(json.dumps(desktop.set_autostart(bool(args.on)), indent=2))
    elif args.action == "icon":
        print(desktop.ensure_icon())
    else:
        raise SystemExit("Unknown desktop action")
    return 0


def _stream_completion(model_id: str, messages: list[dict], max_tokens: int = 1024) -> str:
    payload = {
        "model": model_id,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.7,
        "stream": True,
    }
    out = []
    with httpx.Client(timeout=None) as client:
        with client.stream(
            "POST", f"{_url()}/v1/chat/completions", json=payload, headers=_headers()
        ) as resp:
            if resp.status_code >= 400:
                raise SystemExit(f"Error {resp.status_code}: {resp.read().decode(errors='replace')}")
            for line in resp.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except Exception:
                    continue
                if obj.get("error"):
                    raise SystemExit(str(obj["error"]))
                for choice in obj.get("choices", []) or []:
                    text = (choice.get("delta") or {}).get("content")
                    if text:
                        out.append(text)
                        print(text, end="", flush=True)
    print()
    return "".join(out)


def cmd_chat(args) -> int:
    ensure_server()
    models = _get("/v1/models").get("data", [])
    if not models:
        raise SystemExit("No GGUF model installed. Run `lmrunner pull ...` first.")
    model_id = args.model
    if not model_id:
        loaded = _get("/api/system").get("backend", {}).get("model_id")
        model_id = loaded or models[0]["id"]
    messages: list[dict] = []
    print(f"Chatting with {model_id}. Type /exit to quit, /clear to reset.")
    while True:
        try:
            text = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            continue
        if text in {"/exit", "/quit"}:
            return 0
        if text == "/clear":
            messages = []
            print("(history cleared)")
            continue
        messages.append({"role": "user", "content": text})
        print("ai> ", end="", flush=True)
        reply = _stream_completion(model_id, messages, args.max_tokens)
        messages.append({"role": "assistant", "content": reply})


def cmd_run(args) -> int:
    ensure_server()
    models = _get("/v1/models").get("data", [])
    model_id = args.model
    if not model_id:
        model_id = _get("/api/system").get("backend", {}).get("model_id") or (models[0]["id"] if models else "")
    if not model_id:
        raise SystemExit("No model installed")
    messages = [
        {"role": "system", "content": "You are a helpful local AI assistant."},
        {"role": "user", "content": args.prompt},
    ]
    _stream_completion(model_id, messages, args.max_tokens)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lmrunner", description="LM Runner — local LLM studio, quantizer and agent")
    parser.add_argument("--version", action="version", version=f"LM Runner {config.VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Run the web server / API")
    serve.add_argument("--host", default=config.HOST_DEFAULT)
    serve.add_argument("--port", type=int, default=config.PORT_DEFAULT)
    serve.add_argument("--api-key", default=None)
    serve.add_argument("--no-open", action="store_true")
    serve.add_argument("--reload", action="store_true")
    serve.add_argument("--log-level", default="warning")
    serve.add_argument(
        "--tray", dest="tray", action="store_true", default=None,
        help="Show a Windows notification-area icon (default: on for background launches)",
    )
    serve.add_argument("--no-tray", dest="tray", action="store_false", help=argparse.SUPPRESS)
    serve.set_defaults(func=cmd_serve)

    open_cmd = sub.add_parser("open", help="Open the desktop app window")
    open_cmd.set_defaults(func=cmd_open)
    sub.add_parser("start", help=argparse.SUPPRESS).set_defaults(func=cmd_open)

    stop = sub.add_parser("stop", help="Stop the background server")
    stop.set_defaults(func=cmd_stop)
    status = sub.add_parser("status", help="Show server and hardware status")
    status.set_defaults(func=cmd_status)

    models = sub.add_parser("models", help="Manage installed models")
    models.add_argument("action", choices=["list", "import", "remove", "load", "unload", "export"])
    models.add_argument("--id")
    models.add_argument("--path")
    models.add_argument("--name")
    models.add_argument("--link", action="store_true", help="Register in place instead of copying")
    models.add_argument("--delete-files", action="store_true")
    models.add_argument("--gpu-only", action="store_true", default=None)
    models.add_argument("--context", type=int, default=4096)
    models.set_defaults(func=cmd_models)

    search = sub.add_parser("search", help="Search Hugging Face")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=20)
    search.add_argument("--gguf", action="store_true")
    search.set_defaults(func=cmd_search)

    pull = sub.add_parser("pull", help="Download a Hugging Face repo or GGUF")
    pull.add_argument("url_or_repo")
    pull.add_argument("--file")
    pull.add_argument("--mode", choices=["convert", "full"], default="convert")
    pull.add_argument("--quant", default="Q4_K_M")
    pull.add_argument("--force", action="store_true")
    pull.set_defaults(func=cmd_pull)

    quant = sub.add_parser("quantize", help="Quantize an HF repo or F16 GGUF")
    quant.add_argument("source", help="Local model id, GGUF path, or HF URL")
    quant.add_argument("--quant", default="Q3_K_M")
    quant.add_argument("--name")
    quant.add_argument("--imatrix", action="store_true")
    quant.add_argument("--calibration")
    quant.set_defaults(func=cmd_quantize)

    jobs = sub.add_parser("jobs", help="Inspect and control background jobs")
    jobs.add_argument("action", choices=["list", "show", "pause", "resume", "cancel"])
    jobs.add_argument("id", nargs="?")
    jobs.add_argument("--limit", type=int, default=20)
    jobs.set_defaults(func=cmd_jobs)

    backend = sub.add_parser("backend", help="Install llama.cpp binaries / quantizer toolchain")
    backend.add_argument("action", choices=["status", "install", "toolchain"])
    backend.add_argument("variant", nargs="?", choices=["cpu", "vulkan", "cuda", "toolchain"])
    backend.set_defaults(func=cmd_backend)

    desktop_cmd = sub.add_parser("desktop", help="Desktop shortcut and app window")
    desktop_cmd.add_argument("action", choices=["install", "remove", "open", "autostart", "icon"])
    desktop_cmd.add_argument("on", nargs="?", default="on", choices=["on", "off"])
    desktop_cmd.set_defaults(func=cmd_desktop)

    chat = sub.add_parser("chat", help="Interactive terminal chat")
    chat.add_argument("model", nargs="?")
    chat.add_argument("--max-tokens", type=int, default=1024)
    chat.set_defaults(func=cmd_chat)

    run = sub.add_parser("run", help="One-shot prompt")
    run.add_argument("prompt")
    run.add_argument("--model")
    run.add_argument("--max-tokens", type=int, default=1024)
    run.set_defaults(func=cmd_run)

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_console()
    _ensure_std_streams()
    config.ensure_dirs()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    except SystemExit:
        raise
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
