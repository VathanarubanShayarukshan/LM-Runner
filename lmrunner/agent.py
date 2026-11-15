"""Agentic tool loop (prompt-based tool protocol, works with local & external models)."""
from __future__ import annotations

import asyncio
import ast
import json
import re
import subprocess
import time
from pathlib import Path

from . import config, rag, skills, websearch
from .engine import EngineError, complete_chat, stream_chat
from .jobs import JobCtx
from .utils import creation_flags, safe_join, truncate

TOOL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.I | re.S)
FENCE_RE = re.compile(r"```(?:json|tool_code)?\s*(.*?)\s*```", re.I | re.S)
CALL_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*(\{.*\})\s*\)", re.S
)

TOOL_DOCS = """Available tools:

1. web_search — search the web
   arguments: {"query": "search terms"}
2. fetch_url — download and read a web page
   arguments: {"url": "https://..."}
3. rag_search — search the user's knowledge base
   arguments: {"query": "search terms"}
4. list_files — list files in the agent workspace
   arguments: {"path": "."}
5. read_file — read a text file from the agent workspace
   arguments: {"path": "notes/file.md"}
6. write_file — create or overwrite a text file in the agent workspace
   arguments: {"path": "notes/file.md", "content": "..."}
7. use_skill — load a markdown skill's full instructions
   arguments: {"name": "skill-id"}
8. current_time — get the current date and time
   arguments: {}
9. run_command — run a shell command inside the agent workspace (60s limit)
   arguments: {"command": "dir"}  (use Windows commands such as dir/type, or python)

To use a tool, reply with ONLY this format (no markdown, no extra text):
<tool_call>{"name": "web_search", "arguments": {"query": "..."}}</tool_call>

After you receive a TOOL RESULT message, continue working. When you have enough
information, write the final answer normally without any <tool_call> block.
"""


def build_system_prompt(ctx: JobCtx, tool_config: dict, extra_context: str = "") -> str:
    workspace = Path(tool_config.get("workspace") or config.WORKSPACE_DIR)
    workspace.mkdir(parents=True, exist_ok=True)
    today = time.strftime("%Y-%m-%d")
    skill_index = skills.prompt_index()
    parts = [
        "You are LM Runner Agent, a careful local AI assistant running on the user's machine.",
        f"Today's date is {today}.",
        f"Agent workspace: {workspace}",
        "Use tools only when they genuinely help. Never invent tool results.",
        "When using web sources, include markdown links and mention the source date when known.",
        "Answer in the user's language. If the user writes Tamil, answer in Tamil.",
        TOOL_DOCS,
    ]
    if skill_index:
        parts.append(skill_index)
    if extra_context:
        parts.append(extra_context)
    return "\n\n".join(parts)


def available_tools(tool_config: dict) -> set[str]:
    tools = {"current_time", "list_files", "read_file", "write_file", "run_command", "rag_search", "use_skill"}
    if tool_config.get("web", True):
        tools.update({"web_search", "fetch_url"})
    return tools


def _balanced_object(text: str) -> str:
    """Extract the first complete JSON object, respecting nested braces/strings.

    The old regex used a non-greedy `\\{.*?\\}` which stopped at the first `}`
    inside `"arguments": {"query": ...}` and made every real tool call fail to
    parse. This walks the string instead.
    """
    start = text.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return text[start : index + 1]
        start = text.find("{", start + 1)
    return ""


def _decode_object(raw: str) -> dict | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    candidates = [raw]
    balanced = _balanced_object(raw)
    if balanced and balanced != raw:
        candidates.append(balanced)
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except Exception:
            try:
                data = ast.literal_eval(candidate)
            except Exception:
                continue
        if isinstance(data, dict):
            return data
    return None


def _tool_from_dict(data: dict) -> dict | None:
    # OpenAI-style {"tool_calls": [{"function": {"name": ..., "arguments": ...}}]}
    calls = data.get("tool_calls")
    if isinstance(calls, list) and calls:
        first = calls[0]
        if isinstance(first, dict):
            function = first.get("function") if isinstance(first.get("function"), dict) else first
            name = function.get("name")
            arguments = (
                function.get("arguments")
                or function.get("args")
                or function.get("parameters")
                or {}
            )
            if name:
                return _finish_call(str(name), arguments)
    function = data.get("function")
    if isinstance(function, dict) and function.get("name"):
        return _finish_call(
            str(function["name"]),
            function.get("arguments") or function.get("parameters") or {},
        )
    name = data.get("name") or data.get("tool") or data.get("tool_name")
    arguments = (
        data.get("arguments")
        if "arguments" in data
        else data.get("args")
        if "args" in data
        else data.get("parameters")
        if "parameters" in data
        else data.get("input")
    )
    if not name:
        return None
    return _finish_call(str(name), arguments or {})


