"""Pure-stdlib Model Context Protocol (MCP) Client for KYROS V1.

Supports all requested JSON-RPC transports:
- `http`: MCP Streamable HTTP (JSON or SSE HTTP responses + Mcp-Session-Id)
- `sse`: Legacy MCP HTTP+SSE (GET event stream -> endpoint URL -> POST RPC)
- `raw_http`: Raw JSON-RPC 2.0 via direct HTTP POST or loopback TCP socket (`tcp://127.0.0.1:port`)
- `raw_stdio`: Raw JSON-RPC 2.0 over newline-delimited stdin/stdout subprocess (shell=False, approval-gated)
"""

from __future__ import annotations

import json
import queue
import re
import shlex
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from .config import SENSITIVE_NAME_RE, redact_secrets, validate_endpoint_url

BLOCKED_STDIO_RE = re.compile(
    r"(\brm\s+-rf\b|\bsudo\b|\bsu\b|\bmkfs\b|\bdd\s+if=|\bsh\s+-c\b|\bbash\s+-c\b|"
    r"\.(?:env|ssh)|secrets\.json|\.bridge_token)",
    re.IGNORECASE,
)

CLIENT_INFO = {"name": "kyros-v1-termux", "version": "1.0.0"}
MCP_PROTO_VERSION = "2024-11-05"


def validate_stdio_command(raw_cmd: str) -> List[str]:
    """Parse and validate a local MCP stdio command safely (shell=False)."""
    cmd = (raw_cmd or "").strip()
    if not cmd:
        raise ValueError("Stdio command cannot be empty.")
    if BLOCKED_STDIO_RE.search(cmd) or SENSITIVE_NAME_RE.search(cmd):
        raise PermissionError("Stdio command blocked by KYROS safety policy.")
    if any(tok in cmd for tok in (";", "&&", "||", "|", "`", "$(")):
        raise PermissionError("Shell chaining operators are blocked in MCP stdio commands.")
    argv = shlex.split(cmd)
    if not argv:
        raise ValueError("Invalid stdio command.")
    return argv


def _build_rpc_headers(server: Dict[str, Any], token: str = "", accept: str = "application/json, text/event-stream") -> Dict[str, str]:
    hdrs: Dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": accept,
    }
    for k, v in (server.get("headers") or {}).items():
        if k and v and str(k).lower() != "authorization":
            hdrs[str(k)] = str(v)
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    return hdrs


def _parse_http_or_sse_jsonrpc(raw_bytes: bytes, content_type: str, target_id: Optional[int] = None) -> Dict[str, Any]:
    text = raw_bytes.decode("utf-8", "replace").strip()
    if not text:
        return {}
    if "text/event-stream" in content_type.lower() or text.startswith(("event:", "data:")):
        last_obj: Dict[str, Any] = {}
        for line in text.splitlines():
            s = line.strip()
            if not s.startswith("data:"):
                continue
            payload_str = s[5:].strip()
            if not payload_str or payload_str == "[DONE]":
                continue
            try:
                obj = json.loads(payload_str)
            except ValueError:
                continue
            if isinstance(obj, dict):
                last_obj = obj
                if target_id is not None and obj.get("id") == target_id:
                    return obj
        return last_obj
    parsed = json.loads(text)
    if isinstance(parsed, list):
        for item in parsed:
            if isinstance(item, dict) and (target_id is None or item.get("id") == target_id):
                return item
    return parsed if isinstance(parsed, dict) else {}


