"""SQLite persistence for settings, models, jobs, chats and RAG data."""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any

from . import config
from .utils import utcnow

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS models (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    format TEXT NOT NULL DEFAULT 'gguf',
    quant TEXT DEFAULT '',
    size_bytes INTEGER DEFAULT 0,
    params INTEGER DEFAULT 0,
    arch TEXT DEFAULT '',
    context_length INTEGER DEFAULT 0,
    source TEXT DEFAULT 'local',
    source_url TEXT DEFAULT '',
    status TEXT DEFAULT 'ready',
    manifest TEXT DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    progress REAL DEFAULT 0,
    message TEXT DEFAULT '',
    payload TEXT DEFAULT '{}',
    result TEXT DEFAULT '{}',
    error TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    instructions TEXT DEFAULT '',
    model TEXT DEFAULT '',
    kb_ids TEXT DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT 'New chat',
    model TEXT DEFAULT '',
    project_id TEXT DEFAULT '',
    settings TEXT DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    meta TEXT DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);

CREATE TABLE IF NOT EXISTS kbs (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    kb_id TEXT NOT NULL REFERENCES kbs(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    path TEXT DEFAULT '',
    size_bytes INTEGER DEFAULT 0,
    chunks INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    kb_id TEXT NOT NULL REFERENCES kbs(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    text TEXT NOT NULL,
    tokens INTEGER DEFAULT 0,
    embedding BLOB
);

CREATE INDEX IF NOT EXISTS idx_chunks_kb ON chunks(kb_id);
"""


def _loads(value: Any, default):
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return default


def _dumps(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False)


def new_id(prefix: str = "") -> str:
    value = uuid.uuid4().hex[:16]
    return f"{prefix}{value}" if prefix else value


class Store:
    def __init__(self, path: Path | None = None):
        config.ensure_dirs()
        self.path = Path(path or config.DB_PATH)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.path), check_same_thread=False, isolation_level=None, timeout=30
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._migrate()
        self._chunk_cache: dict[str, Any] = {}

    def _columns(self, table: str) -> set[str]:
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return {row["name"] for row in rows}

    def _migrate(self) -> None:
        """Add columns introduced after the first release (idempotent)."""
        chat_columns = self._columns("chats")
        if "project_id" not in chat_columns:
            self._conn.execute("ALTER TABLE chats ADD COLUMN project_id TEXT DEFAULT ''")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_chats_project ON chats(project_id, updated_at DESC)"
        )

    # ------------------------------------------------------------------ utils
    def _execute(self, sql: str, params=()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def _one(self, sql: str, params=()) -> dict | None:
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def _all(self, sql: str, params=()) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    # --------------------------------------------------------------- settings
    def get_settings(self) -> dict:
        data = dict(config.DEFAULT_SETTINGS)
        for row in self._all("SELECT key, value FROM settings"):
            data[row["key"]] = _loads(row["value"], row["value"])
        return data

    def get_setting(self, key: str, default=None):
        row = self._one("SELECT value FROM settings WHERE key=?", (key,))
        if not row:
            return config.DEFAULT_SETTINGS.get(key, default)
        return _loads(row["value"], row["value"])

    def set_setting(self, key: str, value) -> None:
        self._execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, _dumps(value)),
        )

    def set_settings(self, values: dict) -> dict:
        for key, value in values.items():
            self.set_setting(key, value)
        return self.get_settings()

    # ----------------------------------------------------------------- models
    def add_model(self, data: dict) -> dict:
        now = utcnow()
        model_id = data.get("id") or new_id("m_")
        record = {
            "id": model_id,
            "name": data.get("name") or Path(str(data.get("path", "model"))).stem,
            "path": str(data.get("path", "")),
            "format": data.get("format", "gguf"),
            "quant": data.get("quant", ""),
            "size_bytes": int(data.get("size_bytes") or 0),
            "params": int(data.get("params") or 0),
            "arch": data.get("arch", ""),
            "context_length": int(data.get("context_length") or 0),
            "source": data.get("source", "local"),
            "source_url": data.get("source_url", ""),
            "status": data.get("status", "ready"),
            "manifest": data.get("manifest") or {},
            "created_at": data.get("created_at") or now,
            "updated_at": now,
        }
        self._execute(
            """INSERT INTO models(id,name,path,format,quant,size_bytes,params,arch,
                context_length,source,source_url,status,manifest,created_at,updated_at)
               VALUES(:id,:name,:path,:format,:quant,:size_bytes,:params,:arch,
                :context_length,:source,:source_url,:status,:manifest,:created_at,:updated_at)""",
            {**record, "manifest": _dumps(record["manifest"])},
        )
        return self.get_model(model_id) or record

    def update_model(self, model_id: str, **fields) -> dict | None:
        allowed = {
            "name",
            "path",
            "format",
            "quant",
            "size_bytes",
            "params",
            "arch",
            "context_length",
            "source",
            "source_url",
            "status",
            "manifest",
        }
        changed = {k: v for k, v in fields.items() if k in allowed}
        if not changed:
            return self.get_model(model_id)
        if "manifest" in changed:
            changed["manifest"] = _dumps(changed["manifest"])
        changed["updated_at"] = utcnow()
        sets = ", ".join(f"{key}=?" for key in changed)
        self._execute(
            f"UPDATE models SET {sets} WHERE id=?",
            (*changed.values(), model_id),
        )
        return self.get_model(model_id)

    def get_model(self, model_id: str) -> dict | None:
        row = self._one("SELECT * FROM models WHERE id=?", (model_id,))
        if not row:
            row = self._one("SELECT * FROM models WHERE name=?", (model_id,))
        if row:
            row["manifest"] = _loads(row.get("manifest"), {})
        return row

    def get_model_by_path(self, path: str) -> dict | None:
        row = self._one("SELECT * FROM models WHERE path=?", (str(path),))
        if row:
            row["manifest"] = _loads(row.get("manifest"), {})
        return row

    def list_models(self) -> list[dict]:
        rows = self._all("SELECT * FROM models ORDER BY created_at DESC")
        for row in rows:
            row["manifest"] = _loads(row.get("manifest"), {})
        return rows

    def delete_model(self, model_id: str) -> None:
        self._execute("DELETE FROM models WHERE id=?", (model_id,))

    # ------------------------------------------------------------------- jobs
    def create_job(
        self,
        job_type: str,
        title: str,
        payload: dict | None = None,
        status: str = "queued",
        job_id: str | None = None,
    ) -> dict:
        now = utcnow()
        jid = job_id or new_id("j_")
        self._execute(
            """INSERT INTO jobs(id,type,title,status,progress,message,payload,result,error,
                created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (jid, job_type, title, status, 0, "", _dumps(payload or {}), "{}", "", now, now),
        )
        return self.get_job(jid) or {}

    def update_job(self, job_id: str, **fields) -> dict | None:
        allowed = {"status", "progress", "message", "payload", "result", "error", "title"}
        changed = {k: v for k, v in fields.items() if k in allowed}
        if not changed:
            return self.get_job(job_id)
        for key in ("payload", "result"):
            if key in changed:
                changed[key] = _dumps(changed[key])
        changed["updated_at"] = utcnow()
        sets = ", ".join(f"{key}=?" for key in changed)
        self._execute(
            f"UPDATE jobs SET {sets} WHERE id=?",
            (*changed.values(), job_id),
        )
        return self.get_job(job_id)

    def get_job(self, job_id: str) -> dict | None:
        row = self._one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if row:
            row["payload"] = _loads(row.get("payload"), {})
            row["result"] = _loads(row.get("result"), {})
        return row

    def list_jobs(self, limit: int = 50, job_type: str | None = None, status: str | None = None) -> list[dict]:
        clauses, params = [], []
        if job_type:
            clauses.append("type=?")
            params.append(job_type)
        if status:
            clauses.append("status=?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._all(
            f"SELECT * FROM jobs {where} ORDER BY created_at DESC LIMIT ?",
            (*params, int(limit)),
        )
        for row in rows:
            row["payload"] = _loads(row.get("payload"), {})
            row["result"] = _loads(row.get("result"), {})
        return rows

    def active_generation_for_chat(self, chat_id: str) -> dict | None:
        rows = self._all(
            "SELECT * FROM jobs WHERE type='generation' AND status IN ('queued','running','paused','interrupted') "
            "ORDER BY created_at DESC LIMIT 30"
        )
        for row in rows:
            payload = _loads(row.get("payload"), {})
            if payload.get("chat_id") == chat_id:
                row["payload"] = payload
                row["result"] = _loads(row.get("result"), {})
                return row
        return None

    def delete_job(self, job_id: str) -> None:
        self._execute("DELETE FROM jobs WHERE id=?", (job_id,))

    def interrupt_active_jobs(self) -> int:
        now = utcnow()
        with self._lock:
            rows = self._all(
                "SELECT id, payload FROM jobs WHERE status IN ('queued','running')"
            )
            cur = self._conn.execute(
                "UPDATE jobs SET status='interrupted', message='Server restarted — resume to continue', "
                "updated_at=? WHERE status IN ('queued','running')",
                (now,),
            )
            for row in rows:
                payload = _loads(row.get("payload"), {})
                message_id = payload.get("assistant_message_id")
                if not message_id:
                    continue
                message = self.get_message(message_id)
                if not message:
                    continue
                meta = dict(message.get("meta") or {})
                meta["status"] = "interrupted"
                self.update_message(message_id, meta=meta)
            return int(cur.rowcount or 0)

    def prune_jobs(self, keep: int = 200) -> None:
        self._execute(
            "DELETE FROM jobs WHERE status IN ('done','error','canceled') AND id NOT IN "
            "(SELECT id FROM jobs WHERE status IN ('done','error','canceled') ORDER BY created_at DESC LIMIT ?)",
            (int(keep),),
        )

    # --------------------------------------------------------------- projects
    def create_project(
        self,
        name: str,
        description: str = "",
        instructions: str = "",
        model: str = "",
        kb_ids: list[str] | None = None,
    ) -> dict:
        now = utcnow()
        project_id = new_id("p_")
        self._execute(
            "INSERT INTO projects(id,name,description,instructions,model,kb_ids,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                project_id,
                str(name or "New project")[:120],
                str(description or "")[:2000],
                str(instructions or "")[:20000],
                str(model or ""),
                _dumps(list(kb_ids or [])),
                now,
                now,
            ),
        )
        return self.get_project(project_id) or {}

    def update_project(self, project_id: str, **fields) -> dict | None:
        allowed = {"name", "description", "instructions", "model", "kb_ids"}
        changed = {k: v for k, v in fields.items() if k in allowed}
        if not changed:
            return self.get_project(project_id)
        if "kb_ids" in changed:
            changed["kb_ids"] = _dumps(list(changed["kb_ids"] or []))
        changed["updated_at"] = utcnow()
        sets = ", ".join(f"{key}=?" for key in changed)
        self._execute(f"UPDATE projects SET {sets} WHERE id=?", (*changed.values(), project_id))
        return self.get_project(project_id)

    def get_project(self, project_id: str) -> dict | None:
        row = self._one("SELECT * FROM projects WHERE id=?", (project_id,))
        if row:
            row["kb_ids"] = _loads(row.get("kb_ids"), [])
        return row

    def list_projects(self) -> list[dict]:
        rows = self._all("SELECT * FROM projects ORDER BY updated_at DESC")
        counts = {
            row["project_id"]: row["count"]
            for row in self._all(
                "SELECT project_id, COUNT(*) AS count FROM chats GROUP BY project_id"
            )
        }
        for row in rows:
            row["kb_ids"] = _loads(row.get("kb_ids"), [])
            row["chat_count"] = int(counts.get(row["id"], 0))
        return rows

    def delete_project(self, project_id: str) -> None:
        self._execute("UPDATE chats SET project_id='' WHERE project_id=?", (project_id,))
        self._execute("DELETE FROM projects WHERE id=?", (project_id,))

    # ------------------------------------------------------------------ chats
    def create_chat(
        self,
        title: str = "New chat",
        model: str = "",
        settings: dict | None = None,
        project_id: str = "",
    ) -> dict:
        now = utcnow()
        chat_id = new_id("c_")
        self._execute(
            "INSERT INTO chats(id,title,model,project_id,settings,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (
                chat_id,
                title or "New chat",
                model or "",
                project_id or "",
                _dumps(settings or {}),
                now,
                now,
            ),
        )
        return self.get_chat(chat_id) or {}

    def update_chat(self, chat_id: str, **fields) -> dict | None:
        allowed = {"title", "model", "project_id", "settings"}
        changed = {k: v for k, v in fields.items() if k in allowed}
        if not changed:
            return self.get_chat(chat_id)
        if "settings" in changed:
            changed["settings"] = _dumps(changed["settings"])
        changed["updated_at"] = utcnow()
        sets = ", ".join(f"{key}=?" for key in changed)
        self._execute(f"UPDATE chats SET {sets} WHERE id=?", (*changed.values(), chat_id))
        return self.get_chat(chat_id)

    def get_chat(self, chat_id: str) -> dict | None:
        row = self._one("SELECT * FROM chats WHERE id=?", (chat_id,))
        if row:
            row["settings"] = _loads(row.get("settings"), {})
        return row

    def list_chats(self, limit: int = 100, project_id: str | None = None) -> list[dict]:
        if project_id is None:
            rows = self._all(
                "SELECT * FROM chats ORDER BY updated_at DESC LIMIT ?", (int(limit),)
            )
        else:
            rows = self._all(
                "SELECT * FROM chats WHERE project_id=? ORDER BY updated_at DESC LIMIT ?",
                (project_id, int(limit)),
            )
        for row in rows:
            row["settings"] = _loads(row.get("settings"), {})
        return rows

    def delete_chat(self, chat_id: str) -> None:
        self._execute("DELETE FROM chats WHERE id=?", (chat_id,))

    def add_message(
        self,
        chat_id: str,
        role: str,
        content: str = "",
        meta: dict | None = None,
        message_id: str | None = None,
    ) -> dict:
        now = utcnow()
        mid = message_id or new_id("msg_")
        self._execute(
            "INSERT INTO messages(id,chat_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
            (mid, chat_id, role, content or "", _dumps(meta or {}), now),
        )
        self._execute("UPDATE chats SET updated_at=? WHERE id=?", (now, chat_id))
        return self.get_message(mid) or {}

    def update_message(self, message_id: str, **fields) -> None:
        allowed = {"content", "meta", "role"}
        changed = {k: v for k, v in fields.items() if k in allowed}
        if "meta" in changed:
            changed["meta"] = _dumps(changed["meta"])
        if not changed:
            return
        sets = ", ".join(f"{key}=?" for key in changed)
        self._execute(f"UPDATE messages SET {sets} WHERE id=?", (*changed.values(), message_id))

    def get_message(self, message_id: str) -> dict | None:
        row = self._one("SELECT * FROM messages WHERE id=?", (message_id,))
        if row:
            row["meta"] = _loads(row.get("meta"), {})
        return row

    def list_messages(self, chat_id: str) -> list[dict]:
        rows = self._all(
            "SELECT * FROM messages WHERE chat_id=? ORDER BY created_at ASC, rowid ASC", (chat_id,)
        )
        for row in rows:
            row["meta"] = _loads(row.get("meta"), {})
        return rows

    def delete_message(self, message_id: str) -> None:
        self._execute("DELETE FROM messages WHERE id=?", (message_id,))

    def delete_messages_after(self, chat_id: str, message_id: str | None = None) -> None:
        if message_id:
            row = self._one("SELECT created_at, rowid FROM messages WHERE id=?", (message_id,))
            if row:
                self._execute(
                    "DELETE FROM messages WHERE chat_id=? AND rowid>?",
                    (chat_id, row["rowid"]),
                )
        else:
            self._execute("DELETE FROM messages WHERE chat_id=?", (chat_id,))

    # -------------------------------------------------------------------- rag
    def create_kb(self, name: str, description: str = "") -> dict:
        kb_id = new_id("kb_")
        self._execute(
            "INSERT INTO kbs(id,name,description,created_at) VALUES(?,?,?,?)",
            (kb_id, name, description, utcnow()),
        )
        self._chunk_cache.pop(kb_id, None)
        return self.get_kb(kb_id) or {}

    def get_kb(self, kb_id: str) -> dict | None:
        row = self._one("SELECT * FROM kbs WHERE id=?", (kb_id,))
        if row:
            row["documents"] = len(self.list_documents(kb_id))
            row["chunks"] = self.kb_chunk_count(kb_id)
        return row

    def list_kbs(self) -> list[dict]:
        rows = self._all("SELECT * FROM kbs ORDER BY created_at DESC")
        for row in rows:
            row["documents"] = len(self.list_documents(row["id"]))
            row["chunks"] = self.kb_chunk_count(row["id"])
        return rows

    def delete_kb(self, kb_id: str) -> None:
        self._execute("DELETE FROM kbs WHERE id=?", (kb_id,))
        self._chunk_cache.pop(kb_id, None)

    def add_document(
        self, kb_id: str, name: str, path: str = "", size_bytes: int = 0, chunks: int = 0
    ) -> dict:
        doc_id = new_id("d_")
        self._execute(
            "INSERT INTO documents(id,kb_id,name,path,size_bytes,chunks,created_at) VALUES(?,?,?,?,?,?,?)",
            (doc_id, kb_id, name, path, int(size_bytes), int(chunks), utcnow()),
        )
        self._chunk_cache.pop(kb_id, None)
        return self.get_document(doc_id) or {}

    def get_document(self, doc_id: str) -> dict | None:
        return self._one("SELECT * FROM documents WHERE id=?", (doc_id,))

    def list_documents(self, kb_id: str) -> list[dict]:
        return self._all("SELECT * FROM documents WHERE kb_id=? ORDER BY created_at DESC", (kb_id,))

    def delete_document(self, doc_id: str) -> None:
        doc = self.get_document(doc_id)
        self._execute("DELETE FROM documents WHERE id=?", (doc_id,))
        if doc:
            self._chunk_cache.pop(doc["kb_id"], None)

    def add_chunks(self, doc_id: str, kb_id: str, chunks: list[str]) -> int:
        now = utcnow()
        rows = []
        for idx, text in enumerate(chunks):
            rows.append((new_id("ch_"), doc_id, kb_id, idx, text, len(text) // 4))
        with self._lock:
            self._conn.executemany(
                "INSERT INTO chunks(id,doc_id,kb_id,idx,text,tokens) VALUES(?,?,?,?,?,?)",
                rows,
            )
        self._chunk_cache.pop(kb_id, None)
        self._execute("UPDATE documents SET chunks=? WHERE id=?", (len(chunks), doc_id))
        return len(chunks)

    def list_chunks(self, kb_id: str) -> list[dict]:
        return self._all(
            "SELECT c.*, d.name AS document_name, d.path AS document_path "
            "FROM chunks c JOIN documents d ON d.id=c.doc_id WHERE c.kb_id=? ORDER BY c.doc_id, c.idx",
            (kb_id,),
        )

    def kb_chunk_count(self, kb_id: str) -> int:
        row = self._one("SELECT COUNT(*) AS n FROM chunks WHERE kb_id=?", (kb_id,))
        return int(row["n"]) if row else 0

    def search_chunks_like(self, kb_id: str, query: str, limit: int = 5) -> list[dict]:
        return self._all(
            "SELECT c.*, d.name AS document_name FROM chunks c JOIN documents d ON d.id=c.doc_id "
            "WHERE c.kb_id=? AND c.text LIKE ? LIMIT ?",
            (kb_id, f"%{query}%", int(limit)),
        )

    def clear_chunk_cache(self, kb_id: str | None = None) -> None:
        if kb_id:
            self._chunk_cache.pop(kb_id, None)
        else:
            self._chunk_cache.clear()

    # ------------------------------------------------------------------- misc
    def stats(self) -> dict:
        models = self._one("SELECT COUNT(*) AS n, COALESCE(SUM(size_bytes),0) AS bytes FROM models")
        jobs = self._one("SELECT COUNT(*) AS n FROM jobs")
        chats = self._one("SELECT COUNT(*) AS n FROM chats")
        return {
            "models": int(models["n"]) if models else 0,
            "model_bytes": int(models["bytes"]) if models else 0,
            "jobs": int(jobs["n"]) if jobs else 0,
            "chats": int(chats["n"]) if chats else 0,
        }

    def close(self) -> None:
        with self._lock:
            self._conn.close()


_store: Store | None = None
_store_lock = threading.Lock()


def get_store() -> Store:
    global _store
    with _store_lock:
        if _store is None:
            _store = Store()
        return _store
