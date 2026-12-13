"""Lightweight Needle 3 offline device-action router & HTTP microservice for KYROS."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import sys
import threading
from typing import Any, Dict, List, Optional
import urllib.error
import urllib.request

# Must sanitize Android env and disable telemetry BEFORE importing needle
os.environ.pop("ANDROID_ROOT", None)
os.environ.pop("ANDROID_DATA", None)
os.environ["NEEDLE_TELEMETRY"] = "0"
os.environ["DO_NOT_TRACK"] = "1"

# Ensure backend package is importable if run directly as a script
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.dirname(_THIS_DIR)
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

from backend.automation import plan_ui_steps  # noqa: E402
from backend.device_tools import ALL_DEVICE_TOOLS, TOOL_MAP, ensure_termux_path  # noqa: E402

ensure_termux_path()

import needle  # type: ignore  # noqa: E402

DEFAULT_HOST = os.environ.get("NEEDLE_ROUTER_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("NEEDLE_ROUTER_PORT", "8085"))
DEFAULT_CONFIDENCE_THRESHOLD = float(os.environ.get("NEEDLE_CONFIDENCE_THRESHOLD", "0.45"))
LFM_FALLBACK_URL = os.environ.get("KYROS_LFM_BASE_URL", "http://127.0.0.1:8080/v1")

_ENGINE_LOCK = threading.Lock()
_ENGINE_INSTANCE: Optional[needle.Needle] = None
_ENGINE_GEN: Optional[int] = None
_ENGINE_ERROR: Optional[str] = None


def get_needle_engine() -> needle.Needle:
    global _ENGINE_INSTANCE, _ENGINE_GEN, _ENGINE_ERROR
    with _ENGINE_LOCK:
        if _ENGINE_INSTANCE is not None:
            return _ENGINE_INSTANCE
        preferred = int(os.environ.get("NEEDLE_GENERATION", "3"))
        gens = [preferred] + ([2] if preferred != 2 else [])
        last_exc: Optional[Exception] = None
        for gen in gens:
            try:
                _ENGINE_INSTANCE = needle.Needle(
                    tools=ALL_DEVICE_TOOLS,
                    generation=gen,
                    stateless=True,
                )
                _ENGINE_GEN = gen
                _ENGINE_ERROR = None
                return _ENGINE_INSTANCE
            except Exception as exc:
                last_exc = exc
                _ENGINE_ERROR = f"gen={gen}: {exc}"
        raise RuntimeError(f"Failed to initialize Needle engine: {last_exc}")


def _query_lfm_fallback(prompt: str, timeout: float = 20.0) -> Dict[str, Any]:
    url = f"{LFM_FALLBACK_URL.rstrip('/')}/chat/completions"
    payload = {
        "model": "LFM2.5-230M-Q4_K_M.gguf",
        "messages": [
            {"role": "system", "content": "You are KYROS (Kairos), an offline-capable J.A.R.V.I.S.-style personal AI assistant created by Mr. Sandeep Kumar. Be calm, concise, loyal, and context-aware."},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": 256,
        "temperature": 0.4,
        "stream": False,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
            choices = body.get("choices") or []
            text = ""
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                text = str(msg.get("content") or "").strip()
            return {"ok": True, "endpoint": url, "text": text, "raw": body}
    except Exception as exc:
        return {"ok": False, "endpoint": url, "error": str(exc)}


def route_and_execute(
    prompt: str,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    execute: bool = True,
    auto_fallback: bool = False,
    protected_tools: Optional[List[str]] = None,
) -> Dict[str, Any]:
    clean = str(prompt or "").strip()
    if not clean:
        return {"ok": False, "error": "prompt is required"}

    engine = get_needle_engine()
    with _ENGINE_LOCK:
        raw = engine.complete(clean)

    calls: List[Dict[str, Any]] = list(raw.get("function_calls") or [])
    conf = raw.get("confidence")
    conf_ok = True if conf is None else float(conf) >= float(confidence_threshold)

    if calls and conf_ok:
        protected = set(protected_tools or [])
        blocked_calls = [c for c in calls if str(c.get("name") or "") in protected]
        if execute and blocked_calls:
            return {
                "ok": True,
                "routed": "needle",
                "requires_approval": True,
                "generation": _ENGINE_GEN,
                "confidence": conf,
                "threshold": confidence_threshold,
                "function_calls": calls,
                "blocked_tools": [str(c.get("name") or "") for c in blocked_calls],
                "results": [],
            }
        results: List[Dict[str, Any]] = []
        if execute:
            for call in calls:
                name = str(call.get("name") or "")
                args = call.get("arguments") or {}
                fn = TOOL_MAP.get(name)
                if fn is None:
                    results.append({"tool": name, "ok": False, "error": f"Unknown tool: {name}"})
                    continue
                try:
                    out = fn(**args) if isinstance(args, dict) else fn()
                    results.append({"tool": name, "arguments": args, "output": out})
                except Exception as exc:
                    results.append({"tool": name, "arguments": args, "ok": False, "error": str(exc)})
        return {
            "ok": True,
            "routed": "needle",
            "dry_run": not execute,
            "generation": _ENGINE_GEN,
            "confidence": conf,
            "threshold": confidence_threshold,
            "function_calls": calls,
            "results": results,
            "metrics": {
                "prefill_tps": raw.get("prefill_tps"),
                "decode_tps": raw.get("decode_tps"),
                "peak_ram_mb": raw.get("peak_ram_mb"),
            },
        }

    out: Dict[str, Any] = {
        "ok": True,
        "routed": "fallback",
        "generation": _ENGINE_GEN,
        "confidence": conf,
        "threshold": confidence_threshold,
        "function_calls": calls,
        "fallback_endpoint": LFM_FALLBACK_URL,
    }
    if auto_fallback:
        out["fallback_response"] = _query_lfm_fallback(clean)
    return out


class NeedleRouterHandler(BaseHTTPRequestHandler):
    server_version = "KyrosNeedleRouter/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            try:
                get_needle_engine()
                self._send_json({
                    "ok": True,
                    "service": "needle-router",
                    "generation": _ENGINE_GEN,
                    "tool_count": len(ALL_DEVICE_TOOLS),
                    "fallback_endpoint": LFM_FALLBACK_URL,
                })
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=500)
            return

        if self.path == "/tools":
            tools = [getattr(fn, "_needle_tool", {"name": fn.__name__}) for fn in ALL_DEVICE_TOOLS]
            self._send_json({"ok": True, "tools": tools})
            return

        self._send_json({"ok": False, "error": "Not found"}, status=404)

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/device-action":
            self._send_json({"ok": False, "error": "Not found"}, status=404)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
        except Exception as exc:
            self._send_json({"ok": False, "error": f"Invalid JSON: {exc}"}, status=400)
            return

        prompt = str(body.get("prompt") or "").strip()
        execute = bool(body.get("execute", True))
        auto_fallback = bool(body.get("auto_fallback", False))
        threshold = float(body.get("confidence_threshold", DEFAULT_CONFIDENCE_THRESHOLD))
        protected_tools = body.get("protected_tools")
        if not isinstance(protected_tools, list):
            protected_tools = None
        try:
            res = route_and_execute(
                prompt=prompt,
                confidence_threshold=threshold,
                execute=execute,
                auto_fallback=auto_fallback,
                protected_tools=[str(x) for x in protected_tools] if protected_tools else None,
            )
            self._send_json(res, status=200 if res.get("ok") else 400)
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=500)


def main() -> None:
    parser = argparse.ArgumentParser(description="KYROS Needle 3 offline device-action router")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--self-test", action="store_true", help="Run offline self-test and exit")
    args = parser.parse_args()

    if args.self_test:
        from backend.device_tools import get_battery_status

        battery = get_battery_status()
        dry = route_and_execute("check battery and turn on flashlight", execute=False)
        print(json.dumps({"battery_direct": battery, "dry_run_route": dry}, indent=2, default=str))
        return

    # Warm up engine on startup so first request is instant
    get_needle_engine()
    srv = ThreadingHTTPServer((args.host, args.port), NeedleRouterHandler)
    print(f"Needle router listening on http://{args.host}:{args.port} (gen={_ENGINE_GEN}, tools={len(ALL_DEVICE_TOOLS)})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
