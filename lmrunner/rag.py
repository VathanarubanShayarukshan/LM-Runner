"""Lightweight, dependency-free RAG (text extraction + BM25 retrieval)."""
from __future__ import annotations

import math
import re
import shutil
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

from . import config
from .store import get_store
from .utils import slugify, truncate

TEXT_EXTENSIONS = {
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
}

_TOKEN_RE = re.compile(r"[A-Za-z0-9_\u0B80-\u0BFF]+")
_STOP = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "of",
    "to",
    "in",
    "is",
    "are",
    "for",
    "on",
    "with",
    "as",
    "by",
    "at",
    "be",
    "this",
    "that",
    "it",
    "from",
}


def _tokenize(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN_RE.findall(text or "") if len(t) > 1 and t.lower() not in _STOP]


def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(path))
            pages = []
            for page in reader.pages[:300]:
                try:
                    pages.append(page.extract_text() or "")
                except Exception:
                    continue
            return "\n\n".join(pages)
        except Exception as exc:
            return f"[Could not extract PDF text: {exc}]"
    if suffix == ".docx":
        try:
            with zipfile.ZipFile(path) as zf:
                xml = zf.read("word/document.xml")
            root = ElementTree.fromstring(xml)
            ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            paragraphs = []
            for para in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"):
                texts = [node.text or "" for node in para.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")]
                if texts:
                    paragraphs.append("".join(texts))
            return "\n\n".join(paragraphs)
        except Exception as exc:
            return f"[Could not extract DOCX text: {exc}]"
    if suffix in {".html", ".htm"}:
        from .utils import strip_html

        return strip_html(path.read_text(encoding="utf-8", errors="replace"))
    if suffix in TEXT_EXTENSIONS or suffix == "":
        return path.read_text(encoding="utf-8", errors="replace")
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def chunk_text(text: str, target: int = 900, overlap: int = 140) -> list[str]:
    text = re.sub(r"\r\n?", "\n", text or "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        return []
    if len(text) <= target:
        return [text]

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        if not current:
            current = para
            continue
        if len(current) + len(para) + 2 <= target:
            current += "\n\n" + para
        else:
            chunks.append(current)
            # Overlap: keep the tail of the previous chunk when it is useful.
            tail = current[-overlap:] if len(current) > overlap else ""
            current = (tail + "\n\n" + para).strip() if tail else para
    if current:
        chunks.append(current)

    # Split any still-oversized chunk by sentences / hard cuts.
    result: list[str] = []
    for chunk in chunks:
        if len(chunk) <= target * 1.6:
            result.append(chunk)
            continue
        sentences = re.split(r"(?<=[.!?।])\s+", chunk)
        buf = ""
        for sentence in sentences:
            if len(buf) + len(sentence) <= target:
                buf = (buf + " " + sentence).strip()
            else:
                if buf:
                    result.append(buf)
                buf = sentence
        if buf:
            result.append(buf)
        while result and len(result[-1]) > target * 2:
            long = result.pop()
            for i in range(0, len(long), target):
                result.append(long[i : i + target])
    return [c for c in result if c.strip()]


def _knowledge_dir(kb_id: str) -> Path:
    path = config.KNOWLEDGE_DIR / kb_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def ingest_bytes(kb_id: str, name: str, data: bytes) -> dict:
    store = get_store()
    kb = store.get_kb(kb_id)
    if not kb:
        raise ValueError("Knowledge base not found")
    folder = _knowledge_dir(kb_id)
    safe_name = slugify(Path(name).stem) + Path(name).suffix.lower()
    dest = folder / safe_name
    counter = 1
    while dest.exists():
        dest = folder / f"{slugify(Path(name).stem)}-{counter}{Path(name).suffix.lower()}"
        counter += 1
    dest.write_bytes(data)
    return ingest_path(kb_id, dest, name=name, copy=False)


def ingest_path(kb_id: str, path: str | Path, name: str | None = None, copy: bool = True) -> dict:
    store = get_store()
    kb = store.get_kb(kb_id)
    if not kb:
        raise ValueError("Knowledge base not found")
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise ValueError(f"File not found: {source}")
    size = source.stat().st_size
    if size > 200 * 1024 * 1024:
        raise ValueError("File is larger than 200 MB")
    text = extract_text(source)
    if not text.strip():
        raise ValueError("No extractable text found in this file")
    chunks = chunk_text(text)
    if not chunks:
        raise ValueError("No text chunks produced")
    dest = source
    if copy:
        folder = _knowledge_dir(kb_id)
        dest = folder / f"{slugify(source.stem)}{source.suffix.lower()}"
        counter = 1
        while dest.exists() and dest.resolve() != source:
            dest = folder / f"{slugify(source.stem)}-{counter}{source.suffix.lower()}"
            counter += 1
        shutil.copy2(source, dest)
    doc = store.add_document(
        kb_id=kb_id,
        name=name or source.name,
        path=str(dest),
        size_bytes=size,
        chunks=len(chunks),
    )
    store.add_chunks(doc["id"], kb_id, chunks)
    return {**doc, "chunks": len(chunks), "extracted_chars": len(text)}


def delete_document(doc_id: str, delete_file: bool = True) -> bool:
    store = get_store()
    doc = store.get_document(doc_id)
    if not doc:
        return False
    if delete_file:
        try:
            path = Path(doc["path"])
            if path.is_file() and config.KNOWLEDGE_DIR in path.resolve().parents:
                path.unlink()
        except Exception:
            pass
    store.delete_document(doc_id)
    return True


_CACHE: dict[str, dict] = {}


def _index(kb_id: str) -> dict:
    store = get_store()
    chunks = store.list_chunks(kb_id)
    signature = (len(chunks), max((c["id"] for c in chunks), default=""))
    cached = _CACHE.get(kb_id)
    if cached and cached["signature"] == signature:
        return cached
    docs = []
    df: Counter = Counter()
    total_len = 0
    for row in chunks:
        tokens = _tokenize(row["text"])
        if not tokens:
            continue
        docs.append({"row": row, "tokens": tokens, "tf": Counter(tokens), "len": len(tokens)})
        df.update(set(tokens))
        total_len += len(tokens)
    index = {
        "signature": signature,
        "docs": docs,
        "df": df,
        "n": len(docs),
        "avgdl": (total_len / len(docs)) if docs else 0.0,
    }
    _CACHE[kb_id] = index
    return index


def search(kb_ids: list[str], query: str, top_k: int = 5) -> list[dict]:
    query_terms = _tokenize(query)
    if not query_terms or not kb_ids:
        return []
    scored: list[dict] = []
    k1, b = 1.5, 0.75
    for kb_id in kb_ids:
        index = _index(kb_id)
        n = index["n"]
        if not n:
            continue
        avgdl = index["avgdl"] or 1.0
        for doc in index["docs"]:
            score = 0.0
            for term in set(query_terms):
                tf = doc["tf"].get(term, 0)
                if not tf:
                    continue
                df = index["df"].get(term, 0)
                idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
                score += idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * doc["len"] / avgdl))
            if score > 0:
                row = doc["row"]
                scored.append(
                    {
                        "kb_id": kb_id,
                        "doc_id": row["doc_id"],
                        "document": row["document_name"],
                        "path": row.get("document_path", ""),
                        "chunk": row["idx"],
                        "text": row["text"],
                        "score": round(score, 4),
                    }
                )
    scored.sort(key=lambda item: item["score"], reverse=True)
    # De-duplicate overlapping chunks from the same document.
    chosen: list[dict] = []
    seen: set[tuple] = set()
    for item in scored:
        key = (item["doc_id"], item["chunk"])
        if key in seen:
            continue
        seen.add(key)
        chosen.append(item)
        if len(chosen) >= top_k:
            break
    return chosen


def build_context(results: list[dict], max_chars: int = 9000) -> str:
    if not results:
        return ""
    parts = []
    used = 0
    for idx, item in enumerate(results, 1):
        body = truncate(item["text"].strip(), 2400)
        block = f"[S{idx}] {item['document']} (chunk {item['chunk'] + 1})\n{body}"
        if used + len(block) > max_chars:
            break
        parts.append(block)
        used += len(block)
    if not parts:
        return ""
    return (
        "Reference material from the user's knowledge base. Use it when relevant and cite as [S1], [S2]:\n\n"
        + "\n\n---\n\n".join(parts)
    )


def context_for_query(kb_ids: list[str], query: str, top_k: int | None = None) -> tuple[str, list[dict]]:
    store = get_store()
    top_k = top_k or int(store.get_setting("rag_top_k", 5) or 5)
    results = search(kb_ids, query, top_k=top_k)
    return build_context(results), results