def _http_post_rpc(
    url: str,
    headers: Dict[str, str],
    rpc_obj: Dict[str, Any],
    timeout: float = 12.0,
) -> tuple[Dict[str, Any], Dict[str, str]]:
    req = urllib.request.Request(
        url,
        data=json.dumps(rpc_obj).encode("utf-8"),
        method="POST",
        headers=headers,
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        body = resp.read(2_500_000)
        ctype = resp_headers.get("content-type", "application/json")
        if resp.status == 202 and not body.strip():
            return {}, resp_headers
        return _parse_http_or_sse_jsonrpc(body, ctype, target_id=rpc_obj.get("id")), resp_headers


def _run_streamable_http(server: Dict[str, Any], token: str, tool_name: Optional[str] = None, args: Optional[Dict[str, Any]] = None, timeout: float = 14.0) -> Dict[str, Any]:
    url = validate_endpoint_url(server["endpoint"])
    hdrs = _build_rpc_headers(server, token)

    init_req = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": MCP_PROTO_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO},
    }
    init_res, resp_hdrs = _http_post_rpc(url, hdrs, init_req, timeout=timeout)
    if init_res.get("error"):
        raise RuntimeError(init_res["error"].get("message") or str(init_res["error"]))
    session_id = resp_hdrs.get("mcp-session-id")
    if session_id:
        hdrs["Mcp-Session-Id"] = session_id

    # Best-effort initialized notification
    try:
        _http_post_rpc(url, hdrs, {"jsonrpc": "2.0", "method": "notifications/initialized"}, timeout=4.0)
    except urllib.error.HTTPError as exc:
        if exc.code not in (200, 202, 204):
            raise

    if tool_name is None:
        list_res, _ = _http_post_rpc(url, hdrs, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, timeout=timeout)
        if list_res.get("error"):
            raise RuntimeError(list_res["error"].get("message") or str(list_res["error"]))
        tools = (list_res.get("result") or {}).get("tools") or []
        return {"ok": True, "server_info": (init_res.get("result") or {}).get("serverInfo"), "tools": tools}

    call_res, _ = _http_post_rpc(
        url,
        hdrs,
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": tool_name, "arguments": args or {}}},
        timeout=timeout,
    )
    if call_res.get("error"):
        raise RuntimeError(call_res["error"].get("message") or str(call_res["error"]))
    return {"ok": True, "result": call_res.get("result")}


