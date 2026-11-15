"""Web search and page fetching used by the agent."""
from __future__ import annotations

import re
from html import unescape
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import httpx

from .store import get_store
from .utils import strip_html, truncate

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_HEADERS = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.8,ta;q=0.7"}


def _clean(value: str) -> str:
    return unescape(re.sub(r"(?is)<[^>]+>", " ", value or "")).strip()


def _unwrap_ddg(url: str) -> str:
    if url.startswith("//"):
        url = "https:" + url
    if "duckduckgo.com/l/" in url:
        try:
            params = parse_qs(urlparse(url).query)
            if "uddg" in params:
                return unquote(params["uddg"][0])
        except Exception:
            pass
    return url


def _duckduckgo(query: str, max_results: int) -> list[dict]:
    errors = []
    for endpoint in ("https://html.duckduckgo.com/html/", "https://lite.duckduckgo.com/lite/"):
        try:
            with httpx.Client(timeout=25, follow_redirects=True, headers=_HEADERS) as client:
                if "html" in endpoint:
                    resp = client.get(endpoint, params={"q": query})
                else:
                    resp = client.get(endpoint, params={"q": query})
                resp.raise_for_status()
                html = resp.text
            results = _parse_ddg(html, max_results)
            if results:
                return results
            errors.append(f"{endpoint}: no results parsed")
        except Exception as exc:
            errors.append(f"{endpoint}: {exc}")
    raise RuntimeError("; ".join(errors) or "Web search failed")


def _parse_ddg(html: str, max_results: int) -> list[dict]:
    results: list[dict] = []
    if 'class="result__a"' in html or "result__a" in html:
        link_re = re.compile(
            r'<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
            re.I | re.S,
        )
        snippet_re = re.compile(
            r'<a[^>]*class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</a>', re.I | re.S
        )
        matches = list(link_re.finditer(html))
        for idx, match in enumerate(matches[: max_results * 2]):
            url = _unwrap_ddg(unescape(match.group(1)))
            title = _clean(match.group(2))
            if not url.startswith("http") or not title:
                continue
            next_pos = matches[idx + 1].start() if idx + 1 < len(matches) else len(html)
            chunk = html[match.end() : next_pos]
            sm = snippet_re.search(chunk)
            snippet = _clean(sm.group(1)) if sm else ""
            results.append({"title": title, "url": url, "snippet": snippet})
            if len(results) >= max_results:
                break
        return results

    # Lite version: rows contain a link and a snippet cell.
    link_re = re.compile(r'<a[^>]*class="result-link"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.I | re.S)
    for match in link_re.finditer(html):
        url = _unwrap_ddg(unescape(match.group(1)))
        title = _clean(match.group(2))
        if url.startswith("http") and title:
            results.append({"title": title, "url": url, "snippet": ""})
        if len(results) >= max_results:
            break
    return results


def _tavily(query: str, api_key: str, max_results: int) -> list[dict]:
    with httpx.Client(timeout=40, headers=_HEADERS) as client:
        resp = client.post(
            "https://api.tavily.com/search",
            json={
                "api_key": api_key,
                "query": query,
                "max_results": max_results,
                "search_depth": "basic",
                "include_answer": False,
            },
        )
        resp.raise_for_status()
        data = resp.json()
    return [
        {
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "snippet": item.get("content", ""),
        }
        for item in data.get("results", [])[:max_results]
    ]


def _brave(query: str, api_key: str, max_results: int) -> list[dict]:
    with httpx.Client(timeout=30, headers={**_HEADERS, "X-Subscription-Token": api_key}) as client:
        resp = client.get(
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": query, "count": max_results},
        )
        resp.raise_for_status()
        data = resp.json()
    results = []
    for item in (data.get("web", {}) or {}).get("results", [])[:max_results]:
        results.append(
            {
                "title": _clean(item.get("title", "")),
                "url": item.get("url", ""),
                "snippet": _clean(item.get("description", "")),
            }
        )
    return results


def _serper(query: str, api_key: str, max_results: int) -> list[dict]:
    with httpx.Client(timeout=30, headers={**_HEADERS, "X-API-KEY": api_key}) as client:
        resp = client.post(
            "https://google.serper.dev/search", json={"q": query, "num": max_results}
        )
        resp.raise_for_status()
        data = resp.json()
    return [
        {"title": i.get("title", ""), "url": i.get("link", ""), "snippet": i.get("snippet", "")}
        for i in (data.get("organic", []) or [])[:max_results]
    ]


def search(query: str, max_results: int = 5, provider: str | None = None, api_key: str | None = None) -> dict:
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "Empty search query", "results": []}
    store = get_store()
    provider = (provider or store.get_setting("web_search_provider", "duckduckgo") or "duckduckgo").lower()
    api_key = api_key if api_key is not None else str(store.get_setting("web_search_api_key", "") or "")
    try:
        if provider == "tavily" and api_key:
            results = _tavily(query, api_key, max_results)
        elif provider == "brave" and api_key:
            results = _brave(query, api_key, max_results)
        elif provider == "serper" and api_key:
            results = _serper(query, api_key, max_results)
        else:
            provider = "duckduckgo"
            results = _duckduckgo(query, max_results)
        return {"ok": True, "provider": provider, "query": query, "results": results}
    except Exception as exc:
        return {"ok": False, "provider": provider, "query": query, "error": str(exc), "results": []}


def fetch_page(url: str, max_chars: int = 12000) -> dict:
    if not re.match(r"^https?://", url or "", re.I):
        return {"ok": False, "error": "Only http(s) URLs are supported"}
    try:
        with httpx.Client(timeout=30, follow_redirects=True, headers=_HEADERS) as client:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                content_type = resp.headers.get("content-type", "")
                if not any(x in content_type for x in ("text", "html", "json", "xml", "plain")):
                    return {"ok": False, "error": f"Unsupported content type: {content_type}"}
                chunks = []
                total = 0
                for chunk in resp.iter_text():
                    chunks.append(chunk)
                    total += len(chunk)
                    if total > 2_000_000:
                        break
                html = "".join(chunks)
        title = ""
        m = re.search(r"(?is)<title[^>]*>(.*?)</title>", html)
        if m:
            title = _clean(m.group(1))
        text = strip_html(html)
        if content_type.startswith("application/json"):
            text = html
        return {
            "ok": True,
            "url": str(resp.url),
            "title": title,
            "text": truncate(text, max_chars),
            "chars": len(text),
        }
    except Exception as exc:
        return {"ok": False, "url": url, "error": str(exc)}


def format_results(payload: dict) -> str:
    if not payload.get("ok"):
        return f"Web search failed: {payload.get('error', 'unknown error')}"
    lines = [f"Web search results for: {payload.get('query', '')}"]
    for idx, item in enumerate(payload.get("results", []), 1):
        lines.append(f"[{idx}] {item['title']}\n{item['url']}\n{item.get('snippet', '')}")
    return "\n\n".join(lines)
