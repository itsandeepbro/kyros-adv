"""Fresh Gemini & OpenAI-compatible streaming client + Gemini Research grounding."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .config import SecretStore, redact_secrets

GEMINI_MODELS = [
    {"id": "gemini-2.5-flash", "provider": "gemini", "label": "Gemini 2.5 Flash", "note": "Balanced · Google Search grounding"},
    {"id": "gemini-2.5-pro", "provider": "gemini", "label": "Gemini 2.5 Pro", "note": "Deep reasoning · Google Search grounding"},
    {"id": "gemini-2.0-flash", "provider": "gemini", "label": "Gemini 2.0 Flash", "note": "Fast fallback · Google Search grounding"},
]

OPENAI_MODELS = [
    {"id": "llama3.2", "provider": "openai", "label": "Local / OpenAI-Compatible", "note": "Custom or loopback Ollama endpoint"},
]


def list_available_models(secrets: SecretStore, openai_base_url: str) -> List[Dict[str, Any]]:
    """Return deduplicated models with honest configuration availability."""
    has_gemini = bool(secrets.get_key("gemini_api_key"))
    has_openai = bool(secrets.get_key("openai_api_key")) or "127.0.0.1" in openai_base_url or "localhost" in openai_base_url
    models: List[Dict[str, Any]] = []
    for m in GEMINI_MODELS:
        models.append({
            **m,
            "available": has_gemini,
            "supports_research": True,
            "status_text": "Ready" if has_gemini else "Gemini API key missing",
        })
    for m in OPENAI_MODELS:
        models.append({
            **m,
            "available": has_openai,
            "supports_research": False,
            "status_text": f"Endpoint: {openai_base_url}" if has_openai else "Configure endpoint/key",
        })
    return models


def validate_custom_endpoint(raw_url: str) -> str:
    """Allow HTTPS remote endpoints or HTTP strictly on loopback."""
    parsed = urllib.parse.urlparse((raw_url or "").strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Endpoint URL must start with http:// or https://")
    host = (parsed.hostname or "").lower()
    is_loopback = host in ("127.0.0.1", "localhost", "::1")
    if parsed.scheme == "http" and not is_loopback:
        raise ValueError("Remote endpoints must use HTTPS; plain HTTP is restricted to 127.0.0.1/localhost.")
    return raw_url.strip().rstrip("/")


def _extract_grounding(candidate: Dict[str, Any]) -> Tuple[List[Dict[str, str]], List[str]]:
    meta = candidate.get("groundingMetadata") or {}
    sources: List[Dict[str, str]] = []
    seen_urls = set()
    for chunk in meta.get("groundingChunks") or []:
        web = (chunk or {}).get("web") or {}
        uri = str(web.get("uri") or "").strip()
        title = str(web.get("title") or uri).strip()
        if uri and uri not in seen_urls and uri.startswith(("http://", "https://")):
            seen_urls.add(uri)
            sources.append({"title": title[:160], "url": uri})
    queries = [str(q) for q in (meta.get("webSearchQueries") or []) if q]
    return sources, queries


def _friendly_http_error(status: int, detail: str, provider_name: str) -> str:
    clean = redact_secrets(detail)[:220]
    if status in (401, 403):
        return f"{provider_name} authentication failed (HTTP {status}). Check your API key in Settings."
    if status == 429:
        return f"{provider_name} rate limit reached (HTTP 429). Wait briefly and try again."
    if status in (500, 502, 503, 504):
        return f"{provider_name} service temporarily unavailable (HTTP {status})."
    return f"{provider_name} error (HTTP {status}): {clean}"


def stream_gemini_chat(
    api_key: str,
    model: str,
    messages: List[Dict[str, str]],
    system_instruction: str = "",
    research: bool = False,
    timeout: float = 45.0,
) -> Iterator[Dict[str, Any]]:
    """Yield SSE events: {type:'delta', text}, {type:'sources', sources, queries}, {type:'done', ...}, or {type:'error', error}."""
    if not api_key:
        yield {"type": "error", "error": "Gemini API key is not configured. Add it in More -> Settings -> AI & API Keys."}
        return

    clean_model = urllib.parse.quote((model or "gemini-2.5-flash").strip(), safe=".-_")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:streamGenerateContent?alt=sse"

    contents = [
        {
            "role": "model" if m.get("role") == "assistant" else "user",
            "parts": [{"text": str(m.get("content") or "")}],
        }
        for m in messages
        if m.get("role") in ("user", "assistant") and str(m.get("content") or "").strip()
    ]
    payload: Dict[str, Any] = {
        "contents": contents,
        "generationConfig": {"temperature": 0.25 if research else 0.45},
    }
    if system_instruction.strip():
        payload["systemInstruction"] = {"parts": [{"text": system_instruction.strip()}]}
    if research:
        payload["tools"] = [{"google_search": {}}]

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
            "Accept": "text/event-stream",
        },
    )

    full_text: List[str] = []
    sources: List[Dict[str, str]] = []
    queries: List[str] = []

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data_str)
                except ValueError:
                    continue
                candidates = chunk.get("candidates") or []
                if not candidates:
                    continue
                cand = candidates[0]
                parts = (cand.get("content") or {}).get("parts") or []
                delta = "".join(str(p.get("text") or "") for p in parts if p.get("text"))
                if delta:
                    full_text.append(delta)
                    yield {"type": "delta", "text": delta}
                new_sources, new_queries = _extract_grounding(cand)
                for s in new_sources:
                    if not any(existing["url"] == s["url"] for existing in sources):
                        sources.append(s)
                for q in new_queries:
                    if q not in queries:
                        queries.append(q)
    except urllib.error.HTTPError as exc:
        body = exc.read(4096).decode("utf-8", "replace") if exc.fp else ""
        yield {"type": "error", "error": _friendly_http_error(exc.code, body, "Gemini")}
        return
    except Exception as exc:  # noqa: BLE001
        yield {"type": "error", "error": f"Network failure reaching Gemini: {redact_secrets(str(exc))}"}
        return

    text_out = "".join(full_text).strip()
    if not text_out:
        yield {"type": "error", "error": "Gemini returned an empty response."}
        return

    research_status = "none"
    if research:
        research_status = "verified_grounding" if sources else "no_grounding_sources"
        yield {"type": "sources", "sources": sources, "queries": queries, "research_status": research_status}

    yield {
        "type": "done",
        "text": text_out,
        "model": model,
        "sources": sources,
        "queries": queries,
        "research_status": research_status,
    }


def stream_openai_compat_chat(
    base_url: str,
    api_key: str,
    model: str,
    messages: List[Dict[str, str]],
    system_instruction: str = "",
    timeout: float = 45.0,
) -> Iterator[Dict[str, Any]]:
    """Stream from an OpenAI-compatible or local Ollama /v1/chat/completions endpoint."""
    try:
        clean_base = validate_custom_endpoint(base_url)
    except ValueError as exc:
        yield {"type": "error", "error": str(exc)}
        return

    endpoint = clean_base if clean_base.endswith("/chat/completions") else f"{clean_base}/chat/completions"
    formatted: List[Dict[str, str]] = []
    if system_instruction.strip():
        formatted.append({"role": "system", "content": system_instruction.strip()})
    for m in messages:
        if m.get("role") in ("user", "assistant") and str(m.get("content") or "").strip():
            formatted.append({"role": m["role"], "content": str(m["content"])})

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": model or "llama3.2",
        "messages": formatted,
        "stream": True,
        "temperature": 0.45,
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers=headers,
    )
    full_text: List[str] = []
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data_str)
                except ValueError:
                    continue
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = str((choices[0].get("delta") or {}).get("content") or "")
                if delta:
                    full_text.append(delta)
                    yield {"type": "delta", "text": delta}
    except urllib.error.HTTPError as exc:
        body = exc.read(4096).decode("utf-8", "replace") if exc.fp else ""
        yield {"type": "error", "error": _friendly_http_error(exc.code, body, "OpenAI-compatible")}
        return
    except Exception as exc:  # noqa: BLE001
        yield {"type": "error", "error": f"Endpoint unreachable ({endpoint}): {redact_secrets(str(exc))}"}
        return

    out = "".join(full_text).strip()
    if not out:
        yield {"type": "error", "error": "Provider returned an empty response."}
        return
    yield {"type": "done", "text": out, "model": model, "sources": [], "queries": [], "research_status": "none"}