def _finish_call(name: str, arguments) -> dict:
    if isinstance(arguments, str):
        parsed = _decode_object(arguments)
        arguments = parsed if isinstance(parsed, dict) else {"input": arguments}
    if not isinstance(arguments, dict):
        arguments = {}
    return {"name": name.strip(), "arguments": arguments}


def parse_tool_call(text: str) -> dict | None:
    if not text:
        return None
    # 1) Explicit <tool_call> blocks (take the first non-empty one).
    matches = [m.group(1) for m in TOOL_RE.finditer(text) if (m.group(1) or "").strip()]
    # 2) ```json blocks, 3) a JSON object anywhere in the reply.
    fences = [m.group(1) for m in FENCE_RE.finditer(text) if (m.group(1) or "").strip()]
    candidates: list[str] = []
    candidates.extend(matches)
    candidates.extend(fences)
    stripped = text.strip()
    if stripped.startswith("{") or "{" in stripped:
        candidates.append(stripped)
    for candidate in candidates:
        # A bare `web_search({"query": "x"})` call.
        call_match = CALL_RE.search(candidate)
        if call_match and not candidate.lstrip().startswith("{"):
            return _finish_call(call_match.group(1), call_match.group(2))
        data = _decode_object(candidate)
        if data:
            result = _tool_from_dict(data)
            if result:
                return result
    # Last resort: scan for the first balanced object in the text.
    data = _decode_object(_balanced_object(text))
    return _tool_from_dict(data) if data else None


def _workspace(tool_config: dict) -> Path:
    path = Path(tool_config.get("workspace") or config.WORKSPACE_DIR).expanduser().resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def execute_tool(name: str, arguments: dict, tool_config: dict) -> str:
    allowed = available_tools(tool_config)
    if name not in allowed:
        return f"ERROR: tool `{name}` is not enabled. Enabled tools: {', '.join(sorted(allowed))}"
    try:
        if name == "current_time":
            return f"Local time: {time.strftime('%Y-%m-%d %H:%M:%S %Z')}\nUTC: {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())}"
        if name == "web_search":
            query = str(arguments.get("query") or "").strip()
            if not query:
                return "ERROR: missing query"
            payload = websearch.search(query, max_results=int(arguments.get("max_results") or 5))
            return truncate(websearch.format_results(payload), 9000)
        if name == "fetch_url":
            url = str(arguments.get("url") or "").strip()
            payload = websearch.fetch_page(url)
            if not payload.get("ok"):
                return f"ERROR: {payload.get('error')}"
            return f"Title: {payload.get('title')}\nURL: {payload.get('url')}\n\n{payload.get('text')}"
        if name == "rag_search":
            query = str(arguments.get("query") or "").strip()
            kb_ids = arguments.get("kb_ids") or tool_config.get("kb_ids") or []
            if isinstance(kb_ids, str):
                kb_ids = [kb_ids]
            if not kb_ids:
                from .store import get_store

                kb_ids = [kb["id"] for kb in get_store().list_kbs()]
            results = rag.search(kb_ids, query, top_k=int(arguments.get("top_k") or 5))
            if not results:
                return "No matching knowledge base content."
            return truncate(rag.build_context(results), 9000)
        if name == "list_files":
            root = _workspace(tool_config)
            target = safe_join(root, str(arguments.get("path") or "."))
            if not target.exists():
                return "ERROR: path does not exist"
            lines = []
            items = [target] if target.is_file() else sorted(target.rglob("*"))
            for item in items[:300]:
                try:
                    rel = item.relative_to(root)
                except ValueError:
                    rel = item
                if item.is_dir():
                    lines.append(f"{rel}/")
                else:
                    lines.append(f"{rel} ({item.stat().st_size} bytes)")
            return "\n".join(lines) or "(empty workspace)"
        if name == "read_file":
            root = _workspace(tool_config)
            target = safe_join(root, str(arguments.get("path") or ""))
            if not target.is_file():
                return "ERROR: file not found"
            if target.stat().st_size > 1024 * 1024:
                return "ERROR: file is larger than 1 MB"
            return truncate(target.read_text(encoding="utf-8", errors="replace"), 30000)
        if name == "write_file":
            root = _workspace(tool_config)
            target = safe_join(root, str(arguments.get("path") or ""))
            content = str(arguments.get("content") or "")
            if len(content) > 1024 * 1024:
                return "ERROR: content is larger than 1 MB"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return f"Wrote {target.relative_to(root)} ({len(content)} chars)"
        if name == "run_command":
            root = _workspace(tool_config)
            cmd = str(arguments.get("command") or "").strip()
            if not cmd:
                return "ERROR: missing command"
            try:
                # Commands run inside the agent workspace with no console popup.
                result = subprocess.run(
                    cmd,
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    shell=True,
                    timeout=max(5, min(300, int(arguments.get("timeout") or 60))),
                    creationflags=creation_flags(),
                )
                output = []
                if result.stdout:
                    output.append(f"STDOUT:\n{result.stdout}")
                if result.stderr:
                    output.append(f"STDERR:\n{result.stderr}")
                output.append(f"EXIT CODE: {result.returncode}")
                return truncate("\n\n".join(output), 9000)
            except subprocess.TimeoutExpired:
                return "ERROR: Command timed out"
            except Exception as exc:
                return f"ERROR executing command: {type(exc).__name__}: {exc}"
        if name == "use_skill":
            skill_name = str(arguments.get("name") or arguments.get("skill") or "")
            skill = skills.get_skill(skill_name)
            if not skill:
                return f"ERROR: skill `{skill_name}` not found. Available: {', '.join(s['id'] for s in skills.enabled_skills())}"
            return f"# Skill: {skill['name']}\n\n{skill['body']}"
    except Exception as exc:
        return f"ERROR: {type(exc).__name__}: {exc}"
    return f"ERROR: unknown tool `{name}`"


