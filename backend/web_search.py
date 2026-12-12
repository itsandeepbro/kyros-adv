"""Zero-key and configurable Web Search backends for KYROS V1 (pure stdlib)."""

from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Dict, List

from .config import redact_secrets, validate_endpoint_url

USER_AGENT = "KYROS-Termux-Assistant/1.0 (+https://127.0.0.1)"


class _DDGParser(HTMLParser):
    """Extract organic result anchors and snippets from DuckDuckGo HTML search."""

    def __init__(self) -> None:
        super().__init__()
        self.results: List[Dict[str, str]] = []
        self._in_title = False
        self._in_snippet = False
        self._cur_url = ""
        self._cur_title: List[str] = []
        self._cur_snippet: List[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        cls = attr_map.get("class") or ""
        if tag == "a" and "result__a" in cls:
            self._in_title = True
            self._cur_url = _unwrap_ddg_url(attr_map.get("href") or "")
            self._cur_title = []
        elif tag in ("a", "div", "span") and "result__snippet" in cls:
            self._in_snippet = True
            self._cur_snippet = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_title:
            self._in_title = False
            title = html.unescape("".join(self._cur_title)).strip()
            if self._cur_url and title:
                self.results.append({"title": title[:180], "url": self._cur_url, "snippet": ""})
        elif self._in_snippet and tag in ("a", "div", "span"):
            self._in_snippet = False
            snippet = re.sub(r"\s+", " ", html.unescape("".join(self._cur_snippet))).strip()
            if self.results and snippet and not self.results[-1]["snippet"]:
                self.results[-1]["snippet"] = snippet[:280]

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._cur_title.append(data)
        elif self._in_snippet:
            self._cur_snippet.append(data)


def _unwrap_ddg_url(raw_href: str) -> str:
    if not raw_href:
        return ""
    if raw_href.startswith("//"):
        raw_href = "https:" + raw_href
    parsed = urllib.parse.urlparse(raw_href)
    if "duckduckgo.com" in (parsed.hostname or "") and parsed.path.startswith("/l/"):
        qs = urllib.parse.parse_qs(parsed.query)
        target = (qs.get("uddg") or [""])[0]
        if target.startswith(("http://", "https://")):
            return target
    return raw_href if raw_href.startswith(("http://", "https://")) else ""


def _http_json(
    url: str,
    method: str = "GET",
    headers: OptionalDict = None,
    payload: Any = None,
    timeout: float = 12.0,
) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    if payload is not None and "Content-Type" not in req_hdrs:
        req_hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=req_hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(2_000_000).decode("utf-8", "replace"))


OptionalDict = Dict[str, str] | None


