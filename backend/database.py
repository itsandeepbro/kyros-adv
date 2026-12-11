"""Brand-new SQLite database layer for KYROS V1 (WAL mode, parameterized queries)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    workspace_path TEXT NOT NULL DEFAULT '',
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
    agent_id TEXT NOT NULL DEFAULT 'maya',
    model_id TEXT NOT NULL DEFAULT 'gemini-2.5-flash',
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conv_project ON conversations(project_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_conv_pinned ON conversations(pinned, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK(role IN ('user', 'assistant', 'system')),
    content TEXT NOT NULL,
    model_used TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id, created_at ASC);

CREATE TABLE IF NOT EXISTS study_subjects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    class_level TEXT NOT NULL DEFAULT '10',
    name TEXT NOT NULL,
    icon TEXT NOT NULL DEFAULT '◎',
    meta TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'kyros-seed',
    created_at TEXT NOT NULL,
    UNIQUE(class_level, name)
);

CREATE TABLE IF NOT EXISTS study_chapters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER NOT NULL REFERENCES study_subjects(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    key_topics TEXT NOT NULL DEFAULT '',
    important INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'not_started' CHECK(status IN ('not_started', 'in_progress', 'revised', 'mastered')),
    confidence INTEGER NOT NULL DEFAULT 0,
    revision_count INTEGER NOT NULL DEFAULT 0,
    next_revision_date TEXT NOT NULL DEFAULT '',
    last_studied_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    UNIQUE(subject_id, title)
);
CREATE INDEX IF NOT EXISTS idx_chapters_subject ON study_chapters(subject_id);

CREATE TABLE IF NOT EXISTS study_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
    chapter_id INTEGER REFERENCES study_chapters(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    task_type TEXT NOT NULL DEFAULT 'study' CHECK(task_type IN ('study', 'revision', 'practice', 'reminder')),
    due_date TEXT NOT NULL DEFAULT '',
    due_time TEXT NOT NULL DEFAULT '',
    duration_minutes INTEGER NOT NULL DEFAULT 25,
    priority TEXT NOT NULL DEFAULT 'medium' CHECK(priority IN ('low', 'medium', 'high')),
    done INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    completed_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tasks_due ON study_tasks(done, due_date);

CREATE TABLE IF NOT EXISTS study_tests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
    chapter_id INTEGER REFERENCES study_chapters(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    score REAL NOT NULL,
    max_score REAL NOT NULL,
    test_date TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS study_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
    chapter_id INTEGER REFERENCES study_chapters(id) ON DELETE SET NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unseen' CHECK(status IN ('unseen', 'review', 'mastered')),
    last_practiced_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS study_reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    remind_at TEXT NOT NULL,
    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
    delivered INTEGER NOT NULL DEFAULT 0,
    termux_notified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_approvals (
    id TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    summary TEXT NOT NULL,
    consequence TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'denied', 'executed', 'expired')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS import_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL,
    source_schema TEXT NOT NULL,
    imported_counts_json TEXT NOT NULL,
    imported_at TEXT NOT NULL
);
"""

