"""Unified chat streaming for local llama-server models and external providers."""
from __future__ import annotations

import json
import time
from typing import AsyncIterator

import httpx

from .events import bus
from .llama_backend import BackendError, server
from .store import get_store
from .utils import estimate_tokens

COMMON_STOPS = ["<|im_end|>", "<|eot_id|>", "<|endoftext|>", "</s>", "<|end|>", "<|eot|>"]


class EngineError(RuntimeError):
    pass


def providers() -> list[dict]:
    data = get_store().get_setting("providers", [])
    if not isinstance(data, list):
        return []
    return [p for p in data if isinstance(p, dict) and p.get("id")]


def get_provider(provider_id: str) -> dict | None:
    for provider in providers():
        if provider.get("id") == provider_id:
            return provider
    return None


def split_model_ref(ref: str) -> tuple[str, str, str]:
    """Return (kind, provider_id, model) from `local:<id>` or `ext:<provider>:<model>`."""
    ref = (ref or "").strip()
    if ref.startswith("ext:"):
        parts = ref.split(":", 2)
        if len(parts) == 3:
            return "ext", parts[1], parts[2]
        return "ext", "", ref[4:]
    if ref.startswith("local:"):
        return "local", "", ref[6:]
    return "local", "", ref


def _auth_headers(provider: dict) -> dict:
    key = str(provider.get("api_key") or "").strip()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if provider.get("type") == "openrouter":
        headers.setdefault("HTTP-Referer", "http://localhost")
        headers.setdefault("X-Title", "LM Runner")
    return headers


def _openai_url(provider: dict) -> str:
    base = str(provider.get("base_url") or "").rstrip("/")
    if not base:
        base = "https://api.openai.com"
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return base + "/chat/completions"
    if "/v1/" in base:
        return base.rstrip("/") + "/chat/completions"
    return base + "/v1/chat/completions"


def _apply_timings(meta: dict, timings: dict, elapsed: float) -> None:
    """Prefer llama-server's own eval timings so prompt processing is excluded."""
    try:
        predicted_ms = float(timings.get("predicted_ms") or 0)
        predicted_n = int(timings.get("predicted_n") or 0)
        prompt_ms = float(timings.get("prompt_ms") or 0)
        prompt_n = int(timings.get("prompt_n") or 0)
    except (TypeError, ValueError):
        predicted_ms = predicted_n = prompt_n = 0
        prompt_ms = 0.0
    if predicted_ms > 0 and predicted_n > 0:
        meta["seconds"] = round(predicted_ms / 1000, 2)
        meta["tok_per_sec"] = round(predicted_n / (predicted_ms / 1000), 1)
        meta["prompt_seconds"] = round(prompt_ms / 1000, 2)
        meta["prompt_tokens"] = prompt_n or meta.get("prompt_tokens") or 0
        meta["completion_tokens"] = predicted_n
        meta["total_tokens"] = meta["prompt_tokens"] + predicted_n
    else:
        meta["seconds"] = round(elapsed, 2)
        meta["tok_per_sec"] = round(meta.get("completion_tokens", 0) / elapsed, 1)


def _usage_from_openai(data: dict, messages: list[dict], text: str) -> dict:
    usage = data.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    if not prompt_tokens:
        prompt_tokens = sum(estimate_tokens(m.get("content", "")) for m in messages)
    if not completion_tokens:
        completion_tokens = estimate_tokens(text)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


async def _sse_json_stream(
    url: str,
    headers: dict,
    payload: dict,
    *,
    timeout: float | None = None,
) -> AsyncIterator[dict]:
    timeout_obj = httpx.Timeout(connect=20.0, read=timeout, write=30.0, pool=20.0)
    async with httpx.AsyncClient(timeout=timeout_obj, follow_redirects=True) as client:
        async with client.stream("POST", url, headers=headers, json=payload) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", errors="replace")
                raise EngineError(f"Provider returned HTTP {resp.status_code}: {body[:600]}")
            async for line in resp.aiter_lines():
                if not line:
                    continue
                line = line.strip()
                if line.startswith(":"):
                    continue
                if line.startswith("data:"):
                    data = line[5:].strip()
                elif line.startswith("{"):
                    data = line
                else:
                    continue
                if not data:
                    continue
                if data == "[DONE]":
                    break
                try:
                    yield json.loads(data)
                except json.JSONDecodeError:
                    continue


