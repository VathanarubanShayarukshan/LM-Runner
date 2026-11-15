"""Persistent background job manager with pause / resume / cancel support."""
from __future__ import annotations

import asyncio
import threading
import time
import traceback
from typing import Awaitable, Callable

from . import config
from .events import bus
from .store import Store, get_store
from .utils import utcnow


class JobPaused(Exception):
    pass


class JobCancelled(Exception):
    pass


class JobInterrupted(Exception):
    pass


class JobCtx:
    def __init__(self, manager: "JobManager", job: dict):
        self.manager = manager
        self.store: Store = manager.store
        self.job_id: str = job["id"]
        self.job_type: str = job["type"]
        self.payload: dict = job.get("payload") or {}
        self.result: dict = job.get("result") or {}
        self.content: str = str(self.result.get("content") or "")
        self.reasoning: str = str(self.result.get("reasoning") or "")
        self.steps: list = list(self.result.get("steps") or [])
        self.assistant_message_id: str = self.payload.get("assistant_message_id") or ""
        self.cancel_event = threading.Event()
        self.pause_event = threading.Event()
        self.shutdown_event = threading.Event()
        self._lock = threading.RLock()
        self._log_lock = threading.Lock()
        self._log_lines: list[str] = []
        self.log_path = config.LOGS_DIR / "jobs" / f"{self.job_id}.log"
        self._last_flush = 0.0
        self._tokens_since_flush = 0
        self._last_flush_content = self.content
        self.finalized = False
        self.started_at = time.time()

    # ---------------------------------------------------------------- control
    def check(self) -> None:
        if self.shutdown_event.is_set():
            raise JobInterrupted()
        if self.cancel_event.is_set():
            raise JobCancelled()
        if self.pause_event.is_set():
            raise JobPaused()

    def cancelled(self) -> bool:
        return self.cancel_event.is_set() or self.shutdown_event.is_set()

    def paused(self) -> bool:
        return self.pause_event.is_set()

    # --------------------------------------------------------------- progress
    def update(self, progress: float | None = None, message: str | None = None) -> None:
        fields: dict = {}
        if progress is not None:
            fields["progress"] = round(max(0.0, min(100.0, float(progress))), 1)
        if message is not None:
            fields["message"] = message
        if fields:
            job = self.store.update_job(self.job_id, **fields)
            if job:
                self.manager.emit_job(job)

    def progress(self, progress: float | None = None, message: str | None = None) -> None:
        self.update(progress=progress, message=message)

    # ----------------------------------------------------------------- tokens
    def token(self, delta: str, channel: str = "content") -> None:
        if not delta:
            return
        with self._lock:
            if channel == "reasoning":
                self.reasoning += delta
            else:
                self.content += delta
            self._tokens_since_flush += 1
            now = time.time()
            if now - self._last_flush >= 1.0 or self._tokens_since_flush >= 64:
                self._flush(force=True)
        self.manager.emit_token(self.job_id, delta, channel)

    def reset_content(self) -> None:
        with self._lock:
            self.content = ""
            self._flush(force=True)
        self.manager.emit_reset(self.job_id)

    def add_step(self, step: dict) -> None:
        with self._lock:
            self.steps.append(step)
            self._flush(force=True)
        self.manager.emit_agent_step(self.job_id, step)

    def update_step(self, index: int, **fields) -> None:
        with self._lock:
            if 0 <= index < len(self.steps):
                self.steps[index].update(fields)
                self._flush(force=True)
        self.manager.emit_agent_step(self.job_id, {"index": index, **fields})

    def set_result(self, **fields) -> None:
        with self._lock:
            self.result.update(fields)
            if "content" in fields:
                self.content = str(fields["content"] or "")
            if "reasoning" in fields:
                self.reasoning = str(fields["reasoning"] or "")
            if "steps" in fields:
                self.steps = list(fields["steps"] or [])
            self._flush(force=True)

    def _flush(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_flush < 1.0:
            return
        self._last_flush = now
        self._tokens_since_flush = 0
        result = {
            **self.result,
            "content": self.content,
            "reasoning": self.reasoning,
            "steps": self.steps,
        }
        if result.get("content") == self._last_flush_content and not force:
            return
        self._last_flush_content = result.get("content", "")
        try:
            self.store.update_job(self.job_id, result=result)
            if self.assistant_message_id and self.content and not self.finalized:
                self.store.update_message(
                    self.assistant_message_id,
                    content=self.content,
                    meta={
                        "status": "streaming",
                        "reasoning": self.reasoning,
                        "steps": self.steps,
                    },
                )
        except Exception:
            pass

    def save_partial(self) -> None:
        with self._lock:
            self._flush(force=True)

    def log(self, message: str, level: str = "info") -> None:
        message = str(message or "").rstrip()
        if not message:
            return
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{level}] {message}"
        with self._log_lock:
            self._log_lines.append(line)
            if len(self._log_lines) > 500:
                self._log_lines = self._log_lines[-500:]
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.log_path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except Exception:
                pass
        bus.publish("log", job_id=self.job_id, level=level, message=message)

    def recent_logs(self, limit: int = 20) -> list[str]:
        with self._log_lock:
            return list(self._log_lines[-max(1, limit) :])


