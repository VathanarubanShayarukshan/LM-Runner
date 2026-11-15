"""Markdown skills (`skills/*.md`) with slash-command support."""
from __future__ import annotations

import re
from pathlib import Path

from . import config
from .utils import slugify, utcnow

DEFAULT_SKILLS = {
    "web-researcher": {
        "name": "Web Researcher",
        "description": "Search the web, compare sources and answer with citations.",
        "body": """# Web Researcher

When this skill is active:
1. Break the question into 2–4 search queries.
2. Use the `web_search` tool, then `fetch_url` for the most relevant pages.
3. Prefer primary sources and recent information.
4. Answer with a short summary and cite sources as [title](url).
5. Say clearly when sources disagree or when information is missing.
""",
    },
    "tamil-writer": {
        "name": "Tamil Writer",
        "description": "Write natural, clear Tamil (தமிழ்) with optional English technical terms.",
        "body": """# Tamil Writer

- Write in natural, conversational Tamil unless the user asks for formal Tamil.
- Keep technical names (GGUF, VRAM, API) in English when translating them would confuse.
- Use short sentences. Avoid machine-translated sounding phrases.
- If the user mixes Tamil and English, reply in the same style.
""",
    },
    "code-reviewer": {
        "name": "Code Reviewer",
        "description": "Review code for bugs, security issues and maintainability.",
        "body": """# Code Reviewer

- Start with correctness and security; then performance; then style.
- Cite exact file paths and line numbers when available.
- Suggest concrete patches, not vague advice.
- Call out missing tests and edge cases.
- Never invent code that was not shown — ask for the file if needed.
""",
    },
}


def ensure_default_skills() -> None:
    config.SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    if any(config.SKILLS_DIR.rglob("*.md")):
        return
    for slug, data in DEFAULT_SKILLS.items():
        path = config.SKILLS_DIR / f"{slug}.md"
        path.write_text(
            "---\n"
            f"name: {data['name']}\n"
            f"description: {data['description']}\n"
            "---\n\n"
            f"{data['body']}",
            encoding="utf-8",
        )


def parse_frontmatter(text: str) -> tuple[dict, str]:
    meta: dict = {}
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            raw = parts[1]
            body = parts[2].lstrip("\n")
            try:
                import yaml

                loaded = yaml.safe_load(raw)
                if isinstance(loaded, dict):
                    meta = {str(k): v for k, v in loaded.items()}
            except Exception:
                for line in raw.splitlines():
                    if ":" in line:
                        key, value = line.split(":", 1)
                        meta[key.strip()] = value.strip().strip("\"'")
    return meta, body


def _skill_files() -> list[Path]:
    config.SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    return sorted(
        [p for p in config.SKILLS_DIR.rglob("*.md") if p.is_file()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )


def _skill_id(path: Path) -> str:
    if path.name.lower() == "skill.md":
        return slugify(path.parent.name)
    return slugify(path.stem)


def _load(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    meta, body = parse_frontmatter(text)
    skill_id = _skill_id(path)
    name = str(meta.get("name") or path.stem.replace("-", " ").title())
    description = str(meta.get("description") or first_paragraph(body))
    return {
        "id": skill_id,
        "name": name,
        "description": description,
        "path": str(path),
        "body": body.strip(),
        "raw": text,
        "updated_at": utcnow(),
    }


def first_paragraph(text: str) -> str:
    for line in text.splitlines():
        line = line.strip("# ").strip()
        if line:
            return line[:160]
    return ""


def list_skills() -> list[dict]:
    skills = []
    for path in _skill_files():
        try:
            skills.append(_load(path))
        except Exception:
            continue
    enabled_map = _enabled_map()
    for skill in skills:
        skill["enabled"] = bool(enabled_map.get(skill["id"], True))
    return skills


def _enabled_map() -> dict:
    from .store import get_store

    value = get_store().get_setting("skills_enabled", {})
    return value if isinstance(value, dict) else {}


def set_enabled(skill_id: str, enabled: bool) -> dict:
    from .store import get_store

    mapping = _enabled_map()
    mapping[skill_id] = bool(enabled)
    get_store().set_setting("skills_enabled", mapping)
    return {"id": skill_id, "enabled": bool(enabled)}


def enabled_skills() -> list[dict]:
    return [s for s in list_skills() if s.get("enabled", True)]


def get_skill(skill_id: str) -> dict | None:
    for skill in list_skills():
        if skill["id"] == skill_id or slugify(skill["name"]) == skill_id:
            return skill
    return None


def save_skill(skill_id: str, body: str, name: str = "", description: str = "") -> dict:
    skill_id = slugify(skill_id)
    if not skill_id:
        raise ValueError("Skill name is required")
    existing = get_skill(skill_id)
    if existing:
        path = Path(existing["path"])
    else:
        path = config.SKILLS_DIR / f"{skill_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = body.strip()
    if not body.startswith("---"):
        name = name or skill_id.replace("-", " ").title()
        description = description or first_paragraph(body)
        body = f"---\nname: {name}\ndescription: {description}\n---\n\n{body}"
    path.write_text(body + "\n", encoding="utf-8")
    return _load(path)


def delete_skill(skill_id: str) -> bool:
    skill = get_skill(skill_id)
    if not skill:
        return False
    path = Path(skill["path"])
    try:
        path.unlink()
        if path.name.lower() == "skill.md" and path.parent != config.SKILLS_DIR:
            try:
                path.parent.rmdir()
            except OSError:
                pass
        return True
    except OSError:
        return False


def parse_slash(text: str) -> tuple[dict | None, str]:
    m = re.match(r"^/([a-zA-Z0-9_-]+)(?:\s+([\s\S]*))?$", text.strip())
    if not m:
        return None, text
    skill = get_skill(slugify(m.group(1)))
    if not skill:
        return None, text
    return skill, (m.group(2) or "").strip() or f"Use the {skill['name']} skill."


def context_for(skill_ids: list[str]) -> str:
    blocks = []
    for sid in skill_ids:
        skill = get_skill(sid)
        if skill and skill.get("enabled", True):
            blocks.append(f"## Skill: {skill['name']}\n{skill['description']}\n\n{skill['body']}")
    if not blocks:
        return ""
    return "The user enabled these skills. Follow their instructions:\n\n" + "\n\n".join(blocks)


def prompt_index() -> str:
    skills = enabled_skills()
    if not skills:
        return ""
    lines = ["Available skills (users can invoke with /skill-id):"]
    for skill in skills:
        lines.append(f"- {skill['id']}: {skill['name']} — {skill['description']}")
    return "\n".join(lines)
