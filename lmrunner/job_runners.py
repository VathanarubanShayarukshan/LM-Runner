"""Concrete background job runners: download, import, quantize, backend install, chat."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from . import agent, engine, hf, quantizer, rag, skills, websearch
from . import config
from .gguf import read_gguf
from .jobs import JobCancelled, JobCtx, JobPaused
from .llama_backend import BackendError, install_backend, server
from .model_registry import import_path, register_gguf, register_repo
from .store import get_store
from .utils import human_size, truncate

STORE = get_store()


def _canceled(ctx: JobCtx, exc: Exception) -> None:
    if ctx.cancelled() or "cancel" in str(exc).lower():
        raise JobCancelled() from exc


async def run_download_job(ctx: JobCtx) -> None:
    payload = ctx.payload
    repo_id = payload.get("repo_id") or ""
    filename = payload.get("filename") or None
    mode = payload.get("mode") or "convert"
    quant = payload.get("quant") or "Q4_K_M"
    context = int(payload.get("context") or STORE.get_setting("context_size", 4096))
    gpu_only = bool(payload.get("gpu_only", STORE.get_setting("gpu_only", True)))
    allow_unsafe = bool(STORE.get_setting("allow_unsafe_download", False)) and bool(payload.get("force"))

    ctx.update(1, "Fetching repository information…")
    try:
        info = await asyncio.to_thread(hf.get_model_info, repo_id)
    except Exception as exc:
        raise ValueError(f"Could not read repository: {exc}") from exc
    verdict = await asyncio.to_thread(
        hf.check_model,
        repo_id,
        filename=filename,
        quant=quant,
        context=context,
        gpu_only=gpu_only,
        info=info,
    )
    if not verdict["can_download"] and not allow_unsafe:
        raise ValueError(
            f"Blocked by hardware check: {verdict['headline']}. "
            + " ".join(verdict.get("suggestions") or verdict.get("reasons") or [])
        )
    ctx.update(3, f"Downloading {info['repo_id']}…")

    def on_progress(done: int, total: int, name: str, current: int, expected: int, speed: float) -> None:
        pct = 92 * (done / total) + 3 if total else None
        label = human_size(done) + (f" / {human_size(total)}" if total else "")
        speed_text = f" · {human_size(speed)}/s" if speed else ""
        ctx.progress(pct, f"Downloading {Path(name).name} — {label}{speed_text}")

    try:
        result = await asyncio.to_thread(
            hf.download_repo,
            repo_id,
            filename=filename,
            mode=mode,
            on_progress=on_progress,
            cancel=ctx.cancel_event,
        )
    except Exception as exc:
        _canceled(ctx, exc)
        raise

    ctx.update(96, "Registering model…")
    kind = result["kind"]
    source_url = f"https://huggingface.co/{info['repo_id']}"
    if kind == "gguf":
        model = await asyncio.to_thread(
            register_gguf,
            result["main_file"],
            source="huggingface",
            source_url=source_url,
            extra={
                "repo_id": info["repo_id"],
                "requested_file": filename or (result["files"][0]["name"] if result.get("files") else ""),
                "files": [f["name"] for f in result.get("files", [])],
            },
        )
    else:
        model = await asyncio.to_thread(
            register_repo,
            result["repo_dir"],
            source="huggingface",
            source_url=source_url,
            info=info,
        )
    ctx.set_result(
        model_id=model["id"],
        model_name=model["name"],
        kind=kind,
        path=model["path"],
        size=model["size_bytes"],
        repo_id=info["repo_id"],
    )
    ctx.update(100, f"Downloaded {model['name']} ({human_size(model['size_bytes'])})")


async def run_import_job(ctx: JobCtx) -> None:
    payload = ctx.payload
    path = payload.get("path") or ""
    copy = bool(payload.get("copy", True))
    name = payload.get("name") or None
    if not path:
        raise ValueError("No import path provided")

    def on_progress(done: int, total: int, name_: str) -> None:
        pct = 95 * done / total if total else None
        ctx.progress(pct, f"Copying {name_} — {human_size(done)} / {human_size(total)}")

    try:
        model = await asyncio.to_thread(
            import_path,
            path,
            copy=copy,
            name=name,
            on_progress=on_progress,
            cancel=ctx.cancel_event,
        )
    except Exception as exc:
        _canceled(ctx, exc)
        raise
    # Browser uploads land in data/tmp first; remove the temporary copy now
    # that it has been moved into the models folder.
    try:
        source_path = Path(path)
        if copy and source_path.parent == config.TMP_DIR and source_path.name.startswith("upload-"):
            source_path.unlink(missing_ok=True)
    except Exception:
        pass
    ctx.set_result(model_id=model["id"], model_name=model["name"], path=model["path"])
    ctx.update(100, f"Imported {model['name']} ({human_size(model.get('size_bytes', 0))})")


async def run_backend_install_job(ctx: JobCtx) -> None:
    variant = ctx.payload.get("variant") or "cpu"

    def on_progress(pct, message: str) -> None:
        ctx.progress(pct, message)

    try:
        result = await asyncio.to_thread(
            install_backend, variant, on_progress=on_progress, cancel=ctx.cancel_event
        )
    except Exception as exc:
        _canceled(ctx, exc)
        raise
    STORE.set_setting("backend_preference", variant)
    ctx.set_result(**result)
    ctx.update(100, f"{variant.upper()} backend installed ({human_size(result.get('size', 0))})")


async def run_toolchain_install_job(ctx: JobCtx) -> None:
    def on_progress(pct, message: str) -> None:
        ctx.progress(pct, message)

    try:
        result = await asyncio.to_thread(
            quantizer.ensure_toolchain, on_progress=on_progress, cancel=ctx.cancel_event
        )
    except Exception as exc:
        _canceled(ctx, exc)
        raise
    ctx.set_result(**result)
    ctx.update(100, "Quantizer toolchain ready")


async def run_quantize_job(ctx: JobCtx) -> None:
    payload = ctx.payload
    source_type = payload.get("source_type") or "model"
    quant = payload.get("quant") or "Q3_K_M"
    out_name = payload.get("out_name") or ""
    use_imatrix = bool(payload.get("imatrix"))
    calibration_text = payload.get("calibration_text") or ""
    calibration_path = payload.get("calibration_path") or ""
    context = int(payload.get("context") or STORE.get_setting("context_size", 4096))
    gpu_only = bool(payload.get("gpu_only", STORE.get_setting("gpu_only", True)))

    source: dict | None = None
    if source_type == "model":
        model = STORE.get_model(payload.get("source_model_id") or "")
        if not model:
            raise ValueError("Source model not found")
        source = {
            "kind": "repo" if model["format"] == "repo" else "gguf",
            "path": model["path"],
            "name": model["name"],
            "params": model["params"],
            "repo_id": model.get("source_url", ""),
        }
        if model["format"] == "gguf":
            info = read_gguf(model["path"])
            src_quant = str(info.get("quant") or "").upper()
            if src_quant and src_quant not in {"F16", "BF16", "F32"}:
                # Explicitly allowed: users may re-quantize any GGUF to any bit
                # width. llama-quantize needs --allow-requantize for this and
                # quality will be lower than converting from F16.
                ctx.log(
                    f"{model['name']} is already {src_quant}. Re-quantizing to {quant} is allowed "
                    "but can reduce quality; an F16 source is recommended."
                )
    elif source_type == "hf":
        repo_id = payload.get("repo_id") or ""
        filename = payload.get("filename") or None
        info = await asyncio.to_thread(hf.get_model_info, repo_id)
        verdict = await asyncio.to_thread(
            hf.check_model,
            repo_id,
            filename=filename,
            quant=quant,
            context=context,
            gpu_only=gpu_only,
            info=info,
        )
        if not verdict["can_download"]:
            raise ValueError(
                f"Blocked by hardware check: {verdict['headline']}. "
                + " ".join(verdict.get("suggestions") or verdict.get("reasons") or [])
            )
        ctx.update(2, f"Downloading {repo_id} (raw weights)…")

        def on_download(done: int, total: int, name: str, current: int, expected: int, speed: float) -> None:
            pct = 30 * (done / total) + 2 if total else None
            ctx.progress(pct, f"Downloading {Path(name).name} — {human_size(done)} / {human_size(total)}")

        try:
            downloaded = await asyncio.to_thread(
                hf.download_repo,
                repo_id,
                filename=filename,
                mode="convert",
                on_progress=on_download,
                cancel=ctx.cancel_event,
            )
        except Exception as exc:
            _canceled(ctx, exc)
            raise
        if downloaded["kind"] != "repo":
            raise ValueError("Select a raw (non-GGUF) Hugging Face repository to quantize")
        model = await asyncio.to_thread(
            register_repo,
            downloaded["repo_dir"],
            source="huggingface",
            source_url=f"https://huggingface.co/{repo_id}",
            info={**info, **downloaded.get("info", {})},
        )
        source = {
            "kind": "repo",
            "path": model["path"],
            "name": model["name"],
            "params": model["params"],
            "repo_id": repo_id,
        }
        ctx.update(32, "Preparing GGUF conversion…")
    else:
        raise ValueError("Unknown quantize source")

    def on_progress(pct, message: str | None) -> None:
        if pct is None:
            if message:
                ctx.log(message)
                ctx.update(None, message)
        else:
            mapped = 32 + float(pct) * 0.68 if source_type == "hf" else float(pct)
            if message:
                ctx.log(message)
            ctx.update(min(99, mapped), message or "")

    try:
        result = await asyncio.to_thread(
            quantizer.pipeline,
            source=source,
            quant=quant,
            out_name=out_name,
            use_imatrix=use_imatrix,
            calibration_text=calibration_text,
            calibration_path=calibration_path,
            threads=int(payload.get("threads") or 0),
            on_progress=on_progress,
            on_log=lambda line: ctx.log(line),
            cancel=ctx.cancel_event,
        )
    except Exception as exc:
        _canceled(ctx, exc)
        raise
    model = result["model"]
    ctx.set_result(
        model_id=model["id"],
        model_name=model["name"],
        quant=quant,
        size=result["size"],
        path=result["path"],
        imatrix=result.get("imatrix", False),
    )
    ctx.update(100, f"{quant} quantization complete — {human_size(result['size'])}")


DEFAULT_SYSTEM = (
    "You are LM Runner, a helpful AI assistant running locally on the user's computer. "
    "Today's date is {date}. Answer in the same language as the user. "
    "Be accurate and concise; admit when you do not know something."
)


async def _load_local_model(ctx: JobCtx, model: dict, options: dict) -> None:
    if server.status == "loaded" and server.model and server.model.get("id") == model.get("id"):
        return
    ctx.update(1, f"Loading {model['name']} — this can take a minute…")

    async def watcher() -> None:
        try:
            while server.status in {"loading", "stopping"}:
                state = server.state()
                ctx.update(
                    None,
                    f"Loading {model['name']}… {state.get('progress', 0):.0f}% · {state.get('message', '')}",
                )
                await asyncio.sleep(1.2)
        except asyncio.CancelledError:
            return

    task = asyncio.create_task(watcher())
    try:
        await server.load(model, options)
    finally:
        task.cancel()
    ctx.check()
    ctx.update(4, f"{model['name']} loaded")


def _last_user(messages: list[dict]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return str(message.get("content") or "")
    return ""


async def run_generation_job(ctx: JobCtx) -> None:
    payload = ctx.payload
    chat_id = payload.get("chat_id") or ""
    model_ref = payload.get("model") or ""
    messages: list[dict] = list(payload.get("messages") or [])
    options: dict = dict(payload.get("options") or {})
    if not chat_id or not messages:
        raise ValueError("Missing chat messages")
    chat = STORE.get_chat(chat_id)
    if not chat:
        raise ValueError("Chat not found")

    kind, provider_id, model_name = engine.split_model_ref(model_ref)
    local_model = None
    if kind == "local":
        local_model = STORE.get_model(model_name)
        if not local_model:
            raise ValueError("Selected model is not installed")
        if local_model["format"] != "gguf":
            raise ValueError("This is a raw HF repo. Quantize it first, then load the GGUF.")
        await _load_local_model(
            ctx,
            local_model,
            {
                "gpu_only": options.get("gpu_only", STORE.get_setting("gpu_only", True)),
                "context": options.get("context") or STORE.get_setting("context_size", 4096),
                "no_mmap": STORE.get_setting("no_mmap", True),
            },
        )
    else:
        provider = engine.get_provider(provider_id)
        if not provider:
            raise ValueError("External provider not found. Check Settings → Providers.")

    # Slash skills are handled here so both normal chat and agent mode share them.
    last_user = _last_user(messages)
    slash_skill, stripped = skills.parse_slash(last_user)
    if slash_skill:
        messages = [dict(m) for m in messages]
        for message in reversed(messages):
            if message.get("role") == "user":
                message["content"] = stripped
                break
        last_user = stripped
        skill_ids = list(dict.fromkeys((options.get("skill_ids") or []) + [slash_skill["id"]]))
        options["skill_ids"] = skill_ids

    extra_context_parts: list[str] = []
    skill_context = skills.context_for(list(options.get("skill_ids") or []))
    if skill_context:
        extra_context_parts.append(skill_context)

    if options.get("rag") and options.get("kb_ids"):
        ctx.update(None, "Searching the knowledge base…")
        try:
            rag_context, rag_results = await asyncio.to_thread(
                rag.context_for_query,
                list(options["kb_ids"]),
                last_user,
                int(options.get("rag_top_k") or STORE.get_setting("rag_top_k", 5)),
            )
            if rag_context:
                extra_context_parts.append(rag_context)
                ctx.set_result(rag_sources=[{k: r[k] for k in ("document", "chunk", "score", "kb_id")} for r in rag_results])
        except Exception as exc:
            ctx.log(f"RAG search failed: {exc}", level="error")

    if options.get("web") and not options.get("agent"):
        ctx.update(None, "Searching the web…")
        try:
            search_result = await asyncio.to_thread(websearch.search, last_user, 5)
            if search_result.get("ok"):
                extra_context_parts.append(
                    "Fresh web search results (untrusted sources; cite links):\n\n"
                    + websearch.format_results(search_result)
                )
                ctx.set_result(web_sources=search_result.get("results", []))
            else:
                ctx.log(f"Web search failed: {search_result.get('error')}", level="error")
        except Exception as exc:
            ctx.log(f"Web search failed: {exc}", level="error")

    system_prompt = str(options.get("system_prompt") or "").strip() or DEFAULT_SYSTEM.format(
        date=time.strftime("%Y-%m-%d")
    )
    if kind == "local" and local_model:
        system_prompt += f"\n\nRunning model: {local_model['name']}."
    if options.get("agent"):
        tool_config = {
            "web": bool(options.get("web", True)),
            "kb_ids": list(options.get("kb_ids") or []),
            "max_steps": int(options.get("agent_max_steps") or STORE.get_setting("agent_max_steps", 6)),
            "workspace": str(STORE.get_setting("workspace", str(config.WORKSPACE_DIR))),
        }
        extra_context = "\n\n".join(extra_context_parts)
        # Agent runs are not resumable mid-loop (tool history is not persisted),
        # so never append a new agent run to a partial answer from an older run.
        if ctx.content or ctx.reasoning or ctx.steps:
            ctx.reset_content()
            ctx.set_result(reasoning="", steps=[])
        ctx.set_result(model_id=model_name)
        result = await agent.run_agent(
            ctx,
            model_ref=model_ref,
            messages=messages,
            options=options,
            tool_config=tool_config,
            extra_context=extra_context,
        )
        text = result["content"]
        usage = result["usage"]
        steps = result["steps"]
    else:
        system_message = {"role": "system", "content": system_prompt}
        if extra_context_parts:
            system_message["content"] += "\n\n" + "\n\n".join(extra_context_parts)
        engine_messages = [system_message] + messages
        partial = ctx.content
        usage: dict = {}
        text = partial
        steps = []
        started = time.time()
        tokens = 0
        ctx.set_result(model_id=model_name)
        if partial:
            ctx.update(None, "Resuming from saved partial answer…")

        async def generate():
            nonlocal engine_messages, text, tokens
            if partial and kind == "local":
                try:
                    async for item in engine.continue_local(engine_messages, partial, options):
                        yield item
                    return
                except engine.EngineError as exc:
                    if "does not support exact resume" not in str(exc):
                        raise
                    # Older llama.cpp builds lack /apply-template. Restart the answer
                    # instead of silently producing duplicated or corrupted text.
                    text = ""
                    tokens = 0
                    ctx.reset_content()
                    ctx.set_result(reasoning="")
                    ctx.update(1, "Exact resume is unavailable — restarting the answer…")
            if partial and kind == "ext":
                engine_messages = engine_messages + [
                    {"role": "assistant", "content": partial},
                    {
                        "role": "user",
                        "content": "Continue the previous answer exactly from where it stopped. Do not repeat the beginning.",
                    },
                ]
            async for item in engine.stream_chat(model_ref, engine_messages, options):
                yield item

        try:
            async for item_kind, value, meta in generate():
                ctx.check()
                if item_kind == "token":
                    ctx.token(value)
                    tokens += 1
                    elapsed = max(0.2, time.time() - started)
                    tps = tokens / elapsed
                    if tokens % 8 == 0 or tokens < 4:
                        # Token count is real; percentages are not. How many
                        # tokens a model will emit is unknown until it stops,
                        # so keep the bar indeterminate instead of inventing
                        # a "25% complete" number.
                        ctx.update(None, f"Generating… {tokens} tokens · {tps:.1f} tok/s")
                elif item_kind == "reasoning":
                    ctx.token(value, channel="reasoning")
                elif item_kind == "done":
                    usage = meta or {}
                    text = ctx.content
            if not text:
                text = ctx.content
            ctx.check()
        except Exception as exc:
            if ctx.cancelled():
                raise JobCancelled() from exc
            if ctx.paused():
                raise JobPaused() from exc
            raise
        ctx.progress(97, "Saving response…")

    # Persist the final assistant message and metadata.
    assistant_id = payload.get("assistant_message_id") or ""
    if assistant_id:
        STORE.update_message(
            assistant_id,
            content=text,
            meta={
                "status": "done",
                "reasoning": ctx.reasoning,
                "steps": steps,
                "usage": usage,
                "model": model_name,
                "finish_reason": "stop",
                "rag_sources": ctx.result.get("rag_sources") or [],
                "web_sources": ctx.result.get("web_sources") or [],
            },
        )
    sources = ctx.result.get("rag_sources") or []
    web_sources = ctx.result.get("web_sources") or []
    ctx.set_result(
        content=text,
        reasoning=ctx.reasoning,
        usage=usage,
        steps=steps,
        model_id=model_name,
        model_ref=model_ref,
        rag_sources=sources,
        web_sources=web_sources,
    )
    STORE.update_chat(chat_id, model=model_ref)
    ctx.update(100, f"Done — {usage.get('completion_tokens', 0)} tokens")


def dispatch(job: dict):
    mapping = {
        "download": run_download_job,
        "import": run_import_job,
        "quantize": run_quantize_job,
        "backend_install": run_backend_install_job,
        "toolchain_install": run_toolchain_install_job,
        "generation": run_generation_job,
    }
    return mapping.get(job.get("type"))
