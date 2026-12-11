"""KYROS V1 Termux-native HTTP + SSE backend server (127.0.0.1 only, stdlib only)."""

from __future__ import annotations

import argparse
import hmac
import json
import mimetypes
import re
import secrets
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .agents_tools import (
    classify_chat_command,
    get_agents_catalog,
    get_tools_catalog,
    invoke_tool,
)
from .config import (
    RuntimeConfig,
    SecretStore,
    generate_pairing_code,
    load_or_create_bridge_token,
    parse_workspace_roots,
    redact_secrets,
)
from .database import KyrosDatabase
from .gemini_client import (
    list_available_models,
    stream_gemini_chat,
    stream_openai_compat_chat,
)
from .study_importer import (
    ensure_default_study_seed,
    import_external_sqlite,
    inspect_external_sqlite,
)
from .termux_bridge import (
    execute_allowlisted_command,
    get_device_telemetry,
    inspect_command_plan,
    probe_termux_api,
    run_termux_api,
)

APP_VERSION = "1.0.0-termux"
SESSION_TTL_SECONDS = 12 * 3600


class SessionManager:
    """In-memory HttpOnly browser sessions + rate-limited pairing code verification."""

    def __init__(self, pairing_code: str, bridge_token: str):
        self.pairing_code = pairing_code.strip().upper()
        self.bridge_token = bridge_token
        self._lock = threading.Lock()
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._failed_attempts: List[float] = []

    def _prune(self) -> None:
        now = time.time()
        expired = [sid for sid, s in self._sessions.items() if s["expires_at"] <= now]
        for sid in expired:
            self._sessions.pop(sid, None)
        self._failed_attempts = [t for t in self._failed_attempts if now - t < 60.0]

    def pair_with_code(self, candidate: str) -> Optional[Dict[str, str]]:
        with self._lock:
            self._prune()
            if len(self._failed_attempts) >= 10:
                return None
            clean = (candidate or "").strip().upper().replace("-", "")
            expected = self.pairing_code.replace("-", "")
            if not clean or not hmac.compare_digest(clean, expected):
                self._failed_attempts.append(time.time())
                return None
            sid = secrets.token_urlsafe(32)
            csrf = secrets.token_urlsafe(24)
            self._sessions[sid] = {
                "csrf": csrf,
                "expires_at": time.time() + SESSION_TTL_SECONDS,
            }
            return {"sid": sid, "csrf": csrf}

    def check_request(self, headers: Any, require_csrf: bool) -> Tuple[bool, str]:
        """Authorize via Bearer bridge token OR HttpOnly session cookie + X-KYROS-CSRF."""
        auth = str(headers.get("Authorization") or "")
        if auth.lower().startswith("bearer "):
            tok = auth[7:].strip()
            if tok and hmac.compare_digest(tok, self.bridge_token):
                return True, ""

        raw_cookie = str(headers.get("Cookie") or "")
        if not raw_cookie:
            return False, ""
        cookie = SimpleCookie()
        try:
            cookie.load(raw_cookie)
        except Exception:  # noqa: BLE001
            return False, ""
        morsel = cookie.get("kyros_sid")
        if not morsel:
            return False, ""
        sid = morsel.value
        with self._lock:
            self._prune()
            sess = self._sessions.get(sid)
            if not sess:
                return False, ""
            expected_csrf = str(sess["csrf"])
        if require_csrf:
            sent_csrf = str(headers.get("X-KYROS-CSRF") or "")
            if not sent_csrf or not hmac.compare_digest(sent_csrf, expected_csrf):
                return False, ""
        return True, expected_csrf

    def revoke_cookie(self, headers: Any) -> None:
        raw_cookie = str(headers.get("Cookie") or "")
        if not raw_cookie:
            return
        cookie = SimpleCookie()
        try:
            cookie.load(raw_cookie)
        except Exception:  # noqa: BLE001
            return
        morsel = cookie.get("kyros_sid")
        if morsel:
            with self._lock:
                self._sessions.pop(morsel.value, None)


