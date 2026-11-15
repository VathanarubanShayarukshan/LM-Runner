"""OpenAI-compatible API for local and external models."""
from __future__ import annotations

import json
import time
import uuid

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import engine
from .llama_backend import BackendError, server
from .store import get_store
from .utils import estimate_tokens

router = APIRouter(prefix="/v1")


def _resolve_ref(model: str) -> str:
    model = (model or "").strip()
    if model.startswith(("local:", "ext:")):
        return model
    store = get_store()
    record = store.get_model(model)
    if record:
        return f"local:{record['id']}"
    providers = store.get_setting("providers", []) or []
    for provider in providers:
        models = provider.get("models") or []
        if isinstance(models, str):
            models = [m.strip() for m in models.split(",")]
        if model in models:
            return f"ext:{provider.get('id')}|{model}"
    return f"local:{model}"


async def _ensure_ready(ref: str, body: dict) -> None:
    kind, target, _ = engine.parse_model_ref(ref)
    if kind != "local":
        return
    store = get_store()
    model = store.get_model(target)
    if not model:
        raise HTTPException(404, f"Model not found: {target}")
    if model["format"] != "gguf":
        raise HTTPException(400, "The selected model is not a GGUF file")
    settings = store.get_settings()
    try:
        await server.ensure_loaded(
            model,
            {
                "gpu_only": bool(body.get("gpu_only", settings.get("gpu_only", True))),
                "context": int(body.get("context") or settings.get("context_size") or 4096),
                "threads": int(settings.get("threads") or 0),
                "no_mmap": bool(settings.get("no_mmap", True)),
            },
        )
    except BackendError as exc:
        raise HTTPException(409, str(exc)) from exc


def _options(body: dict) -> dict:
    return {
        "temperature": body.get("temperature", 0.7),
        "top_p": body.get("top_p", 0.95),
        "max_tokens": body.get("max_tokens") or body.get("max_completion_tokens") or 1024,
        "repeat_penalty": body.get("repeat_penalty", 1.05),
        "stop": body.get("stop"),
        "seed": body.get("seed"),
    }


@router.get("/models")
async def v1_models():
    data = engine.list_available_models()
    created = int(time.time())
    items = []
    for model in data["local"]:
        items.append(
            {
                "id": model["id"],
                "object": "model",
                "created": created,
                "owned_by": "lm-runner-local",
                "permission": [],
                "root": model["id"],
                "parent": None,
            }
        )
    for model in data["external"]:
        items.append(
            {
                "id": model["id"],
                "object": "model",
                "created": created,
                "owned_by": f"lm-runner-external:{model.get('provider_id')}",
                "permission": [],
                "root": model["id"],
                "parent": None,
            }
        )
    return {"object": "list", "data": items}


@router.post("/chat/completions")
async def chat_completions(request: Request):
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(400, "Invalid JSON body") from exc
    model = str(body.get("model") or "")
    if not model:
        raise HTTPException(400, "model is required")
    ref = _resolve_ref(model)
    await _ensure_ready(ref, body)
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise HTTPException(400, "messages must be a non-empty array")
    clean_messages = []
    for message in messages:
        role = str(message.get("role") or "user")
        if role == "tool":
            role = "user"
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", "")) if isinstance(part, dict) else str(part)
                for part in content
            )
        clean_messages.append({"role": role, "content": str(content or "")})
    options = _options(body)
    stream = bool(body.get("stream"))
    completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created = int(time.time())

    if not stream:
        try:
            content = ""
            usage = {}
            reasoning = ""
            async for event in engine.stream_chat(ref, clean_messages, options):
                if event["type"] == "token":
                    if event.get("channel") == "reasoning":
                        reasoning += event["text"]
                    else:
                        content += event["text"]
                else:
                    usage = event.get("usage") or {}
            if not usage:
                usage = {
                    "prompt_tokens": estimate_tokens("\n".join(m["content"] for m in clean_messages)),
                    "completion_tokens": estimate_tokens(content),
                    "total_tokens": 0,
                }
                usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
            message = {"role": "assistant", "content": content}
            if reasoning:
                message["reasoning_content"] = reasoning
            return {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": "stop",
                    }
                ],
                "usage": usage,
            }
        except Exception as exc:
            raise HTTPException(500, str(exc)) from exc

    include_usage = bool((body.get("stream_options") or {}).get("include_usage"))

    async def generate():
        first = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
        }
        yield f"data: {json.dumps(first)}\n\n"
        usage = {}
        try:
            async for event in engine.stream_chat(ref, clean_messages, options):
                if event["type"] == "token":
                    delta = {"content": event["text"]}
                    if event.get("channel") == "reasoning":
                        delta = {"reasoning_content": event["text"]}
                    chunk = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                else:
                    usage = event.get("usage") or {}
        except Exception as exc:
            error = {"error": {"message": str(exc), "type": "server_error"}}
            yield f"data: {json.dumps(error)}\n\n"
            yield "data: [DONE]\n\n"
            return
        final = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }
        yield f"data: {json.dumps(final)}\n\n"
        if include_usage and usage:
            usage_chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [],
                "usage": usage,
            }
            yield f"data: {json.dumps(usage_chunk)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/completions")
async def completions(request: Request):
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(400, "Invalid JSON body") from exc
    model = str(body.get("model") or "")
    prompt = body.get("prompt")
    if isinstance(prompt, list):
        prompt = prompt[0] if prompt else ""
    prompt = str(prompt or "")
    if not model or not prompt:
        raise HTTPException(400, "model and prompt are required")
    ref = _resolve_ref(model)
    await _ensure_ready(ref, body)
    options = _options(body)
    stream = bool(body.get("stream"))
    completion_id = f"cmpl-{uuid.uuid4().hex[:24]}"
    created = int(time.time())
    if not stream:
        try:
            content = ""
            usage = {}
            async for event in engine.stream_chat(ref, [{"role": "user", "content": prompt}], options):
                if event["type"] == "token":
                    content += event["text"]
                else:
                    usage = event.get("usage") or {}
            return {
                "id": completion_id,
                "object": "text_completion",
                "created": created,
                "model": model,
                "choices": [{"text": content, "index": 0, "logprobs": None, "finish_reason": "stop"}],
                "usage": usage,
            }
        except Exception as exc:
            raise HTTPException(500, str(exc)) from exc

    async def generate():
        try:
            async for event in engine.stream_chat(ref, [{"role": "user", "content": prompt}], options):
                if event["type"] == "token":
                    chunk = {
                        "id": completion_id,
                        "object": "text_completion",
                        "created": created,
                        "model": model,
                        "choices": [{"text": event["text"], "index": 0, "logprobs": None, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
        except Exception as exc:
            yield f"data: {json.dumps({'error': {'message': str(exc)}})}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")


@router.post("/embeddings")
async def embeddings(request: Request):
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(400, "Invalid JSON body") from exc
    ref = _resolve_ref(str(body.get("model") or ""))
    kind, target, _ = engine.parse_model_ref(ref)
    if kind != "local":
        raise HTTPException(400, "Embeddings are only supported for local llama.cpp models")
    model = get_store().get_model(target)
    if not model:
        raise HTTPException(404, "Model not found")
    try:
        await server.ensure_loaded(model, {})
    except BackendError as exc:
        raise HTTPException(409, str(exc)) from exc
    async with httpx.AsyncClient(timeout=None) as client:
        resp = await client.post(f"{server.base_url}/v1/embeddings", json=body)
    try:
        return JSONResponse(resp.json(), status_code=resp.status_code)
    except Exception:
        return JSONResponse({"error": resp.text}, status_code=resp.status_code)
