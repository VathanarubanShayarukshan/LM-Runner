"""Chat, message and job routes."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from . import config, engine
from .api_utils import public_settings
from .jobs import job_manager
from .store import get_store
from .utils import truncate

router = APIRouter(prefix="/api")


def _job_public(job: dict) -> dict:
    return {
        "id": job["id"],
        "type": job["type"],
        "title": job["title"],
        "status": job["status"],
        "progress": job.get("progress", 0),
        "message": job.get("message", ""),
        "error": job.get("error", ""),
        "created_at": job.get("created_at"),
        "updated_at": job.get("updated_at"),
        "payload": {
            k: v
            for k, v in (job.get("payload") or {}).items()
            if k in {"chat_id", "assistant_message_id", "model_ref"}
        },
        "result": job.get("result") or {},
    }


def _generation_jobs_for_chat(chat_id: str, limit: int = 100) -> list[dict]:
    jobs = get_store().list_jobs(limit=limit, job_type="generation")
    return [j for j in jobs if (j.get("payload") or {}).get("chat_id") == chat_id]


# ---------------------------------------------------------------------- chats
class ChatCreate(BaseModel):
    title: str = "New chat"
    model_ref: str = ""


class ChatPatch(BaseModel):
    title: str | None = None
    model: str | None = None
    settings: dict | None = None


class ChatSend(BaseModel):
    chat_id: str | None = None
    message: str = Field(min_length=1, max_length=200_000)
    model_ref: str | None = None
    options: dict = Field(default_factory=dict)
    settings: dict = Field(default_factory=dict)


class RegenerateBody(BaseModel):
    model_ref: str | None = None
    options: dict = Field(default_factory=dict)


@router.get("/chats")
async def list_chats(limit: int = Query(100, ge=1, le=500)):
    chats = get_store().list_chats(limit)
    for chat in chats:
        messages = get_store().list_messages(chat["id"])
        chat["message_count"] = len(messages)
        chat["preview"] = truncate(
            next((m["content"] for m in reversed(messages) if m["content"]), ""), 120
        )
    return {"chats": chats}


@router.post("/chats")
async def create_chat(body: ChatCreate):
    chat = get_store().create_chat(title=body.title, model=body.model_ref, settings={})
    return {"ok": True, "chat": chat}


@router.get("/chats/{chat_id}")
async def get_chat(chat_id: str):
    store = get_store()
    chat = store.get_chat(chat_id)
    if not chat:
        raise HTTPException(404, "Chat not found")
    messages = store.list_messages(chat_id)
    jobs = _generation_jobs_for_chat(chat_id)
    active = next(
        (j for j in jobs if j["status"] in {"queued", "running", "paused", "interrupted"}),
        None,
    )
    latest = jobs[0] if jobs else None
    return {
        "chat": chat,
        "messages": messages,
        "active_job": _job_public(active) if active else None,
        "latest_job": _job_public(latest) if latest else None,
    }


@router.patch("/chats/{chat_id}")
async def patch_chat(chat_id: str, body: ChatPatch):
    store = get_store()
    chat = store.get_chat(chat_id)
    if not chat:
        raise HTTPException(404, "Chat not found")
    fields: dict = {}
    if body.title is not None:
        fields["title"] = body.title.strip()[:120] or "New chat"
    if body.model is not None:
        fields["model"] = body.model
    if body.settings is not None:
        merged = {**chat.get("settings", {}), **body.settings}
        fields["settings"] = merged
    chat = store.update_chat(chat_id, **fields)
    return {"ok": True, "chat": chat}


@router.delete("/chats/{chat_id}")
async def delete_chat(chat_id: str):
    store = get_store()
    if not store.get_chat(chat_id):
        raise HTTPException(404, "Chat not found")
    active = next(
        (
            j
            for j in _generation_jobs_for_chat(chat_id)
            if j["status"] in {"queued", "running", "paused", "interrupted"}
        ),
        None,
    )
    if active:
        job_manager.cancel(active["id"])
    store.delete_chat(chat_id)
    return {"ok": True}


@router.delete("/chats/{chat_id}/messages/{message_id}")
async def delete_message(chat_id: str, message_id: str):
    store = get_store()
    msg = store.get_message(message_id)
    if not msg or msg["chat_id"] != chat_id:
        raise HTTPException(404, "Message not found")
    store.delete_message(message_id)
    return {"ok": True}


# ----------------------------------------------------------------- chat send
def _prepare_chat(
    chat_id: str | None,
    message: str,
    model_ref: str,
    settings_patch: dict,
    options: dict,
) -> tuple[dict, dict, dict, dict]:
    store = get_store()
    settings = store.get_settings()
    if chat_id:
        chat = store.get_chat(chat_id)
        if not chat:
            raise HTTPException(404, "Chat not found")
    else:
        chat = store.create_chat(title=truncate(message, 60), model=model_ref, settings={})
    active = next(
        (
            j
            for j in _generation_jobs_for_chat(chat["id"])
            if j["status"] in {"queued", "running", "paused", "interrupted"}
        ),
        None,
    )
    if active:
        raise HTTPException(
            409,
            detail={
                "error": "This chat already has a pending or running job. Resume or cancel it first.",
                "job_id": active["id"],
                "status": active["status"],
            },
        )
    chat_settings = {**(chat.get("settings") or {})}
    for key in ("agent", "web", "kb_ids", "skill_ids", "system_prompt"):
        if key in settings_patch:
            chat_settings[key] = settings_patch[key]
    gen_options = {}
    for key in (
        "temperature",
        "top_p",
        "max_tokens",
        "repeat_penalty",
        "context",
        "gpu_only",
        "allow_cpu",
        "threads",
        "no_mmap",
        "seed",
        "agent_max_steps",
    ):
        if key in options:
            gen_options[key] = options[key]
    if not model_ref:
        model_ref = chat.get("model") or f"local:{settings.get('last_model_id', '')}"
    if not model_ref or model_ref == "local:":
        raise HTTPException(400, "Choose a model first")
    chat = store.update_chat(
        chat["id"],
        model=model_ref,
        settings=chat_settings,
        title=chat["title"],
    ) or chat
    user_message = store.add_message(chat["id"], "user", message)
    assistant_message = store.add_message(
        chat["id"],
        "assistant",
        "",
        meta={"status": "queued", "model": model_ref, "agent": bool(chat_settings.get("agent"))},
    )
    payload = {
        "chat_id": chat["id"],
        "model_ref": model_ref,
        "assistant_message_id": assistant_message["id"],
        "options": {
            "agent": bool(chat_settings.get("agent", False)),
            "web": bool(chat_settings.get("web", False)),
            "kb_ids": chat_settings.get("kb_ids") or [],
            "skill_ids": chat_settings.get("skill_ids") or [],
            **gen_options,
        },
    }
    return chat, user_message, assistant_message, payload


@router.post("/chat")
async def send_chat(body: ChatSend):
    settings = get_store().get_settings()
    model_ref = body.model_ref or ""
    try:
        if model_ref:
            from .api_utils import validate_model_ref

            model_ref = validate_model_ref(model_ref)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    chat, user_message, assistant_message, payload = _prepare_chat(
        body.chat_id,
        body.message.strip(),
        model_ref,
        body.settings,
        body.options,
    )
    get_store().set_setting("last_chat_id", chat["id"])
    job = job_manager.create(
        "generation",
        f"Chat: {truncate(body.message.strip(), 50)}",
        payload,
    )
    return {
        "ok": True,
        "chat_id": chat["id"],
        "job_id": job["id"],
        "user_message_id": user_message["id"],
        "assistant_message_id": assistant_message["id"],
    }


@router.post("/chats/{chat_id}/regenerate")
async def regenerate(chat_id: str, body: RegenerateBody):
    store = get_store()
    chat = store.get_chat(chat_id)
    if not chat:
        raise HTTPException(404, "Chat not found")
    active = next(
        (
            j
            for j in _generation_jobs_for_chat(chat_id)
            if j["status"] in {"queued", "running"}
        ),
        None,
    )
    if active:
        raise HTTPException(409, detail={"error": "A job is already running", "job_id": active["id"]})
    messages = store.list_messages(chat_id)
    assistant = next((m for m in reversed(messages) if m["role"] == "assistant"), None)
    user = next((m for m in reversed(messages) if m["role"] == "user"), None)
    if not user:
        raise HTTPException(400, "No user message to regenerate from")
    if assistant:
        store.delete_message(assistant["id"])
    model_ref = body.model_ref or chat.get("model") or f"local:{store.get_setting('last_model_id', '')}"
    from .api_utils import validate_model_ref

    try:
        model_ref = validate_model_ref(model_ref)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    assistant_message = store.add_message(
        chat_id, "assistant", "", meta={"status": "queued", "model": model_ref}
    )
    payload = {
        "chat_id": chat_id,
        "model_ref": model_ref,
        "assistant_message_id": assistant_message["id"],
        "options": {**body.options, **(chat.get("settings") or {})},
    }
    job = job_manager.create("generation", f"Regenerate: {truncate(user['content'], 40)}", payload)
    return {"ok": True, "job_id": job["id"], "assistant_message_id": assistant_message["id"]}


# ----------------------------------------------------------------------- jobs
@router.get("/jobs")
async def list_jobs(
    limit: int = Query(60, ge=1, le=300),
    type: str | None = Query(None),
    status: str | None = Query(None),
):
    jobs = get_store().list_jobs(limit=limit, job_type=type, status=status)
    return {"jobs": [_job_public(j) for j in jobs]}


@router.get("/jobs/{job_id}")
async def get_job(job_id: str):
    job = get_store().get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return {"job": _job_public(job)}


@router.post("/jobs/{job_id}/pause")
async def pause_job(job_id: str):
    job = job_manager.pause(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return {"ok": True, "job": _job_public(job)}


@router.post("/jobs/{job_id}/resume")
async def resume_job(job_id: str):
    job = job_manager.resume(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    if job["type"] == "generation":
        chat_id = (job.get("payload") or {}).get("chat_id")
        chat = get_store().get_chat(chat_id) if chat_id else None
        if chat and chat["title"] in {"New chat", ""}:
            pass
    return {"ok": True, "job": _job_public(job)}


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    job = job_manager.cancel(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return {"ok": True, "job": _job_public(job)}


@router.delete("/jobs/{job_id}")
async def delete_job(job_id: str):
    store = get_store()
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    if job["status"] in {"queued", "running"}:
        raise HTTPException(400, "Cancel the job before deleting it")
    store.delete_job(job_id)
    return {"ok": True}


@router.get("/jobs/{job_id}/events")
async def job_events(job_id: str):
    # Convenience alias: the global SSE stream already includes job_id filters.
    return {"ok": False, "error": "Use GET /api/events and filter by job_id"}