async def stream_local(
    messages: list[dict],
    options: dict | None = None,
) -> AsyncIterator[tuple[str, str, dict | None]]:
    """Yield (kind, value, meta) where kind is token/reasoning/done."""
    options = options or {}
    try:
        state = server.require_loaded()
    except BackendError as exc:
        raise EngineError(str(exc)) from exc
    payload = {
        "model": state.get("model_name") or "local-model",
        "messages": messages,
        "temperature": float(options.get("temperature", 0.7)),
        "top_p": float(options.get("top_p", 0.95)),
        "max_tokens": int(options.get("max_tokens") or 1024),
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if options.get("stop"):
        payload["stop"] = options["stop"]
    if options.get("repeat_penalty"):
        payload["repeat_penalty"] = float(options["repeat_penalty"])
    url = f"{server.base_url}/v1/chat/completions"
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    usage: dict = {}
    timings: dict = {}
    started = time.time()
    try:
        async for data in _sse_json_stream(url, {"Content-Type": "application/json"}, payload, timeout=None):
            if data.get("usage"):
                usage = data["usage"]
            if data.get("timings"):
                timings = data["timings"]
            for choice in data.get("choices", []) or []:
                delta = choice.get("delta") or {}
                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if reasoning:
                    reasoning_parts.append(reasoning)
                    yield "reasoning", reasoning, None
                content = delta.get("content")
                if content:
                    text_parts.append(content)
                    yield "token", content, None
                if choice.get("finish_reason"):
                    pass
            if data.get("error"):
                raise EngineError(str(data["error"]))
    except httpx.HTTPError as exc:
        raise EngineError(f"Lost connection to llama-server: {exc}") from exc
    text = "".join(text_parts)
    meta = _usage_from_openai({"usage": usage}, messages, text)
    _apply_timings(meta, timings, max(0.001, time.time() - started))
    meta["model"] = state.get("model_name") or "local"
    yield "done", "", meta


async def stream_openai(
    provider: dict,
    model: str,
    messages: list[dict],
    options: dict | None = None,
) -> AsyncIterator[tuple[str, str, dict | None]]:
    options = options or {}
    payload = {
        "model": model,
        "messages": messages,
        "temperature": float(options.get("temperature", 0.7)),
        "top_p": float(options.get("top_p", 0.95)),
        "max_tokens": int(options.get("max_tokens") or 1024),
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if options.get("stop"):
        payload["stop"] = options["stop"]
    headers = _auth_headers(provider)
    url = _openai_url(provider)
    text_parts: list[str] = []
    usage: dict = {}
    started = time.time()
    try:
        async for data in _sse_json_stream(url, headers, payload, timeout=None):
            if data.get("usage"):
                usage = data["usage"]
            if data.get("error"):
                raise EngineError(str(data["error"]))
            for choice in data.get("choices", []) or []:
                delta = choice.get("delta") or {}
                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if reasoning:
                    yield "reasoning", reasoning, None
                content = delta.get("content")
                if content:
                    text_parts.append(content)
                    yield "token", content, None
    except httpx.HTTPStatusError as exc:
        raise EngineError(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise EngineError(f"Could not reach {provider.get('name') or 'provider'}: {exc}") from exc
    text = "".join(text_parts)
    meta = _usage_from_openai({"usage": usage}, messages, text)
    elapsed = max(0.001, time.time() - started)
    meta["seconds"] = round(elapsed, 2)
    meta["tok_per_sec"] = round(meta["completion_tokens"] / elapsed, 1)
    meta["model"] = model
    yield "done", "", meta


def _anthropic_messages(messages: list[dict]) -> tuple[str, list[dict]]:
    system_parts = []
    result = []
    for message in messages:
        role = message.get("role")
        content = str(message.get("content") or "")
        if role == "system":
            system_parts.append(content)
        elif role in {"user", "assistant"}:
            result.append({"role": role, "content": content})
    # Anthropic requires alternating turns; merge consecutive roles.
    merged: list[dict] = []
    for message in result:
        if merged and merged[-1]["role"] == message["role"]:
            merged[-1]["content"] += "\n\n" + message["content"]
        else:
            merged.append(message)
    return "\n\n".join(system_parts), merged


async def stream_anthropic(
    provider: dict,
    model: str,
    messages: list[dict],
    options: dict | None = None,
) -> AsyncIterator[tuple[str, str, dict | None]]:
    options = options or {}
    system, converted = _anthropic_messages(messages)
    payload = {
        "model": model,
        "messages": converted,
        "max_tokens": int(options.get("max_tokens") or 1024),
        "temperature": float(options.get("temperature", 0.7)),
        "stream": True,
    }
    if system:
        payload["system"] = system
    base = str(provider.get("base_url") or "https://api.anthropic.com").rstrip("/")
    url = base + ("/messages" if base.endswith("/v1") else "/v1/messages")
    headers = {
        "content-type": "application/json",
        "x-api-key": str(provider.get("api_key") or ""),
        "anthropic-version": "2023-06-01",
    }
    text_parts: list[str] = []
    usage = {}
    async for data in _sse_json_stream(url, headers, payload, timeout=None):
        event_type = data.get("type")
        if event_type == "content_block_delta":
            delta = data.get("delta") or {}
            if delta.get("type") == "text_delta" and delta.get("text"):
                text_parts.append(delta["text"])
                yield "token", delta["text"], None
        elif event_type == "message_delta":
            usage = {**usage, **(data.get("usage") or {})}
        elif event_type == "error":
            raise EngineError(str(data.get("error")))
    text = "".join(text_parts)
    meta = {
        "prompt_tokens": int(usage.get("input_tokens") or 0),
        "completion_tokens": int(usage.get("output_tokens") or 0),
        "total_tokens": int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0),
        "model": model,
    }
    if not meta["prompt_tokens"]:
        meta["prompt_tokens"] = sum(estimate_tokens(m.get("content", "")) for m in messages)
    if not meta["completion_tokens"]:
        meta["completion_tokens"] = estimate_tokens(text)
    meta["total_tokens"] = meta["prompt_tokens"] + meta["completion_tokens"]
    yield "done", "", meta


def _gemini_contents(messages: list[dict]) -> tuple[dict | None, list[dict]]:
    system = None
    contents = []
    for message in messages:
        role = message.get("role")
        content = str(message.get("content") or "")
        if role == "system":
            system = {"parts": [{"text": content}]}
        elif role == "assistant":
            contents.append({"role": "model", "parts": [{"text": content}]})
        else:
            contents.append({"role": "user", "parts": [{"text": content}]})
    return system, contents


async def stream_gemini(
    provider: dict,
    model: str,
    messages: list[dict],
    options: dict | None = None,
) -> AsyncIterator[tuple[str, str, dict | None]]:
    options = options or {}
    system, contents = _gemini_contents(messages)
    base = str(provider.get("base_url") or "https://generativelanguage.googleapis.com").rstrip("/")
    if base.endswith("/v1beta"):
        base = base[:-7]
    url = f"{base}/v1beta/models/{model}:streamGenerateContent"
    payload = {
        "contents": contents,
        "generationConfig": {
            "temperature": float(options.get("temperature", 0.7)),
            "topP": float(options.get("top_p", 0.95)),
            "maxOutputTokens": int(options.get("max_tokens") or 1024),
        },
    }
    if system:
        payload["systemInstruction"] = system
    headers = {"Content-Type": "application/json"}
    api_key = str(provider.get("api_key") or "")
    if api_key:
        headers["x-goog-api-key"] = api_key
    text_parts: list[str] = []
    usage = {}
    async for data in _sse_json_stream(url, headers, payload, timeout=None):
        if data.get("error"):
            raise EngineError(str(data["error"]))
        if data.get("usageMetadata"):
            usage = data["usageMetadata"]
        for candidate in data.get("candidates", []) or []:
            for part in (candidate.get("content") or {}).get("parts", []) or []:
                text = part.get("text")
                if text:
                    text_parts.append(text)
                    yield "token", text, None
    text = "".join(text_parts)
    meta = {
        "prompt_tokens": int(usage.get("promptTokenCount") or 0),
        "completion_tokens": int(usage.get("candidatesTokenCount") or 0),
        "total_tokens": int(usage.get("totalTokenCount") or 0),
        "model": model,
    }
    if not meta["prompt_tokens"]:
        meta["prompt_tokens"] = sum(estimate_tokens(m.get("content", "")) for m in messages)
    if not meta["completion_tokens"]:
        meta["completion_tokens"] = estimate_tokens(text)
    if not meta["total_tokens"]:
        meta["total_tokens"] = meta["prompt_tokens"] + meta["completion_tokens"]
    yield "done", "", meta


async def stream_chat(
    model_ref: str,
    messages: list[dict],
    options: dict | None = None,
) -> AsyncIterator[tuple[str, str, dict | None]]:
    kind, provider_id, model = split_model_ref(model_ref)
    if kind == "ext":
        provider = get_provider(provider_id)
        if not provider:
            raise EngineError("External provider not found. Check Settings → Providers.")
        provider_type = str(provider.get("type") or "openai").lower()
        if provider_type == "anthropic":
            generator = stream_anthropic(provider, model, messages, options)
        elif provider_type == "gemini":
            generator = stream_gemini(provider, model, messages, options)
        else:
            generator = stream_openai(provider, model, messages, options)
        async for item in generator:
            yield item
        return
    async for item in stream_local(messages, options):
        yield item


async def complete_chat(
    model_ref: str,
    messages: list[dict],
    options: dict | None = None,
    provider_override: dict | None = None,
) -> dict:
    """Non-streaming completion used by the agent decision loop and provider tests."""
    options = options or {}
    kind, provider_id, model = split_model_ref(model_ref)
    if kind == "local":
        state = server.require_loaded()
        payload = {
            "model": state.get("model_name") or "local-model",
            "messages": messages,
            "temperature": float(options.get("temperature", 0.7)),
            "top_p": float(options.get("top_p", 0.95)),
            "max_tokens": int(options.get("max_tokens") or 1024),
            "stream": False,
        }
        if options.get("repeat_penalty"):
            payload["repeat_penalty"] = float(options["repeat_penalty"])
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(connect=20, read=None, write=30, pool=10)) as client:
                resp = await client.post(
                    f"{server.base_url}/v1/chat/completions",
                    json=payload,
                    headers={"Content-Type": "application/json"},
                )
                if resp.status_code >= 400:
                    raise EngineError(f"llama-server HTTP {resp.status_code}: {resp.text[:500]}")
                data = resp.json()
        except httpx.HTTPError as exc:
            raise EngineError(f"llama-server request failed: {exc}") from exc
        text = ""
        reasoning = ""
        for choice in data.get("choices", []) or []:
            message = choice.get("message") or {}
            text += message.get("content") or ""
            reasoning += message.get("reasoning_content") or ""
        usage = _usage_from_openai(data, messages, text)
        return {"content": text, "reasoning": reasoning, "usage": usage, "raw": data}

    provider = provider_override or get_provider(provider_id)
    if not provider:
        raise EngineError("External provider not found")
    provider_type = str(provider.get("type") or "openai").lower()
    if provider_type in {"anthropic", "gemini"}:
        # Reuse the streaming implementation and collect the output.
        parts = []
        usage = {}
        generator = (
            stream_anthropic(provider, model, messages, options)
            if provider_type == "anthropic"
            else stream_gemini(provider, model, messages, options)
        )
        async for kind, value, meta in generator:
            if kind == "token":
                parts.append(value)
            elif kind == "done" and meta:
                usage = meta
        return {"content": "".join(parts), "reasoning": "", "usage": usage}
    payload = {
        "model": model,
        "messages": messages,
        "temperature": float(options.get("temperature", 0.7)),
        "top_p": float(options.get("top_p", 0.95)),
        "max_tokens": int(options.get("max_tokens") or 1024),
        "stream": False,
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(connect=20, read=None, write=30, pool=10)) as client:
        resp = await client.post(_openai_url(provider), headers=_auth_headers(provider), json=payload)
        if resp.status_code >= 400:
            raise EngineError(f"Provider HTTP {resp.status_code}: {resp.text[:500]}")
        data = resp.json()
    text = ""
    reasoning = ""
    for choice in data.get("choices", []) or []:
        message = choice.get("message") or {}
        text += message.get("content") or ""
        reasoning += message.get("reasoning_content") or ""
    return {"content": text, "reasoning": reasoning, "usage": _usage_from_openai(data, messages, text)}


async def continue_local(
    messages: list[dict],
    partial: str,
    options: dict | None = None,
) -> AsyncIterator[tuple[str, str, dict | None]]:
    """Continue a paused generation using a raw prompt + prefilled assistant text."""
    options = options or {}
    state = server.require_loaded()
    prompt = None
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(f"{server.base_url}/apply-template", json={"messages": messages})
            if resp.status_code == 200:
                prompt = resp.json().get("prompt")
    except Exception:
        prompt = None
    if not prompt:
        raise EngineError("This model/server does not support exact resume; will restart the answer.")
    full_prompt = prompt + partial
    stops = [state.get("props", {}).get("eos_token") or ""] + COMMON_STOPS
    stops = [s for s in dict.fromkeys(stops) if s]
    payload = {
        "prompt": full_prompt,
        "n_predict": int(options.get("max_tokens") or 1024),
        "temperature": float(options.get("temperature", 0.7)),
        "top_p": float(options.get("top_p", 0.95)),
        "repeat_penalty": float(options.get("repeat_penalty", 1.05)),
        "stream": True,
        "stop": stops,
        "cache_prompt": True,
    }
    text_parts: list[str] = []
    stats = {}
    started = time.time()
    async for data in _sse_json_stream(
        f"{server.base_url}/completion",
        {"Content-Type": "application/json"},
        payload,
        timeout=None,
    ):
        if data.get("content"):
            text_parts.append(data["content"])
            yield "token", data["content"], None
        if data.get("stop"):
            stats = data.get("timings") or {}
        if data.get("error"):
            raise EngineError(str(data["error"]))
    text = "".join(text_parts)
    elapsed = max(0.001, time.time() - started)
    completion_tokens = int(stats.get("predicted_n") or estimate_tokens(text))
    prompt_tokens = int(stats.get("prompt_n") or sum(estimate_tokens(m.get("content", "")) for m in messages))
    yield (
        "done",
        "",
        {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "tok_per_sec": round(float(stats.get("predicted_per_second") or completion_tokens / elapsed), 1),
            "seconds": round(elapsed, 2),
            "model": state.get("model_name") or "local",
            "resumed": True,
        },
    )