def _merge_usage(total: dict, meta: dict | None) -> None:
    if not meta:
        return
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        total[key] = int(total.get(key, 0)) + int(meta.get(key, 0) or 0)
    if meta.get("tok_per_sec"):
        total["tok_per_sec"] = meta["tok_per_sec"]


async def run_agent(
    ctx: JobCtx,
    *,
    model_ref: str,
    messages: list[dict],
    options: dict,
    tool_config: dict,
    extra_context: str = "",
) -> dict:
    system_prompt = build_system_prompt(ctx, tool_config, extra_context)
    history = [{"role": "system", "content": system_prompt}] + messages
    max_steps = int(tool_config.get("max_steps") or options.get("agent_max_steps") or 6)
    usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    steps: list[dict] = []
    final_text = ""

    for step_index in range(max_steps + 1):
        ctx.check()
        ctx.progress(
            message=(
                f"Agent thinking (step {step_index + 1}/{max_steps + 1})…"
                if step_index < max_steps
                else "Agent writing final answer…"
            )
        )
        content_parts: list[str] = []
        meta = None
        async for kind, value, event_meta in stream_chat(model_ref, history, options):
            ctx.check()
            if kind == "token":
                content_parts.append(value)
                ctx.token(value)
            elif kind == "reasoning":
                ctx.token(value, channel="reasoning")
            elif kind == "done":
                meta = event_meta
        _merge_usage(usage_total, meta)
        content = "".join(content_parts)
        call = parse_tool_call(content)
        if not call:
            final_text = content
            break
        if step_index >= max_steps:
            # Out of steps: ask for a final answer without tools.
            ctx.reset_content()
            ctx.set_result(reasoning="")
            history.append({"role": "assistant", "content": content})
            history.append(
                {
                    "role": "user",
                    "content": "Tool limit reached. Answer the original question now using the information you already have. Do not call another tool.",
                }
            )
            ctx.progress(message="Agent writing final answer…")
            parts = []
            async for kind, value, event_meta in stream_chat(model_ref, history, options):
                ctx.check()
                if kind == "token":
                    parts.append(value)
                    ctx.token(value)
                elif kind == "reasoning":
                    ctx.token(value, channel="reasoning")
                elif kind == "done":
                    _merge_usage(usage_total, event_meta)
            final_text = "".join(parts)
            break

        # Tool call: remove the raw JSON from the visible answer and run the tool.
        tool_name = call["name"]
        args = call["arguments"]
        ctx.reset_content()
        ctx.set_result(reasoning="")
        step = {
            "index": step_index,
            "tool": tool_name,
            "arguments": args,
            "status": "running",
            "started_at": time.time(),
            "result": "",
        }
        steps.append(step)
        ctx.add_step(step)
        ctx.progress(message=f"Using tool: {tool_name}…")
        started = time.time()
        result = await asyncio.to_thread(execute_tool, tool_name, args, tool_config)
        elapsed = round(time.time() - started, 2)
        step.update(
            {
                "status": "done",
                "elapsed": elapsed,
                "result": truncate(result, 4000),
                "result_chars": len(result),
            }
        )
        ctx.update_step(step_index, status="done", elapsed=elapsed, result=truncate(result, 4000))
        history.append({"role": "assistant", "content": content})
        history.append(
            {
                "role": "user",
                "content": f"TOOL RESULT ({tool_name}):\n{truncate(result, 9000)}\n\nContinue. Use another tool if needed, otherwise answer normally.",
            }
        )
        ctx.set_result(steps=steps)

    if final_text is None:
        final_text = ""
    ctx.set_result(usage=usage_total, steps=steps, content=ctx.content)
    return {"content": final_text, "usage": usage_total, "steps": steps}
