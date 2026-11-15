"""RAG, skills, web search and external provider routes."""
from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, UploadFile, File
from pydantic import BaseModel, Field

from . import config, engine, rag, skills, websearch
from .api_utils import merge_provider_secrets, public_settings
from .store import get_store
from .utils import human_size, slugify, truncate

router = APIRouter(prefix="/api")


# ------------------------------------------------------------------------ RAG
class KBCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = ""


class IngestPathBody(BaseModel):
    path: str
    name: str | None = None


class RAGSearchBody(BaseModel):
    kb_ids: list[str] = Field(default_factory=list)
    query: str
    top_k: int = 5


@router.get("/rag/kbs")
async def list_kbs():
    return {"kbs": get_store().list_kbs()}


@router.post("/rag/kbs")
async def create_kb(body: KBCreate):
    kb = get_store().create_kb(body.name.strip(), body.description.strip())
    return {"ok": True, "kb": kb}


@router.get("/rag/kbs/{kb_id}")
async def get_kb(kb_id: str):
    store = get_store()
    kb = store.get_kb(kb_id)
    if not kb:
        raise HTTPException(404, "Knowledge base not found")
    return {"kb": kb, "documents": store.list_documents(kb_id)}


@router.delete("/rag/kbs/{kb_id}")
async def delete_kb(kb_id: str):
    store = get_store()
    if not store.get_kb(kb_id):
        raise HTTPException(404, "Knowledge base not found")
    store.delete_kb(kb_id)
    # Remove copied files.
    folder = config.KNOWLEDGE_DIR / kb_id
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=True)
    return {"ok": True}


@router.post("/rag/kbs/{kb_id}/documents")
async def upload_documents(kb_id: str, files: list[UploadFile] = File(...)):
    store = get_store()
    if not store.get_kb(kb_id):
        raise HTTPException(404, "Knowledge base not found")
    tmp = config.TMP_DIR / "uploads"
    tmp.mkdir(parents=True, exist_ok=True)
    results = []
    errors = []
    for upload in files:
        name = upload.filename or "file.txt"
        dest = tmp / f"{slugify(Path(name).stem)}{Path(name).suffix.lower()}"
        try:
            size = 0
            with dest.open("wb") as fh:
                while True:
                    chunk = await upload.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > 200 * 1024 * 1024:
                        raise ValueError("File is larger than 200 MB")
                    fh.write(chunk)
            doc = await asyncio.to_thread(rag.ingest_path, kb_id, dest, name=name, copy=True)
            results.append(doc)
        except Exception as exc:
            errors.append({"file": name, "error": str(exc)})
        finally:
            try:
                dest.unlink(missing_ok=True)
            except Exception:
                pass
    return {"ok": True, "documents": results, "errors": errors}


@router.post("/rag/kbs/{kb_id}/ingest-path")
async def ingest_path(kb_id: str, body: IngestPathBody):
    store = get_store()
    if not store.get_kb(kb_id):
        raise HTTPException(404, "Knowledge base not found")
    try:
        doc = await asyncio.to_thread(
            rag.ingest_path, kb_id, body.path, name=body.name, copy=True
        )
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "document": doc}


@router.delete("/rag/documents/{doc_id}")
async def delete_document(doc_id: str):
    ok = await asyncio.to_thread(rag.delete_document, doc_id)
    if not ok:
        raise HTTPException(404, "Document not found")
    return {"ok": True}


@router.post("/rag/search")
async def rag_search(body: RAGSearchBody):
    if not body.kb_ids:
        raise HTTPException(400, "Select at least one knowledge base")
    results = await asyncio.to_thread(rag.search, body.kb_ids, body.query, body.top_k)
    return {"ok": True, "results": results, "context": rag.build_context(results)}


# --------------------------------------------------------------------- skills
class SkillBody(BaseModel):
    id: str | None = None
    name: str = ""
    description: str = ""
    content: str = ""


class SkillToggle(BaseModel):
    enabled: bool


@router.get("/skills")
async def list_skills():
    return {"skills": skills.list_skills(), "dir": str(config.SKILLS_DIR)}


@router.get("/skills/{skill_id}")
async def get_skill(skill_id: str):
    skill = skills.get_skill(skill_id)
    if not skill:
        raise HTTPException(404, "Skill not found")
    return {"skill": skill}


@router.post("/skills")
async def save_skill(body: SkillBody):
    if not body.content.strip():
        raise HTTPException(400, "Skill content is required")
    skill_id = body.id or body.name
    if not skill_id:
        raise HTTPException(400, "Skill id or name is required")
    try:
        skill = await asyncio.to_thread(
            skills.save_skill, skill_id, body.content, body.name, body.description
        )
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "skill": skill}


@router.patch("/skills/{skill_id}/toggle")
async def toggle_skill(skill_id: str, body: SkillToggle):
    if not skills.get_skill(skill_id):
        raise HTTPException(404, "Skill not found")
    return {"ok": True, **skills.set_enabled(skill_id, body.enabled)}


@router.delete("/skills/{skill_id}")
async def delete_skill(skill_id: str):
    if not skills.delete_skill(skill_id):
        raise HTTPException(404, "Skill not found")
    return {"ok": True}


# ------------------------------------------------------------------ web search
class WebSearchBody(BaseModel):
    query: str
    max_results: int = 5


class WebFetchBody(BaseModel):
    url: str


@router.post("/web/search")
async def web_search(body: WebSearchBody):
    result = await asyncio.to_thread(websearch.search, body.query, body.max_results)
    return result


@router.post("/web/fetch")
async def web_fetch(body: WebFetchBody):
    result = await asyncio.to_thread(websearch.fetch_page, body.url)
    return result


# ------------------------------------------------------------------- providers
class ProviderBody(BaseModel):
    provider: dict


@router.get("/providers")
async def get_providers():
    settings = get_store().get_settings()
    return {"providers": public_settings(settings).get("providers", [])}


@router.post("/providers/upsert")
async def upsert_provider(body: ProviderBody):
    store = get_store()
    provider = dict(body.provider)
    provider["id"] = slugify(provider.get("id") or provider.get("name") or "provider")
    if not provider.get("name"):
        provider["name"] = provider["id"].replace("-", " ").title()
    provider["type"] = (provider.get("type") or "openai").lower()
    models = provider.get("models") or []
    if isinstance(models, str):
        models = [m.strip() for m in models.split(",") if m.strip()]
    provider["models"] = models
    old = list(store.get_setting("providers", []) or [])
    providers = [p for p in old if p.get("id") != provider["id"]]
    providers.append(provider)
    providers = merge_provider_secrets(providers, old)
    store.set_setting("providers", providers)
    return {"ok": True, "providers": public_settings(store.get_settings()).get("providers", [])}


@router.delete("/providers/{provider_id}")
async def delete_provider(provider_id: str):
    store = get_store()
    old = list(store.get_setting("providers", []) or [])
    providers = [p for p in old if p.get("id") != provider_id]
    store.set_setting("providers", providers)
    return {"ok": True, "providers": public_settings(store.get_settings()).get("providers", [])}


@router.post("/providers/test")
async def test_provider(body: ProviderBody):
    provider = dict(body.provider)
    provider["id"] = slugify(provider.get("id") or provider.get("name") or "provider")
    result = await engine.test_provider(provider)
    return result