class ReminderWatcher:
    """Checks due study reminders and triggers Termux:API notifications when available."""

    def __init__(self, db: KyrosDatabase):
        self.db = db
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="kyros-reminders", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(15.0):
            try:
                now_local = datetime.now().strftime("%Y-%m-%dT%H:%M")
                due = self.db.pop_due_reminders(now_local)
                for rem in due:
                    res = run_termux_api(
                        "notify",
                        {
                            "id": f"kyros_rem_{rem['id']}",
                            "title": "KYROS Study Reminder",
                            "content": rem["title"],
                        },
                    )
                    if res.get("ok"):
                        self.db.mark_reminder_termux_notified(int(rem["id"]))
            except Exception as exc:  # noqa: BLE001
                print(f"[reminders] error: {redact_secrets(str(exc))}", file=sys.stderr)


class KyrosHandler(BaseHTTPRequestHandler):
    server_version = f"KyrosV1/{APP_VERSION}"
    protocol_version = "HTTP/1.1"

    cfg: RuntimeConfig
    db: KyrosDatabase
    secret_store: SecretStore
    sessions: SessionManager
    started_at: float
    roots: List[Path]

    def log_message(self, fmt: str, *args: Any) -> None:
        # Never log query params or tokens
        print(f"[kyros] {self.address_string()} {fmt % args}", flush=True)

    def _allowed_origin(self) -> Optional[str]:
        origin = str(self.headers.get("Origin") or "").strip()
        if not origin:
            return None
        parsed = urllib.parse.urlparse(origin)
        host = (parsed.hostname or "").lower()
        if parsed.scheme == "http" and host in ("127.0.0.1", "localhost") and (parsed.port in (self.cfg.port, None)):
            return origin
        return None

    def _origin_is_safe(self) -> bool:
        origin = str(self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        return self._allowed_origin() is not None

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        origin = self._allowed_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def _json(self, payload: Any, status: int = 200, extra_headers: Optional[Dict[str, str]] = None) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._send_security_headers()
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status: int, message: str, **extra: Any) -> None:
        self._json({"ok": False, "error": redact_secrets(message), **extra}, status=status)

    def _read_json(self, limit: int = 1_500_000) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > limit:
            raise ValueError("Request body too large.")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8", "replace"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        return data

    def _require_auth(self, require_csrf: bool = True) -> bool:
        if not self._origin_is_safe():
            self._error(403, "Cross-origin request blocked.")
            return False
        ok, _ = self.sessions.check_request(self.headers, require_csrf=require_csrf)
        if not ok:
            self._error(401, "Session locked. Pair with the Termux pairing code first.")
            return False
        return True

    def _serve_static(self, raw_path: str) -> None:
        rel = raw_path.lstrip("/") or "index.html"
        candidate = (self.cfg.web_dir / rel).resolve()
        try:
            candidate.relative_to(self.cfg.web_dir.resolve())
        except ValueError:
            self._error(403, "Forbidden")
            return
        if candidate.is_dir():
            candidate = candidate / "index.html"
        if not candidate.is_file():
            self._error(404, "Not found")
            return
        data = candidate.read_bytes()
        mime, _ = mimetypes.guess_type(str(candidate))
        ctype = mime or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "text/javascript"):
            if ctype == "application/javascript" or candidate.suffix == ".js":
                ctype = "application/javascript; charset=utf-8"
            else:
                ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self._send_security_headers()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    # ---- HTTP verbs ----
    def do_OPTIONS(self) -> None:  # noqa: N802
        if not self._origin_is_safe():
            self._error(403, "Forbidden origin")
            return
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self._send_security_headers()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-KYROS-CSRF")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = urllib.parse.parse_qs(parsed.query)

        if method == "GET" and not path.startswith("/api/"):
            self._serve_static(path)
            return

        if path == "/api/auth/status" and method == "GET":
            ok, csrf = self.sessions.check_request(self.headers, require_csrf=False)
            self._json({"ok": True, "authenticated": ok, "csrf_token": csrf if ok else ""})
            return

        if path == "/api/auth/pair" and method == "POST":
            if not self._origin_is_safe():
                self._error(403, "Cross-origin pairing blocked.")
                return
            try:
                body = self._read_json()
            except ValueError as exc:
                self._error(400, str(exc))
                return
            tokens = self.sessions.pair_with_code(str(body.get("pairing_code") or ""))
            if not tokens:
                self.db.log_audit("auth", "pair", "browser", "denied", "Invalid pairing code or rate-limited")
                self._error(401, "Invalid pairing code. Check the 8-character code printed in Termux.")
                return
            self.db.log_audit("auth", "pair", "browser", "ok", "Session unlocked")
            cookie_val = f"kyros_sid={tokens['sid']}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_TTL_SECONDS}"
            self._json(
                {"ok": True, "authenticated": True, "csrf_token": tokens["csrf"]},
                extra_headers={"Set-Cookie": cookie_val},
            )
            return

        if path == "/api/auth/logout" and method == "POST":
            self.sessions.revoke_cookie(self.headers)
            self._json(
                {"ok": True, "authenticated": False},
                extra_headers={"Set-Cookie": "kyros_sid=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"},
            )
            return

        require_csrf = method != "GET"
        if not self._require_auth(require_csrf=require_csrf):
            return

        try:
            body = self._read_json() if method in ("POST", "PATCH", "PUT", "DELETE") else {}
        except ValueError as exc:
            self._error(400, str(exc))
            return

        try:
            self._route_api(method, path, query, body)
        except Exception as exc:  # noqa: BLE001
            self._error(500, f"{type(exc).__name__}: {exc}")

    # ---- API router ----
    def _route_api(self, method: str, path: str, query: Dict[str, List[str]], body: Dict[str, Any]) -> None:
        db = self.db

        if path == "/api/health" and method == "GET":
            self._json({
                "ok": True,
                "version": APP_VERSION,
                "host": self.cfg.host,
                "port": self.cfg.port,
                "uptime_seconds": round(time.time() - self.started_at),
                "termux_api": probe_termux_api(),
                "secrets": self.secret_store.public_status(),
                "workspace_roots": [str(r) for r in self.roots],
            })
            return

        if path == "/api/device" and method == "GET":
            self._json(get_device_telemetry(self.roots[0] if self.roots else None))
            return

        if path == "/api/settings":
            if method == "GET":
                self._json({"ok": True, "settings": db.get_all_settings()})
                return
            if method in ("PUT", "PATCH"):
                updated = db.update_settings(body)
                self._json({"ok": True, "settings": updated})
                return

        if path == "/api/secrets/status" and method == "GET":
            self._json({"ok": True, "secrets": self.secret_store.public_status()})
            return

        if path == "/api/secrets" and method in ("PUT", "POST"):
            for key_name in ("gemini_api_key", "openai_api_key"):
                if key_name in body:
                    self.secret_store.set_key(key_name, str(body.get(key_name) or ""))
            db.log_audit("security", "update_secrets", "secrets.json", "ok", "API keys updated")
            self._json({"ok": True, "secrets": self.secret_store.public_status()})
            return

        if path == "/api/backup" and method == "GET":
            self._json({"ok": True, "backup": json.loads(db.export_backup_json())})
            return

        # ---- Projects ----
        if path == "/api/projects":
            if method == "GET":
                self._json({"ok": True, "projects": db.list_projects()})
                return
            if method == "POST":
                name = str(body.get("name") or "").strip()
                if not name:
                    self._error(400, "Project name is required.")
                    return
                proj = db.create_project(
                    name=name,
                    description=str(body.get("description") or ""),
                    workspace_path=str(body.get("workspace_path") or ""),
                    pinned=bool(body.get("pinned")),
                )
                self._json({"ok": True, "project": proj}, status=201)
                return

        m_proj = re.fullmatch(r"/api/projects/([^/]+)", path)
        if m_proj:
            pid = urllib.parse.unquote(m_proj.group(1))
            if method == "PATCH":
                proj = db.update_project(pid, body)
                if not proj:
                    self._error(404, "Project not found.")
                    return
                self._json({"ok": True, "project": proj})
                return
            if method == "DELETE":
                approval_id = str(body.get("approval_id") or "")
                proj = db.get_project(pid)
                if not proj:
                    self._error(404, "Project not found.")
                    return
                if not approval_id:
                    appr = db.create_approval(
                        "delete_project",
                        f"Delete project '{proj['name']}'",
                        "Deletes the project grouping (conversations remain accessible in General History).",
                        {"project_id": pid},
                    )
                    self._json({"ok": False, "requires_approval": True, "approval": appr}, status=202)
                    return
                if not db.consume_approval(approval_id, approve=True):
                    self._error(400, "Invalid or expired approval.")
                    return
                db.delete_project(pid)
                db.log_audit("projects", "delete", proj["name"], "ok")
                self._json({"ok": True})
                return

        # ---- Conversations ----
        if path == "/api/conversations":
            if method == "GET":
                q = (query.get("q") or [""])[0]
                proj_id = (query.get("project_id") or [""])[0] or None
                general_only = (query.get("general") or [""])[0] == "1"
                pinned_only = (query.get("pinned") or [""])[0] == "1"
                self._json({
                    "ok": True,
                    "conversations": db.list_conversations(
                        query=q, project_id=proj_id, general_only=general_only, pinned_only=pinned_only
                    ),
                })
                return
            if method == "POST":
                settings = db.get_all_settings()
                conv = db.create_conversation(
                    title=str(body.get("title") or "New conversation"),
                    project_id=body.get("project_id") or None,
                    agent_id=str(body.get("agent_id") or settings.get("active_agent") or "maya"),
                    model_id=str(body.get("model_id") or settings.get("active_model") or "gemini-2.5-flash"),
                    pinned=bool(body.get("pinned")),
                )
                self._json({"ok": True, "conversation": conv}, status=201)
                return

        m_conv = re.fullmatch(r"/api/conversations/([^/]+)", path)
        if m_conv:
            cid = urllib.parse.unquote(m_conv.group(1))
            if method == "GET":
                conv = db.get_conversation(cid)
                if not conv:
                    self._error(404, "Conversation not found.")
                    return
                self._json({"ok": True, "conversation": conv})
                return
            if method == "PATCH":
                conv = db.update_conversation(cid, body)
                if not conv:
                    self._error(404, "Conversation not found.")
                    return
                self._json({"ok": True, "conversation": conv})
                return
            if method == "DELETE":
                conv = db.get_conversation(cid)
                if not conv:
                    self._error(404, "Conversation not found.")
                    return
                approval_id = str(body.get("approval_id") or "")
                if not approval_id:
                    appr = db.create_approval(
                        "delete_conversation",
                        f"Delete conversation '{conv['title']}'",
                        f"Permanently deletes this conversation and its {len(conv['messages'])} messages.",
                        {"conversation_id": cid},
                    )
                    self._json({"ok": False, "requires_approval": True, "approval": appr}, status=202)
                    return
                if not db.consume_approval(approval_id, approve=True):
                    self._error(400, "Invalid or expired approval.")
                    return
                db.delete_conversation(cid)
                db.log_audit("chat", "delete", conv["title"], "ok")
                self._json({"ok": True})
                return

        # ---- Chat streaming ----
        if path == "/api/chat/stream" and method == "POST":
            self._handle_chat_stream(body)
            return

        # ---- Agents, Models, Tools, Approvals, Termux ----
        if path == "/api/agents" and method == "GET":
            self._json({"ok": True, "agents": get_agents_catalog(self.secret_store)})
            return

        if path == "/api/models" and method == "GET":
            settings = db.get_all_settings()
            self._json({
                "ok": True,
                "active_model": settings.get("active_model"),
                "active_provider": settings.get("active_provider"),
                "models": list_available_models(
                    self.secret_store, str(settings.get("openai_base_url") or self.cfg.default_openai_base_url)
                ),
            })
            return

        if path == "/api/tools" and method == "GET":
            self._json({"ok": True, "tools": get_tools_catalog(self.secret_store)})
            return

        if path == "/api/tools/run" and method == "POST":
            tool_id = str(body.get("tool_id") or "").strip()
            params = body.get("params") if isinstance(body.get("params"), dict) else {}
            approval_id = str(body.get("approval_id") or "") or None
            result = invoke_tool(tool_id, params, db, self.secret_store, self.roots, approval_id=approval_id)
            status = 202 if result.get("requires_approval") else (200 if result.get("ok") else 400)
            self._json(result, status=status)
            return

        if path == "/api/termux/exec" and method == "POST":
            action = str(body.get("action") or "").strip()
            params = body.get("params") if isinstance(body.get("params"), dict) else {}
            approval_id = str(body.get("approval_id") or "") or None
            try:
                plan = inspect_command_plan(action, params, self.roots)
            except (PermissionError, FileNotFoundError, ValueError) as exc:
                self._error(403 if isinstance(exc, PermissionError) else 400, str(exc))
                return
            if plan["requires_approval"] and not approval_id:
                appr = db.create_approval(
                    action,
                    plan["summary"],
                    plan["consequence"],
                    {"action": action, "params": params},
                )
                self._json({"ok": False, "requires_approval": True, "approval": appr}, status=202)
                return
            if approval_id and not db.consume_approval(approval_id, approve=True):
                self._error(400, "Invalid or expired approval token.")
                return
            res = execute_allowlisted_command(action, params, self.roots)
            db.log_audit("termux", action, plan["resolved_path"], "ok" if res["ok"] else "error", res.get("stderr", ""))
            self._json(res)
            return

        m_appr = re.fullmatch(r"/api/approvals/([^/]+)/decide", path)
        if m_appr and method == "POST":
            aid = urllib.parse.unquote(m_appr.group(1))
            approve = bool(body.get("approve"))
            rec = db.consume_approval(aid, approve=approve)
            if not rec:
                self._error(404, "Approval not found, already resolved, or expired.")
                return
            if not approve:
                db.log_audit("approval", rec["action"], rec["summary"], "denied")
                self._json({"ok": True, "approved": False, "action": rec["action"]})
                return
            exec_result = self._execute_approved_record(rec)
            self._json({"ok": True, "approved": True, "action": rec["action"], "result": exec_result})
            return

        # ---- Study Command Center ----
        if path == "/api/study" and method == "GET":
            cls = (query.get("class") or [""])[0] or str(db.get_all_settings().get("study_class") or "10")
            self._json({"ok": True, **db.get_study_overview(cls)})
            return

        m_chap = re.fullmatch(r"/api/study/chapters/(\d+)", path)
        if m_chap and method == "PATCH":
            ch = db.update_chapter(int(m_chap.group(1)), body)
            if not ch:
                self._error(404, "Chapter not found.")
                return
            self._json({"ok": True, "chapter": ch})
            return

        if path == "/api/study/tasks" and method == "POST":
            title = str(body.get("title") or "").strip()
            if not title:
                self._error(400, "Task title is required.")
                return
            task = db.add_task(
                title=title,
                task_type=str(body.get("task_type") or "study"),
                due_date=str(body.get("due_date") or ""),
                due_time=str(body.get("due_time") or ""),
                duration_minutes=int(body.get("duration_minutes") or 25),
                priority=str(body.get("priority") or "medium"),
                subject_id=body.get("subject_id"),
                chapter_id=body.get("chapter_id"),
                notes=str(body.get("notes") or ""),
            )
            self._json({"ok": True, "task": task}, status=201)
            return

        m_task = re.fullmatch(r"/api/study/tasks/(\d+)", path)
        if m_task:
            tid = int(m_task.group(1))
            if method == "PATCH":
                task = db.toggle_task(tid, body.get("done"))
                if not task:
                    self._error(404, "Task not found.")
                    return
                self._json({"ok": True, "task": task})
                return
            if method == "DELETE":
                if not db.delete_task(tid):
                    self._error(404, "Task not found.")
                    return
                self._json({"ok": True})
                return

        if path == "/api/study/tests" and method == "POST":
            title = str(body.get("title") or "").strip()
            if not title:
                self._error(400, "Test title is required.")
                return
            rec = db.add_test_record(
                title=title,
                score=float(body.get("score") or 0),
                max_score=float(body.get("max_score") or 100),
                test_date=str(body.get("test_date") or ""),
                subject_id=body.get("subject_id"),
                chapter_id=body.get("chapter_id"),
                notes=str(body.get("notes") or ""),
            )
            self._json({"ok": True, "test": rec}, status=201)
            return

        if path == "/api/study/questions" and method == "POST":
            qtext = str(body.get("question") or "").strip()
            if not qtext:
                self._error(400, "Question text is required.")
                return
            rec = db.add_question(
                question=qtext,
                answer=str(body.get("answer") or ""),
                subject_id=body.get("subject_id"),
                chapter_id=body.get("chapter_id"),
            )
            self._json({"ok": True, "question": rec}, status=201)
            return

        m_q = re.fullmatch(r"/api/study/questions/(\d+)", path)
        if m_q and method == "PATCH":
            rec = db.update_question_status(int(m_q.group(1)), str(body.get("status") or ""))
            if not rec:
                self._error(404, "Question not found or invalid status.")
                return
            self._json({"ok": True, "question": rec})
            return

        if path == "/api/study/reminders" and method == "POST":
            title = str(body.get("title") or "").strip()
            remind_at = str(body.get("remind_at") or "").strip()
            if not title:
                self._error(400, "Reminder title is required.")
                return
            rec = db.add_reminder(title=title, remind_at=remind_at, subject_id=body.get("subject_id"))
            self._json({"ok": True, "reminder": rec}, status=201)
            return

        m_rem = re.fullmatch(r"/api/study/reminders/(\d+)", path)
        if m_rem and method == "DELETE":
            if not db.delete_reminder(int(m_rem.group(1))):
                self._error(404, "Reminder not found.")
                return
            self._json({"ok": True})
            return

        if path == "/api/study/inspect-db" and method == "POST":
            raw_p = str(body.get("path") or "").strip()
            self._json(inspect_external_sqlite(raw_p))
            return

        if path == "/api/study/import-db" and method == "POST":
            raw_p = str(body.get("path") or "").strip()
            cls = str(body.get("class_level") or "10")
            res = import_external_sqlite(db, raw_p, class_level=cls)
            db.log_audit("study", "import_db", raw_p, "ok" if res.get("ok") else "error")
            self._json(res, status=200 if res.get("ok") else 400)
            return

        if path == "/api/audit" and method == "GET":
            self._json({"ok": True, "logs": db.list_audit_logs()})
            return

        self._error(404, f"Unknown endpoint: {path}")

    def _execute_approved_record(self, rec: Dict[str, Any]) -> Dict[str, Any]:
        action = rec["action"]
        payload = rec.get("payload") or {}
        if action == "delete_conversation":
            ok = self.db.delete_conversation(str(payload.get("conversation_id") or ""))
            self.db.log_audit("chat", "delete_conversation", str(payload.get("conversation_id") or ""), "ok" if ok else "error")
            return {"ok": ok, "deleted": ok}
        if action == "delete_project":
            ok = self.db.delete_project(str(payload.get("project_id") or ""))
            self.db.log_audit("projects", "delete_project", str(payload.get("project_id") or ""), "ok" if ok else "error")
            return {"ok": ok, "deleted": ok}
        if action == "termux_api":
            res = run_termux_api(str(payload.get("action") or ""), payload.get("params") or {})
            self.db.log_audit("termux_api", str(payload.get("action") or ""), "approved", "ok" if res.get("ok") else "error")
            return res
        cmd_action = str(payload.get("action") or action)
        res = execute_allowlisted_command(cmd_action, payload.get("params") or {}, self.roots)
        self.db.log_audit("command", cmd_action, str((payload.get("params") or {}).get("path") or ""), "ok" if res.get("ok") else "error")
        return res

    # ---- SSE Chat Streaming ----
    def _sse_start(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self._send_security_headers()
        self.end_headers()

    def _sse_emit(self, event: str, data: Dict[str, Any]) -> None:
        chunk = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n".encode("utf-8")
        self.wfile.write(chunk)
        self.wfile.flush()

    def _handle_chat_stream(self, body: Dict[str, Any]) -> None:
        message = str(body.get("message") or "").strip()
        if not message:
            self._error(400, "Message is required.")
            return

        settings = self.db.get_all_settings()
        conv_id = str(body.get("conversation_id") or "").strip()
        agent_id = str(body.get("agent_id") or settings.get("active_agent") or "maya")
        model_id = str(body.get("model_id") or settings.get("active_model") or "gemini-2.5-flash")
        provider = str(body.get("provider") or settings.get("active_provider") or "gemini")
        research_mode = bool(body.get("research")) or agent_id == "research" or message.lower().startswith("/research ")
        if message.lower().startswith("/research "):
            message = message[10:].strip()

        if not conv_id or not self.db.get_conversation(conv_id):
            created = self.db.create_conversation(
                project_id=body.get("project_id") or None,
                agent_id=agent_id,
                model_id=model_id,
            )
            conv_id = created["id"]

        conv = self.db.get_conversation(conv_id) or {}
        history = [
            {"role": m["role"], "content": m["content"]}
            for m in (conv.get("messages") or [])[-14:]
        ]
        self.db.add_message(conv_id, "user", message)

        self._sse_start()
        self._sse_emit("meta", {"conversation_id": conv_id, "title": (self.db.get_conversation(conv_id) or {}).get("title", "Chat")})

        # 1. Check deterministic Termux / safety commands first
        cmd = classify_chat_command(message)
        if cmd:
            if cmd["type"] == "blocked":
                self.db.add_message(conv_id, "assistant", cmd["message"], model_used="safety-policy")
                self._sse_emit("delta", {"text": cmd["message"]})
                self._sse_emit("done", {"conversation_id": conv_id, "text": cmd["message"], "model": "safety-policy", "sources": []})
                return

            tool_res = invoke_tool(cmd["tool_id"], cmd["params"], self.db, self.secret_store, self.roots)
            if tool_res.get("requires_approval"):
                appr = tool_res["approval"]
                note = f"Approval required before executing `{appr['action']}`: {appr['consequence']}"
                self.db.add_message(conv_id, "assistant", note, model_used="approval-gate", meta={"approval_id": appr["id"]})
                self._sse_emit("approval", {"conversation_id": conv_id, "approval": appr, "message": note})
                self._sse_emit("done", {"conversation_id": conv_id, "text": note, "model": "approval-gate", "sources": []})
                return

            summary_text = _format_tool_reply(cmd["tool_id"], tool_res)
            meta_payload = {"tool_result": tool_res}
            self.db.add_message(conv_id, "assistant", summary_text, model_used=f"tool:{cmd['tool_id']}", meta=meta_payload)
            self._sse_emit("tool", {"tool": cmd["tool_id"], "result": tool_res})
            self._sse_emit("delta", {"text": summary_text})
            self._sse_emit("done", {"conversation_id": conv_id, "text": summary_text, "model": f"tool:{cmd['tool_id']}", "sources": []})
            return

        # 2. Build context-aware system prompt
        sys_parts = [
            "You are KYROS, a calm, accurate, Termux-native personal AI assistant.",
            "Be concise and truthful. Never fabricate device data, file contents, or web sources.",
        ]
        if conv.get("project_name"):
            sys_parts.append(f"Active project: {conv['project_name']}.")
            if conv.get("project_workspace"):
                sys_parts.append(f"Project workspace: {conv['project_workspace']}.")
        if agent_id == "study":
            overview = self.db.get_study_overview(str(settings.get("study_class") or "10"))
            st = overview["stats"]
            open_titles = [t["title"] for t in overview["tasks"] if not t["done"]][:5]
            sys_parts.append(
                f"Study context (Class {overview['class_level']}): "
                f"{st['completed_chapters']}/{st['total_chapters']} chapters completed, "
                f"{st['due_revisions']} due revisions, {st['open_tasks']} open tasks"
                + (f" ({', '.join(open_titles)})" if open_titles else ".")
            )
        if research_mode:
            sys_parts.append("Research mode is active: ground factual claims in Google Search results and clearly distinguish verified facts from analysis.")

        turn_messages = history + [{"role": "user", "content": message}]
        system_instruction = " ".join(sys_parts)

        if provider == "openai" and not research_mode:
            base_url = str(settings.get("openai_base_url") or self.cfg.default_openai_base_url)
            oai_key = self.secret_store.get_key("openai_api_key")
            stream = stream_openai_compat_chat(base_url, oai_key, model_id, turn_messages, system_instruction)
        else:
            gem_key = self.secret_store.get_key("gemini_api_key")
            gem_model = model_id if model_id.startswith("gemini") else "gemini-2.5-flash"
            stream = stream_gemini_chat(gem_key, gem_model, turn_messages, system_instruction, research=research_mode)

        for ev in stream:
            etype = ev.get("type")
            if etype == "delta":
                self._sse_emit("delta", {"text": ev["text"]})
            elif etype == "sources":
                self._sse_emit("sources", ev)
            elif etype == "error":
                err_msg = str(ev["error"])
                self.db.add_message(conv_id, "assistant", err_msg, model_used="error", meta={"error": True})
                self._sse_emit("error", {"conversation_id": conv_id, "error": err_msg})
                return
            elif etype == "done":
                meta_out = {
                    "sources": ev.get("sources") or [],
                    "queries": ev.get("queries") or [],
                    "research_status": ev.get("research_status") or "none",
                }
                self.db.add_message(conv_id, "assistant", ev["text"], model_used=ev.get("model") or model_id, meta=meta_out)
                self._sse_emit("done", {"conversation_id": conv_id, **ev})
                return


def _format_tool_reply(tool_id: str, tool_res: Dict[str, Any]) -> str:
    if not tool_res.get("ok"):
        return f"Tool `{tool_id}` reported an error: {tool_res.get('error') or 'Unknown failure.'}"
    out = tool_res.get("output")
    if tool_id == "device_telemetry" and isinstance(out, dict):
        ram = out.get("ram") or {}
        st = out.get("storage") or {}
        dev = out.get("device") or {}
        bat = out.get("battery") or {}
        def gb(v: Any) -> str:
            return f"{v / (1024**3):.2f} GB" if isinstance(v, (int, float)) else "Unavailable"
        bat_str = f"{bat.get('percentage')}% ({bat.get('status')})" if bat.get("available") else f"Unavailable ({bat.get('reason', 'n/a')})"
        return (
            f"Live Termux Device Telemetry:\n"
            f"- Device: {dev.get('model') or 'Unavailable'} (Android {dev.get('android_version') or '?'})\n"
            f"- RAM: {gb(ram.get('available_bytes'))} available / {gb(ram.get('total_bytes'))} total ({ram.get('percent_used')}% used)\n"
            f"- Storage ({st.get('mount')}): {gb(st.get('available_bytes'))} free / {gb(st.get('total_bytes'))} total ({st.get('percent_used')}% used)\n"
            f"- Battery: {bat_str}"
        )
    if isinstance(out, dict) and "stdout" in out:
        code = out.get("exit_code")
        stdout = (out.get("stdout") or "").strip() or "(no stdout)"
        stderr = (out.get("stderr") or "").strip()
        return f"Command `{tool_id}` exited with code {code}.\n\n{stdout}" + (f"\n\nstderr:\n{stderr}" if stderr else "")
    return json.dumps(out, ensure_ascii=False, indent=2)


def build_server(
    cfg: Optional[RuntimeConfig] = None,
    with_reminders: bool = True,
    pairing_code: Optional[str] = None,
) -> Tuple[ThreadingHTTPServer, Dict[str, Any]]:
    config = cfg or RuntimeConfig()
    db = KyrosDatabase(config.db_path)
    ensure_default_study_seed(db)
    secret_store = SecretStore(config.data_dir / "secrets.json")
    bridge_token = load_or_create_bridge_token(config.data_dir / ".bridge_token")
    code = pairing_code or generate_pairing_code()
    sessions = SessionManager(code, bridge_token)
    roots = parse_workspace_roots(primary_root=config.project_root)

    class BoundHandler(KyrosHandler):
        pass

    BoundHandler.cfg = config
    BoundHandler.db = db
    BoundHandler.secret_store = secret_store
    BoundHandler.sessions = sessions
    BoundHandler.started_at = time.time()
    BoundHandler.roots = roots

    server = ThreadingHTTPServer((config.host, config.port), BoundHandler)
    server.daemon_threads = True
    watcher = ReminderWatcher(db) if with_reminders else None
    if watcher:
        watcher.start()

    return server, {
        "config": config,
        "db": db,
        "secret_store": secret_store,
        "pairing_code": code,
        "bridge_token": bridge_token,
        "watcher": watcher,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="KYROS V1 Termux-Native Assistant")
    parser.add_argument("--port", type=int, default=RuntimeConfig().port)
    parser.add_argument("--no-reminders", action="store_true")
    args = parser.parse_args(argv)

    cfg = RuntimeConfig(port=args.port)
    server, ctx = build_server(cfg, with_reminders=not args.no_reminders)
    print("=" * 60, flush=True)
    print(f"KYROS V1 ({APP_VERSION}) running on http://{cfg.host}:{cfg.port}", flush=True)
    print(f"Database: {cfg.db_path}", flush=True)
    print(f"Browser Unlock Pairing Code: {ctx['pairing_code']}", flush=True)
    print("=" * 60, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down KYROS V1.", flush=True)
    finally:
        if ctx["watcher"]:
            ctx["watcher"].stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
