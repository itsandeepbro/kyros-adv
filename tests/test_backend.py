"""Comprehensive unit and HTTP integration tests for KYROS V1."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from backend.agents_tools import classify_chat_command
from backend.config import RuntimeConfig, SecretStore, parse_workspace_roots, redact_secrets
from backend.database import KyrosDatabase
from backend.gemini_client import stream_gemini_chat
from backend.server import build_server
from backend.study_importer import import_external_sqlite, inspect_external_sqlite


class FakeSSEResponse:
    def __init__(self, lines: list[bytes]):
        self._buf = io.BytesIO(b"".join(lines))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __iter__(self):
        return iter(self._buf)


class KyrosV1Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = self.root / "workspace"
        self.ws.mkdir(parents=True)
        (self.ws / "sample.txt").write_text("hello kyros\n", encoding="utf-8")
        (self.ws / ".env").write_text("GEMINI_API_KEY=AIzaFakeSecret1234567890123456\n", encoding="utf-8")

        self.data_dir = self.root / "data"
        self.web_dir = Path(__file__).resolve().parent.parent / "web"
        self.cfg = RuntimeConfig(
            project_root=self.ws,
            web_dir=self.web_dir,
            data_dir=self.data_dir,
            db_path=self.data_dir / "kyros_v1.db",
            port=0,
        )
        self.server, self.ctx = build_server(self.cfg, with_reminders=False, pairing_code="TEST-9876")
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _req(self, path: str, method: str = "GET", body=None, headers=None):
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base}{path}", data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            body_txt = exc.read().decode("utf-8")
            hdrs_dict = dict(exc.headers or {})
            code = exc.code
            exc.close()
            return code, hdrs_dict, body_txt

    def _pair_cookie(self):
        status, hdrs, raw = self._req("/api/auth/pair", "POST", {"pairing_code": "test9876"})
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        cookie = hdrs.get("Set-Cookie", "").split(";", 1)[0]
        return {"Cookie": cookie, "X-KYROS-CSRF": payload["csrf_token"]}

    def test_auth_csrf_and_origin_guards(self):
        # 1. Unauthenticated /api/device blocked
        st, _, _ = self._req("/api/device")
        self.assertEqual(st, 401)

        # 2. Bad pairing code rejected
        st, _, _ = self._req("/api/auth/pair", "POST", {"pairing_code": "BAD-0000"})
        self.assertEqual(st, 401)

        # 3. Cross-origin rejected
        st, hdrs, _ = self._req(
            "/api/auth/pair",
            "POST",
            {"pairing_code": "TEST-9876"},
            headers={"Origin": "https://attacker.example"},
        )
        self.assertEqual(st, 403)
        self.assertNotEqual(hdrs.get("Access-Control-Allow-Origin"), "*")

        # 4. Valid pairing unlocks GET, while POST without CSRF fails
        auth_hdrs = self._pair_cookie()
        st, _, _ = self._req("/api/device", headers={"Cookie": auth_hdrs["Cookie"]})
        self.assertEqual(st, 200)

        st, _, _ = self._req("/api/projects", "POST", {"name": "NoCSRF"}, headers={"Cookie": auth_hdrs["Cookie"]})
        self.assertEqual(st, 401)

        st, _, _ = self._req("/api/projects", "POST", {"name": "WithCSRF"}, headers=auth_hdrs)
        self.assertEqual(st, 201)

        # 5. Logout revokes cookie
        st, _, _ = self._req("/api/auth/logout", "POST", {}, headers=auth_hdrs)
        self.assertEqual(st, 200)
        st, _, _ = self._req("/api/device", headers=auth_hdrs)
        self.assertEqual(st, 401)

    def test_secrets_masked_and_excluded_from_backups(self):
        auth = self._pair_cookie()
        fake_key = "AIzaSyTestDummyKeyValue1234567890ABCD"
        st, _, raw = self._req("/api/secrets", "PUT", {"gemini_api_key": fake_key}, headers=auth)
        self.assertEqual(st, 200)
        sec_info = json.loads(raw)["secrets"]["gemini_api_key"]
        self.assertTrue(sec_info["configured"])
        self.assertEqual(sec_info["hint"], "...ABCD")
        self.assertNotIn(fake_key, raw)

        # Settings and backup never expose API keys
        _, _, set_raw = self._req("/api/settings", headers=auth)
        self.assertNotIn(fake_key, set_raw)
        _, _, bak_raw = self._req("/api/backup", headers=auth)
        self.assertNotIn(fake_key, bak_raw)

        # Redaction test
        self.assertNotIn(fake_key, redact_secrets(f"failed key={fake_key}"))

    def test_termux_allowlist_boundaries_and_destructive_approval(self):
        auth = self._pair_cookie()

        # Safe workspace read auto-runs
        st, _, raw = self._req("/api/termux/exec", "POST", {"action": "read_file", "params": {"path": "sample.txt"}}, headers=auth)
        self.assertEqual(st, 200)
        self.assertIn("hello kyros", json.loads(raw)["stdout"])

        # Reading .env or traversing outside workspace is blocked
        st, _, _ = self._req("/api/termux/exec", "POST", {"action": "read_file", "params": {"path": ".env"}}, headers=auth)
        self.assertEqual(st, 403)
        st, _, _ = self._req("/api/termux/exec", "POST", {"action": "read_file", "params": {"path": "../../etc/passwd"}}, headers=auth)
        self.assertEqual(st, 403)
        st, _, _ = self._req("/api/termux/exec", "POST", {"action": "raw_shell", "params": {"cmd": "ls"}}, headers=auth)
        self.assertEqual(st, 403)

        # Deleting a file requires approval first
        st, _, raw = self._req("/api/termux/exec", "POST", {"action": "delete_file", "params": {"path": "sample.txt"}}, headers=auth)
        self.assertEqual(st, 202)
        appr = json.loads(raw)["approval"]
        self.assertTrue((self.ws / "sample.txt").exists())

        # Denying leaves file intact
        st, _, _ = self._req(f"/api/approvals/{appr['id']}/decide", "POST", {"approve": False}, headers=auth)
        self.assertEqual(st, 200)
        self.assertTrue((self.ws / "sample.txt").exists())

        # Approving deletes the file
        st, _, raw = self._req("/api/termux/exec", "POST", {"action": "delete_file", "params": {"path": "sample.txt"}}, headers=auth)
        appr2 = json.loads(raw)["approval"]
        st, _, _ = self._req(f"/api/approvals/{appr2['id']}/decide", "POST", {"approve": True}, headers=auth)
        self.assertEqual(st, 200)
        self.assertFalse((self.ws / "sample.txt").exists())

        # Classifier blocks dangerous raw shell commands
        blocked = classify_chat_command("rm -rf /")
        self.assertEqual(blocked["type"], "blocked")

    def test_projects_conversations_search_and_pinning(self):
        auth = self._pair_cookie()
        _, _, p_raw = self._req("/api/projects", "POST", {"name": "Physics Boards", "pinned": True}, headers=auth)
        proj_id = json.loads(p_raw)["project"]["id"]

        _, _, c1_raw = self._req("/api/conversations", "POST", {"title": "General Chat"}, headers=auth)
        c1_id = json.loads(c1_raw)["conversation"]["id"]
        _, _, c2_raw = self._req("/api/conversations", "POST", {"title": "Optics Prep", "project_id": proj_id, "pinned": True}, headers=auth)
        c2_id = json.loads(c2_raw)["conversation"]["id"]

        self.ctx["db"].add_message(c2_id, "user", "Explain Snell's law formula")

        # Separate normal vs project chats & search
        _, _, gen_raw = self._req("/api/conversations?general=1", headers=auth)
        gen_ids = [c["id"] for c in json.loads(gen_raw)["conversations"]]
        self.assertIn(c1_id, gen_ids)
        self.assertNotIn(c2_id, gen_ids)

        _, _, search_raw = self._req("/api/conversations?q=Snell", headers=auth)
        search_ids = [c["id"] for c in json.loads(search_raw)["conversations"]]
        self.assertEqual(search_ids, [c2_id])

    def test_study_persistence_and_readonly_import(self):
        auth = self._pair_cookie()
        st, _, study_raw = self._req("/api/study?class=10", headers=auth)
        self.assertEqual(st, 200)
        study = json.loads(study_raw)
        self.assertGreater(study["stats"]["total_chapters"], 10)

        first_chap = study["subjects"][0]["chapters"][0]
        st, _, ch_raw = self._req(
            f"/api/study/chapters/{first_chap['id']}",
            "PATCH",
            {"status": "revised", "mark_revised": True},
            headers=auth,
        )
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(ch_raw)["chapter"]["next_revision_date"])

        # Build a mock external study.db and verify read-only import leaves original untouched
        ext_db = self.root / "study.db"
        conn = sqlite3.connect(ext_db)
        conn.executescript(
            """
            CREATE TABLE subjects(id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE chapters(id INTEGER PRIMARY KEY, subject_id INTEGER, name TEXT);
            CREATE TABLE tasks(id INTEGER PRIMARY KEY, title TEXT, subject_id INTEGER, due_date TEXT, done INTEGER);
            INSERT INTO subjects VALUES(1, 'Computer Applications');
            INSERT INTO chapters VALUES(1, 1, 'HTML & Cyber Safety');
            INSERT INTO tasks VALUES(1, 'Revise CSS selectors', 1, '2026-12-20', 0);
            """
        )
        conn.commit()
        conn.close()
        before_bytes = ext_db.read_bytes()

        info = inspect_external_sqlite(str(ext_db))
        self.assertTrue(info["ok"])
        self.assertEqual(info["detected_schema"], "study_command_center")

        imp = import_external_sqlite(self.ctx["db"], str(ext_db), class_level="10")
        self.assertTrue(imp["ok"])
        self.assertEqual(imp["imported"]["subjects"], 1)
        self.assertEqual(imp["imported"]["tasks"], 1)
        self.assertEqual(ext_db.read_bytes(), before_bytes)

    def test_gemini_research_streaming_and_error_handling(self):
        # Missing key reports honest error
        events = list(stream_gemini_chat("", "gemini-2.5-flash", [{"role": "user", "content": "hi"}], research=True))
        self.assertEqual(events[0]["type"], "error")

        # Mock grounded SSE response
        sse_lines = [
            b'data: {"candidates":[{"content":{"parts":[{"text":"CBSE uses competency questions."}]},"groundingMetadata":{"webSearchQueries":["CBSE 2026 pattern"],"groundingChunks":[{"web":{"uri":"https://cbseacademic.nic.in","title":"CBSE Academic"}}]}}]}\n',
            b"\n",
        ]
        with patch("urllib.request.urlopen", return_value=FakeSSEResponse(sse_lines)):
            evs = list(stream_gemini_chat("AIzaFakeKey12345678901234567890", "gemini-2.5-flash", [{"role": "user", "content": "CBSE update"}], research=True))
        done = [e for e in evs if e["type"] == "done"][0]
        self.assertIn("competency", done["text"])
        self.assertEqual(done["research_status"], "verified_grounding")
        self.assertEqual(done["sources"][0]["url"], "https://cbseacademic.nic.in")

    def test_live_device_tools_and_chat_stream_endpoints(self):
        auth = self._pair_cookie()
        # 1. Real /api/device endpoint returns genuine hardware stats
        st, _, dev_raw = self._req("/api/device", headers=auth)
        self.assertEqual(st, 200)
        dev = json.loads(dev_raw)
        self.assertTrue(dev["ok"])
        self.assertIsInstance(dev["ram"]["total_bytes"], int)
        self.assertIsInstance(dev["storage"]["total_bytes"], int)

        # 2. /api/agents, /api/models, /api/tools, and /api/tools/run
        st, _, ag_raw = self._req("/api/agents", headers=auth)
        self.assertEqual(st, 200)
        agents = {a["id"]: a for a in json.loads(ag_raw)["agents"]}
        self.assertFalse(agents["maya"]["available"])  # No key configured yet
        self.assertTrue(agents["termux"]["available"])

        st, _, tool_raw = self._req("/api/tools/run", "POST", {"tool_id": "workspace_ls", "params": {"path": "."}}, headers=auth)
        self.assertEqual(st, 200)
        self.assertIn("sample.txt", json.loads(tool_raw)["output"]["stdout"])

        # 3. /api/chat/stream with deterministic Termux command and blocked shell command
        st, _, sse_ok = self._req("/api/chat/stream", "POST", {"message": "ls"}, headers=auth)
        self.assertEqual(st, 200)
        self.assertIn("sample.txt", sse_ok)

        st, _, sse_blk = self._req("/api/chat/stream", "POST", {"message": "sudo rm -rf /"}, headers=auth)
        self.assertEqual(st, 200)
        self.assertIn("Blocked by KYROS safety rules", sse_blk)

        # 4. Static web assets serve cleanly
        st, _, html = self._req("/")
        self.assertEqual(st, 200)
        self.assertIn("KYROS", html)
        st, _, css = self._req("/css/liquid-glass.css")
        self.assertEqual(st, 200)
        st, _, js = self._req("/js/main.js")
        self.assertEqual(st, 200)


if __name__ == "__main__":
    unittest.main()