def _run_legacy_sse(server: Dict[str, Any], token: str, tool_name: Optional[str] = None, args: Optional[Dict[str, Any]] = None, timeout: float = 16.0) -> Dict[str, Any]:
    sse_url = validate_endpoint_url(server["endpoint"])
    base_hdrs = _build_rpc_headers(server, token, accept="text/event-stream")
    get_req = urllib.request.Request(sse_url, method="GET", headers={k: v for k, v in base_hdrs.items() if k != "Content-Type"})

    ev_q: queue.Queue[tuple[str, Any]] = queue.Queue()
    stop_ev = threading.Event()
    resp_holder: Dict[str, Any] = {}

    def reader() -> None:
        try:
            with urllib.request.urlopen(get_req, timeout=timeout) as resp:
                resp_holder["resp"] = resp
                cur_event = "message"
                data_lines: List[str] = []
                while not stop_ev.is_set():
                    raw = resp.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if line == "":
                        if data_lines:
                            ev_q.put((cur_event, "\n".join(data_lines)))
                            cur_event = "message"
                            data_lines = []
                    elif line.startswith("event:"):
                        cur_event = line[6:].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].strip())
        except Exception as exc:  # noqa: BLE001
            if not stop_ev.is_set():
                ev_q.put(("__err__", str(exc)))

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    try:
        deadline = time.monotonic() + min(timeout, 8.0)
        post_url = ""
        while time.monotonic() < deadline:
            try:
                ev, payload = ev_q.get(timeout=0.25)
            except queue.Empty:
                continue
            if ev == "__err__":
                raise RuntimeError(payload)
            if ev == "endpoint":
                post_url = urllib.parse.urljoin(sse_url, payload.strip())
                validate_endpoint_url(post_url)
                break
        if not post_url:
            raise TimeoutError("SSE server did not emit an 'endpoint' event.")

        post_hdrs = _build_rpc_headers(server, token, accept="application/json")

        def rpc(rpc_id: int, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
            immediate, _ = _http_post_rpc(post_url, post_hdrs, {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params}, timeout=timeout)
            if isinstance(immediate, dict) and immediate.get("id") == rpc_id:
                return immediate
            wait_until = time.monotonic() + timeout
            while time.monotonic() < wait_until:
                try:
                    ev, payload = ev_q.get(timeout=0.25)
                except queue.Empty:
                    continue
                if ev == "__err__":
                    raise RuntimeError(payload)
                if ev == "message":
                    try:
                        obj = json.loads(payload)
                    except ValueError:
                        continue
                    if isinstance(obj, dict) and obj.get("id") == rpc_id:
                        return obj
            raise TimeoutError(f"Timed out waiting for SSE response to {method}")

        init_res = rpc(1, "initialize", {"protocolVersion": MCP_PROTO_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO})
        if init_res.get("error"):
            raise RuntimeError(init_res["error"].get("message") or str(init_res["error"]))
        try:
            _http_post_rpc(post_url, post_hdrs, {"jsonrpc": "2.0", "method": "notifications/initialized"}, timeout=3.0)
        except Exception:  # noqa: BLE001
            pass

        if tool_name is None:
            list_res = rpc(2, "tools/list", {})
            if list_res.get("error"):
                raise RuntimeError(list_res["error"].get("message") or str(list_res["error"]))
            return {"ok": True, "server_info": (init_res.get("result") or {}).get("serverInfo"), "tools": (list_res.get("result") or {}).get("tools") or []}

        call_res = rpc(3, "tools/call", {"name": tool_name, "arguments": args or {}})
        if call_res.get("error"):
            raise RuntimeError(call_res["error"].get("message") or str(call_res["error"]))
        return {"ok": True, "result": call_res.get("result")}
    finally:
        stop_ev.set()
        if "resp" in resp_holder:
            try:
                resp_holder["resp"].close()
            except Exception:  # noqa: BLE001
                pass
        t.join(timeout=1.0)


def _run_raw_http_or_tcp(server: Dict[str, Any], token: str, tool_name: Optional[str] = None, args: Optional[Dict[str, Any]] = None, timeout: float = 12.0) -> Dict[str, Any]:
    """Raw JSON-RPC 2.0 over direct HTTP POST or loopback TCP newline socket (`tcp://127.0.0.1:port`)."""
    ep = validate_endpoint_url(server["endpoint"], allow_tcp_loopback=True)
    if ep.startswith("tcp://"):
        parsed = urllib.parse.urlparse(ep)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 9000
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            f = sock.makefile("rw", encoding="utf-8", newline="\n")

            def rpc(rpc_obj: Dict[str, Any]) -> Dict[str, Any]:
                f.write(json.dumps(rpc_obj) + "\n")
                f.flush()
                if "id" not in rpc_obj:
                    return {}
                while True:
                    line = f.readline()
                    if not line:
                        raise EOFError("Raw TCP MCP socket closed cleanly without reply.")
                    obj = json.loads(line)
                    if isinstance(obj, dict) and obj.get("id") == rpc_obj["id"]:
                        return obj

            init_res = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": MCP_PROTO_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO}})
            if init_res.get("error"):
                raise RuntimeError(str(init_res["error"]))
            rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
            if tool_name is None:
                list_res = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
                if list_res.get("error"):
                    raise RuntimeError(str(list_res["error"]))
                return {"ok": True, "tools": (list_res.get("result") or {}).get("tools") or []}
            call_res = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": tool_name, "arguments": args or {}}})
            if call_res.get("error"):
                raise RuntimeError(str(call_res["error"]))
            return {"ok": True, "result": call_res.get("result")}

    # Direct raw HTTP JSON-RPC 2.0
    hdrs = _build_rpc_headers(server, token, accept="application/json")
    init_res, _ = _http_post_rpc(
        ep,
        hdrs,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": MCP_PROTO_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO}},
        timeout=timeout,
    )
    if tool_name is None:
        list_res, _ = _http_post_rpc(ep, hdrs, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, timeout=timeout)
        if list_res.get("error"):
            raise RuntimeError(list_res["error"].get("message") or str(list_res["error"]))
        return {"ok": True, "server_info": (init_res.get("result") or {}).get("serverInfo"), "tools": (list_res.get("result") or {}).get("tools") or []}
    call_res, _ = _http_post_rpc(
        ep,
        hdrs,
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": tool_name, "arguments": args or {}}},
        timeout=timeout,
    )
    if call_res.get("error"):
        raise RuntimeError(call_res["error"].get("message") or str(call_res["error"]))
    return {"ok": True, "result": call_res.get("result")}


def _run_raw_stdio(server: Dict[str, Any], tool_name: Optional[str] = None, args: Optional[Dict[str, Any]] = None, timeout: float = 12.0) -> Dict[str, Any]:
    if not server.get("approved"):
        raise PermissionError("Local Stdio MCP server requires explicit approval before execution.")
    argv = validate_stdio_command(server["endpoint"])
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": MCP_PROTO_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ]
    target_id = 2
    if tool_name is None:
        reqs.append({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    else:
        target_id = 3
        reqs.append({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": tool_name, "arguments": args or {}}})

    stdin_blob = "\n".join(json.dumps(r) for r in reqs) + "\n"
    proc = subprocess.run(argv, input=stdin_blob, capture_output=True, text=True, timeout=timeout, shell=False)
    reply: Optional[Dict[str, Any]] = None
    init_info = None
    for line in proc.stdout.splitlines():
        clean = line.strip()
        if not clean:
            continue
        try:
            obj = json.loads(clean)
        except ValueError:
            continue
        if isinstance(obj, dict):
            if obj.get("id") == 1:
                init_info = (obj.get("result") or {}).get("serverInfo")
            if obj.get("id") == target_id:
                reply = obj

    if reply is None:
        err_hint = redact_secrets(proc.stderr or proc.stdout or f"exit {proc.returncode}")[:300]
        raise RuntimeError(f"Stdio MCP server did not return JSON-RPC response ({err_hint}).")
    if reply.get("error"):
        raise RuntimeError(reply["error"].get("message") or str(reply["error"]))
    if tool_name is None:
        return {"ok": True, "server_info": init_info, "tools": (reply.get("result") or {}).get("tools") or []}
    return {"ok": True, "result": reply.get("result")}


def mcp_sync_tools(server: Dict[str, Any], token: str = "") -> Dict[str, Any]:
    """Connect to configured MCP server (HTTP, SSE, Raw HTTP/TCP, or Raw Stdio) and list tools."""
    tr = str(server.get("transport") or "http")
    try:
        if tr == "http":
            res = _run_streamable_http(server, token)
        elif tr == "sse":
            res = _run_legacy_sse(server, token)
        elif tr == "raw_http":
            res = _run_raw_http_or_tcp(server, token)
        elif tr == "raw_stdio":
            res = _run_raw_stdio(server)
        else:
            return {"ok": False, "tools": [], "error": f"Unsupported MCP transport: {tr}"}

        cleaned_tools = []
        for t in res.get("tools") or []:
            if isinstance(t, dict) and t.get("name"):
                cleaned_tools.append({
                    "name": str(t["name"]),
                    "description": str(t.get("description") or "")[:240],
                    "inputSchema": t.get("inputSchema") or {},
                })
        return {"ok": True, "tools": cleaned_tools, "server_info": res.get("server_info")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "tools": [], "error": redact_secrets(str(exc))}


def mcp_call_tool(server: Dict[str, Any], tool_name: str, args: Dict[str, Any], token: str = "") -> Dict[str, Any]:
    """Execute a tool exposed by a connected custom MCP server."""
    if not server.get("enabled", True):
        return {"ok": False, "error": f"MCP server '{server.get('name')}' is disabled."}
    tr = str(server.get("transport") or "http")
    try:
        if tr == "http":
            return _run_streamable_http(server, token, tool_name=tool_name, args=args)
        if tr == "sse":
            return _run_legacy_sse(server, token, tool_name=tool_name, args=args)
        if tr == "raw_http":
            return _run_raw_http_or_tcp(server, token, tool_name=tool_name, args=args)
        if tr == "raw_stdio":
            return _run_raw_stdio(server, tool_name=tool_name, args=args)
        return {"ok": False, "error": f"Unsupported MCP transport: {tr}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": redact_secrets(str(exc))}