DEFAULT_SETTINGS: Dict[str, Any] = {
    "active_model": "gemini-2.5-flash",
    "active_provider": "gemini",
    "active_agent": "maya",
    "openai_base_url": "http://127.0.0.1:11434/v1",
    "openai_model": "llama3.2",
    "theme_index": 0,
    "reduced_blur": False,
    "voice_response": False,
    "wake_word_enabled": False,
    "research_mode": False,
    "study_class": "10",
    "morning_routine": True,
    "focus_mode": False,
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def local_today_iso() -> str:
    return date.today().isoformat()


def make_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class KyrosDatabase:
    """Thread-safe per-call SQLite manager for KYROS V1."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=20.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA busy_timeout = 10000")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            ts = now_iso()
            for key, val in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value, updated_at) VALUES(?, ?, ?)",
                    (key, json.dumps(val), ts),
                )

    # ------------------------------------------------------------------ settings
    def get_all_settings(self) -> Dict[str, Any]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        out = dict(DEFAULT_SETTINGS)
        for row in rows:
            try:
                out[row["key"]] = json.loads(row["value"])
            except ValueError:
                out[row["key"]] = row["value"]
        # Hard guard: never store or return API keys inside settings table
        for forbidden in ("gemini_api_key", "openai_api_key", "api_key"):
            out.pop(forbidden, None)
        return out

    def update_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        clean = {k: v for k, v in patch.items() if k in DEFAULT_SETTINGS}
        ts = now_iso()
        with self.connect() as conn:
            for key, val in clean.items():
                conn.execute(
                    """
                    INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (key, json.dumps(val), ts),
                )
        return self.get_all_settings()

    # ------------------------------------------------------------------ projects
    def list_projects(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT p.*,
                       (SELECT COUNT(*) FROM conversations c WHERE c.project_id = p.id) AS chat_count
                FROM projects p
                ORDER BY p.pinned DESC, p.updated_at DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def create_project(
        self, name: str, description: str = "", workspace_path: str = "", pinned: bool = False
    ) -> Dict[str, Any]:
        pid = make_id("proj")
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO projects(id, name, description, workspace_path, pinned, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, name.strip(), description.strip(), workspace_path.strip(), 1 if pinned else 0, ts, ts),
            )
            row = conn.execute("SELECT *, 0 AS chat_count FROM projects WHERE id = ?", (pid,)).fetchone()
        return dict(row)

    def update_project(self, project_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {}
        if "name" in patch and str(patch["name"]).strip():
            allowed["name"] = str(patch["name"]).strip()
        if "description" in patch:
            allowed["description"] = str(patch["description"]).strip()
        if "workspace_path" in patch:
            allowed["workspace_path"] = str(patch["workspace_path"]).strip()
        if "pinned" in patch:
            allowed["pinned"] = 1 if patch["pinned"] else 0
        if not allowed:
            return self.get_project(project_id)
        allowed["updated_at"] = now_iso()
        cols = ", ".join(f"{k} = ?" for k in allowed)
        vals = list(allowed.values()) + [project_id]
        with self.connect() as conn:
            cur = conn.execute(f"UPDATE projects SET {cols} WHERE id = ?", vals)
            if cur.rowcount == 0:
                return None
        return self.get_project(project_id)

    def get_project(self, project_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT p.*,
                       (SELECT COUNT(*) FROM conversations c WHERE c.project_id = p.id) AS chat_count
                FROM projects p WHERE p.id = ?
                """,
                (project_id,),
            ).fetchone()
        return dict(row) if row else None

    def delete_project(self, project_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------ conversations & messages
    def list_conversations(
        self,
        query: str = "",
        project_id: Optional[str] = None,
        general_only: bool = False,
        pinned_only: bool = False,
    ) -> List[Dict[str, Any]]:
        sql = """
            SELECT c.*,
                   p.name AS project_name,
                   (SELECT content FROM messages m WHERE m.conversation_id = c.id ORDER BY m.created_at DESC LIMIT 1) AS last_message,
                   (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count
            FROM conversations c
            LEFT JOIN projects p ON p.id = c.project_id
            WHERE 1=1
        """
        params: List[Any] = []
        if general_only:
            sql += " AND c.project_id IS NULL"
        elif project_id:
            sql += " AND c.project_id = ?"
            params.append(project_id)
        if pinned_only:
            sql += " AND c.pinned = 1"
        if query.strip():
            like = f"%{query.strip()}%"
            sql += """
                AND (c.title LIKE ? OR EXISTS (
                    SELECT 1 FROM messages m WHERE m.conversation_id = c.id AND m.content LIKE ?
                ))
            """
            params.extend([like, like])
        sql += " ORDER BY c.pinned DESC, c.updated_at DESC"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def create_conversation(
        self,
        title: str = "New conversation",
        project_id: Optional[str] = None,
        agent_id: str = "maya",
        model_id: str = "gemini-2.5-flash",
        pinned: bool = False,
    ) -> Dict[str, Any]:
        cid = make_id("conv")
        ts = now_iso()
        with self.connect() as conn:
            if project_id:
                proj = conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)).fetchone()
                if not proj:
                    project_id = None
            conn.execute(
                """
                INSERT INTO conversations(id, title, project_id, agent_id, model_id, pinned, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cid, title.strip() or "New conversation", project_id, agent_id, model_id, 1 if pinned else 0, ts, ts),
            )
        return self.get_conversation(cid) or {}

    def get_conversation(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT c.*, p.name AS project_name, p.workspace_path AS project_workspace
                FROM conversations c
                LEFT JOIN projects p ON p.id = c.project_id
                WHERE c.id = ?
                """,
                (conversation_id,),
            ).fetchone()
            if not row:
                return None
            msgs = conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at ASC, rowid ASC",
                (conversation_id,),
            ).fetchall()
        conv = dict(row)
        formatted_msgs = []
        for m in msgs:
            d = dict(m)
            try:
                d["meta"] = json.loads(d.pop("meta_json") or "{}")
            except ValueError:
                d["meta"] = {}
            formatted_msgs.append(d)
        conv["messages"] = formatted_msgs
        return conv

    def update_conversation(self, conversation_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed: Dict[str, Any] = {}
        if "title" in patch and str(patch["title"]).strip():
            allowed["title"] = str(patch["title"]).strip()[:120]
        if "pinned" in patch:
            allowed["pinned"] = 1 if patch["pinned"] else 0
        if "project_id" in patch:
            allowed["project_id"] = patch["project_id"] or None
        if "agent_id" in patch:
            allowed["agent_id"] = str(patch["agent_id"])
        if "model_id" in patch:
            allowed["model_id"] = str(patch["model_id"])
        if not allowed:
            return self.get_conversation(conversation_id)
        allowed["updated_at"] = now_iso()
        cols = ", ".join(f"{k} = ?" for k in allowed)
        vals = list(allowed.values()) + [conversation_id]
        with self.connect() as conn:
            cur = conn.execute(f"UPDATE conversations SET {cols} WHERE id = ?", vals)
            if cur.rowcount == 0:
                return None
        return self.get_conversation(conversation_id)

    def delete_conversation(self, conversation_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
            return cur.rowcount > 0

    def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        model_used: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        mid = make_id("msg")
        ts = now_iso()
        meta_str = json.dumps(meta or {}, ensure_ascii=False)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO messages(id, conversation_id, role, content, model_used, meta_json, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                """,
                (mid, conversation_id, role, content, model_used, meta_str, ts),
            )
            conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (ts, conversation_id))
            # Auto-title new conversations from first user message
            if role == "user":
                conv = conn.execute(
                    "SELECT title FROM conversations WHERE id = ?", (conversation_id,)
                ).fetchone()
                if conv and conv["title"] in ("New conversation", ""):
                    auto_title = " ".join(content.strip().split())[:52]
                    if auto_title:
                        conn.execute(
                            "UPDATE conversations SET title = ? WHERE id = ?",
                            (auto_title, conversation_id),
                        )
        return {
            "id": mid,
            "conversation_id": conversation_id,
            "role": role,
            "content": content,
            "model_used": model_used,
            "meta": meta or {},
            "created_at": ts,
        }

    # ------------------------------------------------------------------ study
    def get_study_overview(self, class_level: str = "10") -> Dict[str, Any]:
        with self.connect() as conn:
            subjects = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM study_subjects WHERE class_level = ? ORDER BY id ASC",
                    (class_level,),
                ).fetchall()
            ]
            for subj in subjects:
                subj["chapters"] = [
                    dict(c)
                    for c in conn.execute(
                        "SELECT * FROM study_chapters WHERE subject_id = ? ORDER BY id ASC",
                        (subj["id"],),
                    ).fetchall()
                ]
            tasks = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT t.*, s.name AS subject_name
                    FROM study_tasks t
                    LEFT JOIN study_subjects s ON s.id = t.subject_id
                    ORDER BY t.done ASC, CASE t.priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, t.due_date ASC, t.id DESC
                    """
                ).fetchall()
            ]
            tests = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT tt.*, s.name AS subject_name, c.title AS chapter_title
                    FROM study_tests tt
                    LEFT JOIN study_subjects s ON s.id = tt.subject_id
                    LEFT JOIN study_chapters c ON c.id = tt.chapter_id
                    ORDER BY tt.test_date DESC, tt.id DESC LIMIT 30
                    """
                ).fetchall()
            ]
            questions = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT q.*, s.name AS subject_name, c.title AS chapter_title
                    FROM study_questions q
                    LEFT JOIN study_subjects s ON s.id = q.subject_id
                    LEFT JOIN study_chapters c ON c.id = q.chapter_id
                    ORDER BY CASE q.status WHEN 'review' THEN 0 WHEN 'unseen' THEN 1 ELSE 2 END, q.id DESC LIMIT 50
                    """
                ).fetchall()
            ]
            reminders = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM study_reminders ORDER BY delivered ASC, remind_at ASC, id DESC LIMIT 40"
                ).fetchall()
            ]
            imports = [
                dict(r)
                for r in conn.execute("SELECT * FROM import_logs ORDER BY id DESC LIMIT 10").fetchall()
            ]

        all_chapters = [ch for s in subjects for ch in s["chapters"]]
        mastered_count = sum(1 for c in all_chapters if c["status"] in ("revised", "mastered"))
        total_chapters = len(all_chapters)
        today = local_today_iso()
        due_revisions = [
            ch
            for ch in all_chapters
            if ch["next_revision_date"] and ch["next_revision_date"] <= today
        ]
        return {
            "class_level": class_level,
            "subjects": subjects,
            "tasks": tasks,
            "tests": tests,
            "questions": questions,
            "reminders": reminders,
            "due_revisions": due_revisions,
            "imports": imports,
            "stats": {
                "total_chapters": total_chapters,
                "completed_chapters": mastered_count,
                "progress_percent": round((mastered_count / total_chapters) * 100) if total_chapters else 0,
                "open_tasks": sum(1 for t in tasks if not t["done"]),
                "done_tasks": sum(1 for t in tasks if t["done"]),
                "due_revisions": len(due_revisions),
                "tests_count": len(tests),
            },
        }

    def update_chapter(self, chapter_id: int, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        valid_statuses = ("not_started", "in_progress", "revised", "mastered")
        with self.connect() as conn:
            cur_row = conn.execute("SELECT * FROM study_chapters WHERE id = ?", (chapter_id,)).fetchone()
            if not cur_row:
                return None
            updates: Dict[str, Any] = {}
            if "status" in patch and patch["status"] in valid_statuses:
                updates["status"] = patch["status"]
            if "confidence" in patch:
                updates["confidence"] = max(0, min(100, int(patch["confidence"])))
            if "notes" in patch:
                updates["notes"] = str(patch["notes"])[:2000]
            if patch.get("mark_revised"):
                rev_count = int(cur_row["revision_count"]) + 1
                intervals = (1, 3, 7, 14, 30)
                days = intervals[min(rev_count - 1, len(intervals) - 1)]
                updates["revision_count"] = rev_count
                updates["last_studied_at"] = local_today_iso()
                updates["next_revision_date"] = (date.today() + timedelta(days=days)).isoformat()
                if cur_row["status"] == "not_started":
                    updates["status"] = "revised"
            if "next_revision_date" in patch:
                updates["next_revision_date"] = str(patch["next_revision_date"])[:20]
            if not updates:
                return dict(cur_row)
            cols = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE study_chapters SET {cols} WHERE id = ?",
                list(updates.values()) + [chapter_id],
            )
            row = conn.execute("SELECT * FROM study_chapters WHERE id = ?", (chapter_id,)).fetchone()
        return dict(row) if row else None

    def add_task(
        self,
        title: str,
        task_type: str = "study",
        due_date: str = "",
        due_time: str = "",
        duration_minutes: int = 25,
        priority: str = "medium",
        subject_id: Optional[int] = None,
        chapter_id: Optional[int] = None,
        notes: str = "",
    ) -> Dict[str, Any]:
        if task_type not in ("study", "revision", "practice", "reminder"):
            task_type = "study"
        if priority not in ("low", "medium", "high"):
            priority = "medium"
        ts = now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO study_tasks(subject_id, chapter_id, title, task_type, due_date, due_time, duration_minutes, priority, done, notes, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    subject_id,
                    chapter_id,
                    title.strip(),
                    task_type,
                    due_date.strip(),
                    due_time.strip(),
                    max(5, min(240, int(duration_minutes or 25))),
                    priority,
                    notes.strip(),
                    ts,
                ),
            )
            row = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def toggle_task(self, task_id: int, done: Optional[bool] = None) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return None
            new_done = (1 if done else 0) if done is not None else (0 if row["done"] else 1)
            completed_at = now_iso() if new_done else ""
            conn.execute(
                "UPDATE study_tasks SET done = ?, completed_at = ? WHERE id = ?",
                (new_done, completed_at, task_id),
            )
            updated = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(updated)

    def delete_task(self, task_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM study_tasks WHERE id = ?", (task_id,))
            return cur.rowcount > 0

    def add_test_record(
        self,
        title: str,
        score: float,
        max_score: float,
        test_date: str = "",
        subject_id: Optional[int] = None,
        chapter_id: Optional[int] = None,
        notes: str = "",
    ) -> Dict[str, Any]:
        ts = now_iso()
        tdate = test_date.strip() or local_today_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO study_tests(subject_id, chapter_id, title, score, max_score, test_date, notes, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (subject_id, chapter_id, title.strip(), float(score), max(1.0, float(max_score)), tdate, notes.strip(), ts),
            )
            row = conn.execute("SELECT * FROM study_tests WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def add_question(
        self,
        question: str,
        answer: str = "",
        subject_id: Optional[int] = None,
        chapter_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        ts = now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO study_questions(subject_id, chapter_id, question, answer, status, created_at)
                VALUES(?, ?, ?, ?, 'unseen', ?)
                """,
                (subject_id, chapter_id, question.strip(), answer.strip(), ts),
            )
            row = conn.execute("SELECT * FROM study_questions WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def update_question_status(self, question_id: int, status: str) -> Optional[Dict[str, Any]]:
        if status not in ("unseen", "review", "mastered"):
            return None
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE study_questions SET status = ?, last_practiced_at = ? WHERE id = ?",
                (status, now_iso(), question_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM study_questions WHERE id = ?", (question_id,)).fetchone()
        return dict(row) if row else None

    def add_reminder(self, title: str, remind_at: str, subject_id: Optional[int] = None) -> Dict[str, Any]:
        ts = now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO study_reminders(title, remind_at, subject_id, delivered, termux_notified, created_at)
                VALUES(?, ?, ?, 0, 0, ?)
                """,
                (title.strip(), remind_at.strip(), subject_id, ts),
            )
            row = conn.execute("SELECT * FROM study_reminders WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def delete_reminder(self, reminder_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM study_reminders WHERE id = ?", (reminder_id,))
            return cur.rowcount > 0

    def pop_due_reminders(self, now_local_str: str) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM study_reminders WHERE delivered = 0 AND remind_at != '' AND remind_at <= ?",
                (now_local_str,),
            ).fetchall()
            out = [dict(r) for r in rows]
            for r in out:
                conn.execute(
                    "UPDATE study_reminders SET delivered = 1 WHERE id = ?",
                    (r["id"],),
                )
        return out

    def mark_reminder_termux_notified(self, reminder_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE study_reminders SET termux_notified = 1 WHERE id = ?",
                (reminder_id,),
            )

    # ------------------------------------------------------------------ approvals & audit
    def create_approval(
        self, action: str, summary: str, consequence: str, payload: Dict[str, Any], ttl_seconds: int = 300
    ) -> Dict[str, Any]:
        aid = make_id("appr")
        now_dt = datetime.now(timezone.utc)
        exp_dt = now_dt + timedelta(seconds=ttl_seconds)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO pending_approvals(id, action, summary, consequence, payload_json, status, created_at, expires_at)
                VALUES(?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    aid,
                    action,
                    summary,
                    consequence,
                    json.dumps(payload, ensure_ascii=False),
                    now_dt.isoformat(timespec="seconds"),
                    exp_dt.isoformat(timespec="seconds"),
                ),
            )
        return {
            "id": aid,
            "action": action,
            "summary": summary,
            "consequence": consequence,
            "payload": payload,
            "status": "pending",
            "expires_at": exp_dt.isoformat(timespec="seconds"),
        }

    def consume_approval(self, approval_id: str, approve: bool) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM pending_approvals WHERE id = ?", (approval_id,)).fetchone()
            if not row or row["status"] != "pending":
                return None
            if row["expires_at"] < now_iso():
                conn.execute("UPDATE pending_approvals SET status = 'expired' WHERE id = ?", (approval_id,))
                return None
            new_status = "executed" if approve else "denied"
            conn.execute("UPDATE pending_approvals SET status = ? WHERE id = ?", (new_status, approval_id))
            d = dict(row)
            d["status"] = new_status
            d["payload"] = json.loads(d.pop("payload_json") or "{}")
            return d

    def log_audit(self, category: str, action: str, target: str, status: str, detail: str = "") -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs(category, action, target, status, detail, created_at)
                VALUES(?, ?, ?, ?, ?, ?)
                """,
                (category, action, target[:240], status, detail[:800], now_iso()),
            )

    def list_audit_logs(self, limit: int = 30) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (max(1, min(100, limit)),)
            ).fetchall()
        return [dict(r) for r in rows]

    def export_backup_json(self) -> str:
        """Export user study, projects, and chat history safely without any API keys or tokens."""
        with self.connect() as conn:
            payload = {
                "format": "kyros-v1-backup",
                "exported_at": now_iso(),
                "settings": self.get_all_settings(),
                "projects": [dict(r) for r in conn.execute("SELECT * FROM projects").fetchall()],
                "conversations": [dict(r) for r in conn.execute("SELECT * FROM conversations").fetchall()],
                "messages": [dict(r) for r in conn.execute("SELECT * FROM messages").fetchall()],
                "study_subjects": [dict(r) for r in conn.execute("SELECT * FROM study_subjects").fetchall()],
                "study_chapters": [dict(r) for r in conn.execute("SELECT * FROM study_chapters").fetchall()],
                "study_tasks": [dict(r) for r in conn.execute("SELECT * FROM study_tasks").fetchall()],
                "study_tests": [dict(r) for r in conn.execute("SELECT * FROM study_tests").fetchall()],
                "study_questions": [dict(r) for r in conn.execute("SELECT * FROM study_questions").fetchall()],
                "study_reminders": [dict(r) for r in conn.execute("SELECT * FROM study_reminders").fetchall()],
            }
        return json.dumps(payload, ensure_ascii=False, indent=2)