def _public_job(job: dict, include_result: bool = False) -> dict:
    result = job.get("result") or {}
    public = {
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
            if k
            in {
                "chat_id",
                "model_id",
                "repo_id",
                "filename",
                "quant",
                "mode",
                "assistant_message_id",
                "backend_variant",
                "source_model_id",
            }
        },
        "result_meta": {
            "chars": len(str(result.get("content") or "")),
            "tokens": (result.get("usage") or {}).get("completion_tokens", 0),
            "steps": len(result.get("steps") or []),
            "model_id": result.get("model_id", ""),
        },
    }
    if include_result or job["status"] in {"done", "paused", "interrupted", "error"}:
        public["result"] = result
    return public


Runner = Callable[[JobCtx], Awaitable[None]]


class JobManager:
    def __init__(self, store: Store | None = None):
        self.store = store or get_store()
        self.tasks: dict[str, asyncio.Task] = {}
        self.contexts: dict[str, JobCtx] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self.dispatcher: Callable[[dict], Runner] | None = None

    def bind(self, loop: asyncio.AbstractEventLoop, dispatcher: Callable[[dict], Runner]) -> None:
        self.loop = loop
        self.dispatcher = dispatcher

    def emit_job(self, job: dict, include_result: bool = False) -> None:
        bus.publish("job", job=_public_job(job, include_result=include_result))

    def emit_token(self, job_id: str, delta: str, channel: str) -> None:
        bus.publish("token", job_id=job_id, delta=delta, channel=channel)

    def emit_reset(self, job_id: str) -> None:
        bus.publish("content_reset", job_id=job_id)

    def emit_agent_step(self, job_id: str, step: dict) -> None:
        bus.publish("agent_step", job_id=job_id, step=step)

    def log_tail(self, job_id: str, limit: int = 400) -> list[str]:
        path = config.LOGS_DIR / "jobs" / f"{job_id}.log"
        if not path.is_file():
            return []
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            return []
        return lines[-max(1, min(2000, limit)) :]

    def create(
        self,
        job_type: str,
        title: str,
        payload: dict,
        status: str = "queued",
    ) -> dict:
        job = self.store.create_job(job_type, title, payload=payload, status=status)
        self.emit_job(job, include_result=True)
        self.start(job["id"])
        return job

    def start(self, job_id: str) -> None:
        job = self.store.get_job(job_id)
        if not job:
            return
        if job["status"] in {"done", "canceled"}:
            return
        existing = self.tasks.get(job_id)
        if existing and not existing.done():
            return
        if not self.loop:
            self.loop = asyncio.get_event_loop()
        job = self.store.update_job(job_id, status="queued", error="") or job
        self.emit_job(job)
        task = self.loop.create_task(self._run(job_id), name=f"job:{job_id}")
        self.tasks[job_id] = task
        task.add_done_callback(lambda _t: self.tasks.pop(job_id, None))

    async def _run(self, job_id: str) -> None:
        job = self.store.get_job(job_id)
        if not job:
            return
        if not self.dispatcher:
            self.store.update_job(job_id, status="error", error="No job dispatcher configured")
            return
        runner = self.dispatcher(job)
        if runner is None:
            self.store.update_job(job_id, status="error", error=f"Unknown job type: {job['type']}")
            self.emit_job(self.store.get_job(job_id) or job)
            return
        ctx = JobCtx(self, job)
        self.contexts[job_id] = ctx
        job = self.store.update_job(
            job_id, status="running", message="Starting…", progress=max(1.0, job.get("progress", 0) or 1.0)
        ) or job
        self.emit_job(job)
        try:
            await runner(ctx)
            ctx.save_partial()
            self._finish_assistant(ctx, "done")
            job = self.store.update_job(job_id, status="done", progress=100, message="Completed") or {}
            self.emit_job(job, include_result=True)
        except JobPaused:
            ctx.save_partial()
            job = self.store.update_job(
                job_id, status="paused", message="Paused — resume when ready"
            ) or {}
            self._finish_assistant(ctx, "paused")
            self.emit_job(job, include_result=True)
        except JobInterrupted:
            ctx.save_partial()
            job = self.store.update_job(
                job_id, status="interrupted", message="Interrupted — resume to continue"
            ) or {}
            self._finish_assistant(ctx, "interrupted")
            self.emit_job(job, include_result=True)
        except JobCancelled:
            ctx.save_partial()
            job = self.store.update_job(
                job_id, status="canceled", message="Canceled"
            ) or {}
            self._finish_assistant(ctx, "canceled")
            self.emit_job(job, include_result=True)
        except Exception as exc:
            ctx.save_partial()
            error = f"{type(exc).__name__}: {exc}"
            tail = ctx.recent_logs(12)
            if tail and "Traceback" not in error:
                error += "\n\nRecent log lines:\n" + "\n".join(tail)
            job = self.store.update_job(
                job_id,
                status="error",
                error=error,
                message=error,
            ) or {}
            self._finish_assistant(ctx, "error")
            self.emit_job(job, include_result=True)
            bus.publish("log", job_id=job_id, level="error", message=traceback.format_exc())
        finally:
            ctx.save_partial()
            self.contexts.pop(job_id, None)

    def _finish_assistant(self, ctx: JobCtx, status: str) -> None:
        if not ctx.assistant_message_id:
            return
        ctx.finalized = True
        try:
            existing = self.store.get_message(ctx.assistant_message_id) or {}
            meta = {
                **(existing.get("meta") or {}),
                "status": status,
                "reasoning": ctx.reasoning,
                "steps": ctx.steps,
                "usage": ctx.result.get("usage", {}),
            }
            for key in ("rag_sources", "web_sources", "model"):
                if key in ctx.result:
                    meta[key] = ctx.result[key]
            self.store.update_message(ctx.assistant_message_id, content=ctx.content, meta=meta)
        except Exception:
            pass

    def pause(self, job_id: str) -> dict | None:
        job = self.store.get_job(job_id)
        if not job:
            return None
        ctx = self.contexts.get(job_id)
        if ctx:
            ctx.pause_event.set()
            job = self.store.update_job(job_id, message="Pausing…") or job
            self.emit_job(job)
        elif job["status"] in {"running", "queued"}:
            job = self.store.update_job(
                job_id, status="paused", message="Paused — resume when ready"
            ) or job
            self.emit_job(job, include_result=True)
        return self.store.get_job(job_id)

    def resume(self, job_id: str) -> dict | None:
        job = self.store.get_job(job_id)
        if not job:
            return None
        if job["status"] not in {"paused", "interrupted", "error"}:
            return job
        ctx = self.contexts.get(job_id)
        if ctx:
            ctx.pause_event.clear()
            return job
        job = self.store.update_job(
            job_id, status="queued", error="", message="Resuming…", progress=job.get("progress", 1)
        ) or job
        self.emit_job(job)
        self.start(job_id)
        return self.store.get_job(job_id)

    def cancel(self, job_id: str) -> dict | None:
        job = self.store.get_job(job_id)
        if not job:
            return None
        ctx = self.contexts.get(job_id)
        if ctx:
            ctx.cancel_event.set()
            ctx.pause_event.clear()
            job = self.store.update_job(job_id, message="Stopping…") or job
            self.emit_job(job)
        elif job["status"] not in {"done", "canceled", "error"}:
            job = self.store.update_job(job_id, status="canceled", message="Canceled") or job
            self.emit_job(job, include_result=True)
        return self.store.get_job(job_id)

    async def shutdown(self) -> None:
        active = list(self.contexts.values())
        for ctx in active:
            ctx.shutdown_event.set()
        for job_id, ctx in list(self.contexts.items()):
            ctx.save_partial()
            self._finish_assistant(ctx, "interrupted")
            try:
                job = self.store.get_job(job_id)
                if job and job["status"] in {"queued", "running"}:
                    job = self.store.update_job(
                        job_id, status="interrupted", message="Server stopped — resume to continue"
                    )
                    self.emit_job(job, include_result=True)
            except Exception:
                pass
        tasks = [t for t in self.tasks.values() if not t.done()]
        if tasks:
            await asyncio.wait(tasks, timeout=3.0)
            for task in tasks:
                if not task.done():
                    task.cancel()


job_manager = JobManager()