def search_duckduckgo(query: str, max_results: int = 5, timeout: float = 5.0) -> Dict[str, Any]:
    encoded = urllib.parse.urlencode({"q": query})
    req = urllib.request.Request(
        f"https://html.duckduckgo.com/html/?{encoded}",
        method="GET",
        headers={"User-Agent": USER_AGENT, "Accept": "text/html"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read(1_000_000).decode("utf-8", "replace")
    parser = _DDGParser()
    parser.feed(body)
    results = [r for r in parser.results if r.get("url")][:max_results]
    return {"ok": bool(results), "engine": "duckduckgo", "results": results}


def search_wikipedia(query: str, max_results: int = 4, timeout: float = 5.0) -> Dict[str, Any]:
    qs = urllib.parse.urlencode({
        "action": "query",
        "list": "search",
        "srsearch": query,
        "srlimit": str(max_results),
        "format": "json",
        "utf8": "1",
    })
    data = _http_json(f"https://en.wikipedia.org/w/api.php?{qs}", timeout=timeout)
    items = (data.get("query") or {}).get("search") or []
    results: List[Dict[str, str]] = []
    for item in items[:max_results]:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        slug = urllib.parse.quote(title.replace(" ", "_"))
        snippet = re.sub(r"<[^>]+>", "", html.unescape(str(item.get("snippet") or ""))).strip()
        results.append({
            "title": f"{title} — Wikipedia",
            "url": f"https://en.wikipedia.org/wiki/{slug}",
            "snippet": snippet[:280],
        })
    return {"ok": bool(results), "engine": "wikipedia", "results": results}


def search_searxng(query: str, base_url: str, max_results: int = 6, timeout: float = 10.0) -> Dict[str, Any]:
    clean = validate_endpoint_url(base_url)
    qs = urllib.parse.urlencode({"q": query, "format": "json"})
    url = f"{clean}/search?{qs}" if not clean.endswith("/search") else f"{clean}?{qs}"
    data = _http_json(url, timeout=timeout)
    results = []
    for item in (data.get("results") or [])[:max_results]:
        u = str(item.get("url") or "").strip()
        if u.startswith(("http://", "https://")):
            results.append({
                "title": str(item.get("title") or u)[:180],
                "url": u,
                "snippet": str(item.get("content") or item.get("snippet") or "")[:280],
            })
    return {"ok": bool(results), "engine": "searxng", "results": results}


def search_brave(query: str, api_key: str, max_results: int = 6, timeout: float = 10.0) -> Dict[str, Any]:
    qs = urllib.parse.urlencode({"q": query, "count": str(max_results)})
    data = _http_json(
        f"https://api.search.brave.com/res/v1/web/search?{qs}",
        headers={"X-Subscription-Token": api_key},
        timeout=timeout,
    )
    results = []
    for item in ((data.get("web") or {}).get("results") or [])[:max_results]:
        u = str(item.get("url") or "").strip()
        if u.startswith(("http://", "https://")):
            results.append({
                "title": str(item.get("title") or u)[:180],
                "url": u,
                "snippet": str(item.get("description") or "")[:280],
            })
    return {"ok": bool(results), "engine": "brave", "results": results}


def search_tavily(query: str, api_key: str, max_results: int = 6, timeout: float = 12.0) -> Dict[str, Any]:
    data = _http_json(
        "https://api.tavily.com/search",
        method="POST",
        payload={"api_key": api_key, "query": query, "max_results": max_results},
        timeout=timeout,
    )
    results = []
    for item in (data.get("results") or [])[:max_results]:
        u = str(item.get("url") or "").strip()
        if u.startswith(("http://", "https://")):
            results.append({
                "title": str(item.get("title") or u)[:180],
                "url": u,
                "snippet": str(item.get("content") or "")[:280],
            })
    return {"ok": bool(results), "engine": "tavily", "results": results}


def search_serper(query: str, api_key: str, max_results: int = 6, timeout: float = 10.0) -> Dict[str, Any]:
    data = _http_json(
        "https://google.serper.dev/search",
        method="POST",
        headers={"X-API-KEY": api_key},
        payload={"q": query, "num": max_results},
        timeout=timeout,
    )
    results = []
    for item in (data.get("organic") or [])[:max_results]:
        u = str(item.get("link") or "").strip()
        if u.startswith(("http://", "https://")):
            results.append({
                "title": str(item.get("title") or u)[:180],
                "url": u,
                "snippet": str(item.get("snippet") or "")[:280],
            })
    return {"ok": bool(results), "engine": "serper", "results": results}


def run_web_search(
    query: str,
    search_provider: str = "auto",
    search_base_url: str = "",
    search_api_key: str = "",
    max_results: int = 5,
) -> Dict[str, Any]:
    """Run web search across configured provider or free DuckDuckGo+Wikipedia fallback."""
    clean_q = (query or "").strip()
    if not clean_q:
        return {"ok": False, "engine": search_provider, "results": [], "error": "Search query is empty."}

    mode = (search_provider or "auto").strip().lower()
    try:
        if mode == "searxng":
            if not search_base_url:
                return {"ok": False, "engine": "searxng", "results": [], "error": "SearXNG base URL is not configured."}
            return search_searxng(clean_q, search_base_url, max_results=max_results)
        if mode == "brave":
            if not search_api_key:
                return {"ok": False, "engine": "brave", "results": [], "error": "Brave Search API key is not configured."}
            return search_brave(clean_q, search_api_key, max_results=max_results)
        if mode == "tavily":
            if not search_api_key:
                return {"ok": False, "engine": "tavily", "results": [], "error": "Tavily API key is not configured."}
            return search_tavily(clean_q, search_api_key, max_results=max_results)
        if mode == "serper":
            if not search_api_key:
                return {"ok": False, "engine": "serper", "results": [], "error": "Serper API key is not configured."}
            return search_serper(clean_q, search_api_key, max_results=max_results)
        if mode == "wikipedia":
            return search_wikipedia(clean_q, max_results=max_results)
        if mode == "duckduckgo":
            return search_duckduckgo(clean_q, max_results=max_results)

        # auto: try custom SearXNG/API if explicitly set, then DuckDuckGo -> Wikipedia
        if search_base_url.strip():
            try:
                res = search_searxng(clean_q, search_base_url, max_results=max_results)
                if res["ok"]:
                    return res
            except Exception:  # noqa: BLE001
                pass
        try:
            ddg = search_duckduckgo(clean_q, max_results=max_results)
            if ddg["ok"]:
                return ddg
        except Exception as ddg_exc:  # noqa: BLE001
            ddg_err = redact_secrets(str(ddg_exc))
        else:
            ddg_err = "No results"

        try:
            wiki = search_wikipedia(clean_q, max_results=max_results)
            if wiki["ok"]:
                return wiki
            return {"ok": False, "engine": "auto", "results": [], "error": f"No results returned ({ddg_err})."}
        except Exception as wiki_exc:  # noqa: BLE001
            return {
                "ok": False,
                "engine": "auto",
                "results": [],
                "error": f"Web search unreachable (device may be offline): {redact_secrets(str(wiki_exc))}",
            }
    except urllib.error.HTTPError as exc:
        return {"ok": False, "engine": mode, "results": [], "error": f"Search API HTTP {exc.code}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "engine": mode, "results": [], "error": f"Web search error: {redact_secrets(str(exc))}"}
