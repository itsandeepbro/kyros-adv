"""Inbuilt Git Repo & YouTube / Viral Clipper Management Tools for KYROS."""

from __future__ import annotations

import re
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_REPO_ROOT = Path("/data/user/0/ai.antigem/files/home/kyros-v1")
FORBIDDEN_PATH_PARTS = ("projects", "kyros-liquid-glass", "kyros-neon-ui")
BLOCKED_FILE_RE = re.compile(
    r"(?:^|/)(?:\.env(?:\..*)?|secrets\.json|\.bridge_token|.*\.(?:db|sqlite|sqlite3|key|pem|p12))$",
    re.IGNORECASE,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run_git(args: List[str], repo_root: Path, timeout: float = 15.0) -> Dict[str, Any]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "stdout": (proc.stdout or "").strip(),
            "stderr": (proc.stderr or "").strip(),
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "exit_code": -1, "stdout": "", "stderr": f"git {' '.join(args)} timed out."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "exit_code": -1, "stdout": "", "stderr": str(exc)}


def _validate_repo_root(repo_path: Optional[Path] = None) -> Path:
    root = (repo_path or DEFAULT_REPO_ROOT).resolve()
    low = str(root).lower()
    for bad in FORBIDDEN_PATH_PARTS:
        if f"/{bad}" in low:
            raise ValueError(f"Access to forbidden directory '{bad}' is blocked.")
    if not (root / ".git").exists():
        raise ValueError(f"Not a Git repository: {root}")
    return root


def is_safe_git_path(rel_path: str) -> bool:
    clean = str(rel_path or "").strip().strip('"')
    if not clean or ".." in Path(clean).parts:
        return False
    low = clean.lower()
    for bad in FORBIDDEN_PATH_PARTS:
        if low.startswith(f"{bad}/") or f"/{bad}/" in low:
            return False
    if BLOCKED_FILE_RE.search(clean):
        return False
    return True


def get_repo_status(repo_path: Optional[Path] = None) -> Dict[str, Any]:
    """Return current branch, short status, recent commits, and safe/blocked file breakdown."""
    try:
        root = _validate_repo_root(repo_path)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    br = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], root)
    st = _run_git(["status", "--short", "--branch"], root)
    porcelain = _run_git(["status", "--porcelain"], root)
    log = _run_git(["log", "-n6", "--oneline"], root)

    safe_files: List[str] = []
    blocked_files: List[str] = []
    for line in (porcelain.get("stdout") or "").splitlines():
        if len(line) < 4:
            continue
        rel = line[3:].split(" -> ")[-1].strip()
        if is_safe_git_path(rel):
            safe_files.append(rel)
        else:
            blocked_files.append(rel)

    return {
        "ok": st["ok"],
        "repo": str(root),
        "branch": br.get("stdout") or "unknown",
        "status": st.get("stdout") or "",
        "recent_commits": (log.get("stdout") or "").splitlines(),
        "safe_changed_files": safe_files,
        "blocked_files": blocked_files,
    }


def commit_and_push_repo(
    message: str = "",
    remotes: Optional[List[str]] = None,
    push: bool = False,
    repo_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Stage safe files (never .env/.db/tokens), commit, and optionally push to origin/adv."""
    try:
        root = _validate_repo_root(repo_path)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    st = get_repo_status(root)
    if not st.get("ok"):
        return st

    safe_files = st.get("safe_changed_files") or []
    blocked_files = st.get("blocked_files") or []
    committed = False
    commit_out = ""

    if safe_files:
        add_res = _run_git(["add", "--", *safe_files], root)
        if not add_res["ok"]:
            return {"ok": False, "error": add_res.get("stderr") or "git add failed", "blocked_files": blocked_files}
        commit_msg = (message or "").strip() or f"KYROS auto-sync ({datetime.now().strftime('%Y-%m-%d %H:%M')})"
        c_res = _run_git(["commit", "-m", commit_msg], root)
        if c_res["ok"]:
            committed = True
            commit_out = c_res.get("stdout") or commit_msg
        elif "nothing to commit" not in (c_res.get("stdout", "") + c_res.get("stderr", "")).lower():
            return {"ok": False, "error": c_res.get("stderr") or c_res.get("stdout") or "git commit failed"}

    push_results: Dict[str, Any] = {}
    if push:
        allowed_remotes = {"origin", "adv"}
        target_remotes = [r for r in (remotes or ["origin", "adv"]) if r in allowed_remotes]
        branch = st.get("branch") or "main"
        for rem in target_remotes:
            p_res = _run_git(["push", rem, branch], root, timeout=25.0)
            push_results[rem] = {
                "ok": p_res["ok"],
                "detail": p_res.get("stdout") or p_res.get("stderr") or "pushed",
            }

    all_push_ok = all(v.get("ok") for v in push_results.values()) if push_results else True
    return {
        "ok": all_push_ok,
        "branch": st.get("branch"),
        "committed": committed,
        "commit_detail": commit_out or ("No safe changes to commit." if not safe_files else ""),
        "staged_files": safe_files,
        "blocked_files": blocked_files,
        "push_results": push_results,
    }


# ---------------------------------------------------------------------------
# YouTube & Viral Clipper Management (SQLite-backed)
# ---------------------------------------------------------------------------

def _ensure_yt_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS yt_channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            handle TEXT NOT NULL DEFAULT '',
            niche TEXT NOT NULL DEFAULT '',
            subscribers INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS yt_videos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_name TEXT NOT NULL,
            title TEXT NOT NULL,
            views INTEGER NOT NULL DEFAULT 0,
            impressions INTEGER NOT NULL DEFAULT 0,
            ctr_percent REAL NOT NULL DEFAULT 0.0,
            avg_retention_percent REAL NOT NULL DEFAULT 0.0,
            duration_sec INTEGER NOT NULL DEFAULT 60,
            notes TEXT NOT NULL DEFAULT '',
            logged_at TEXT NOT NULL
        );
        """
    )


def yt_upsert_channel(
    db_path: Path,
    name: str,
    handle: str = "",
    niche: str = "",
    subscribers: int = 0,
) -> Dict[str, Any]:
    clean = str(name or "").strip()
    if not clean:
        return {"ok": False, "error": "Channel name is required."}
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        _ensure_yt_tables(conn)
        conn.execute(
            """
            INSERT INTO yt_channels(name, handle, niche, subscribers, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                handle = CASE WHEN excluded.handle != '' THEN excluded.handle ELSE yt_channels.handle END,
                niche = CASE WHEN excluded.niche != '' THEN excluded.niche ELSE yt_channels.niche END,
                subscribers = CASE WHEN excluded.subscribers > 0 THEN excluded.subscribers ELSE yt_channels.subscribers END,
                updated_at = excluded.updated_at
            """,
            (clean, handle.strip(), niche.strip(), max(0, int(subscribers)), _utc_now()),
        )
        row = conn.execute("SELECT * FROM yt_channels WHERE name = ?", (clean,)).fetchone()
    return {"ok": True, "channel": dict(row)}


def yt_log_video(
    db_path: Path,
    channel_name: str,
    title: str,
    views: int = 0,
    impressions: int = 0,
    ctr_percent: float = 0.0,
    avg_retention_percent: float = 0.0,
    duration_sec: int = 60,
    notes: str = "",
) -> Dict[str, Any]:
    ch = str(channel_name or "").strip() or "Main Channel"
    ttl = str(title or "").strip()
    if not ttl:
        return {"ok": False, "error": "Video title is required."}
    yt_upsert_channel(db_path, ch)
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        _ensure_yt_tables(conn)
        cur = conn.execute(
            """
            INSERT INTO yt_videos(channel_name, title, views, impressions, ctr_percent, avg_retention_percent, duration_sec, notes, logged_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ch,
                ttl,
                max(0, int(views)),
                max(0, int(impressions)),
                max(0.0, float(ctr_percent)),
                max(0.0, float(avg_retention_percent)),
                max(1, int(duration_sec)),
                notes.strip(),
                _utc_now(),
            ),
        )
        row = conn.execute("SELECT * FROM yt_videos WHERE id = ?", (cur.lastrowid,)).fetchone()
    return {"ok": True, "video": dict(row)}


def yt_list_stats(db_path: Path) -> Dict[str, Any]:
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        _ensure_yt_tables(conn)
        channels = [dict(r) for r in conn.execute("SELECT * FROM yt_channels ORDER BY updated_at DESC").fetchall()]
        videos = [dict(r) for r in conn.execute("SELECT * FROM yt_videos ORDER BY id DESC LIMIT 20").fetchall()]
    total_views = sum(v.get("views", 0) for v in videos)
    return {"ok": True, "channels": channels, "videos": videos, "total_logged_views": total_views}


def yt_diagnose_stall(db_path: Path, channel_name: str = "") -> Dict[str, Any]:
    """Diagnose why YouTube views stopped ('kyu views ruka') using logged CTR, retention, and impressions."""
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        _ensure_yt_tables(conn)
        if channel_name.strip():
            rows = conn.execute(
                "SELECT * FROM yt_videos WHERE lower(channel_name) = lower(?) ORDER BY id DESC LIMIT 10",
                (channel_name.strip(),),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM yt_videos ORDER BY id DESC LIMIT 10").fetchall()
    videos = [dict(r) for r in rows]

    if not videos:
        return {
            "ok": True,
            "videos_analyzed": 0,
            "reasons": [
                "No video metrics logged yet in KYROS DB.",
                "Common stall triggers: (1) Shorts swipe-away in first 2s (retention < 65%), (2) Long-form CTR < 4.5% (weak thumbnail/title), (3) Sudden topic/audience mismatch or irregular upload gap.",
            ],
            "actions": [
                "Log a video's views, CTR%, and retention% (e.g. 'log yt video Title | views 450 | ctr 3.2 | retention 38') for exact diagnosis.",
                "Test a stronger 2-second visual hook + tighter first 15s cut.",
            ],
        }

    avg_ctr = sum(v["ctr_percent"] for v in videos) / len(videos)
    avg_ret = sum(v["avg_retention_percent"] for v in videos) / len(videos)
    avg_imp = sum(v["impressions"] for v in videos) / len(videos)
    avg_views = sum(v["views"] for v in videos) / len(videos)
    is_shorts_heavy = sum(1 for v in videos if v["duration_sec"] <= 65) >= (len(videos) / 2)

    reasons: List[str] = []
    actions: List[str] = []

    if avg_ctr > 0 and avg_ctr < 4.5:
        reasons.append(f"Low CTR ({avg_ctr:.1f}% < 4.5%): thumbnail/title isn't winning the browse click.")
        actions.append("Swap to a high-contrast thumbnail + curiosity-gap title (3-6 words max on thumbnail).")
    if is_shorts_heavy and avg_ret > 0 and avg_ret < 70.0:
        reasons.append(f"Shorts Retention Drop ({avg_ret:.1f}% < 70%): viewers are swiping away in the first 3 seconds.")
        actions.append("Cut dead intro air, add kinetic captions in frame 1, and loop the ending back to the hook.")
    elif not is_shorts_heavy and avg_ret > 0 and avg_ret < 42.0:
        reasons.append(f"Long-Form Retention Drop ({avg_ret:.1f}% < 42%): pacing dips after the hook.")
        actions.append("Add pattern interrupts every 12-18s and deliver the core payoff earlier.")
    if avg_imp > 0 and avg_imp < 500:
        reasons.append(f"Low Impressions ({avg_imp:.0f} avg): algorithm test batch stayed small.")
        actions.append("Focus on one tight niche topic for 3-5 consecutive uploads so YT maps your seed audience.")
    if not reasons:
        reasons.append(f"Metrics look healthy (CTR {avg_ctr:.1f}%, Retention {avg_ret:.1f}%, Avg views {avg_views:.0f}). Stall is likely seasonal or topic-ceiling.")
        actions.append("Double down on the highest-retention angle from your top clip and post a follow-up Part 2.")

    return {
        "ok": True,
        "videos_analyzed": len(videos),
        "avg_ctr_percent": round(avg_ctr, 2),
        "avg_retention_percent": round(avg_ret, 2),
        "avg_views": round(avg_views, 1),
        "reasons": reasons,
        "actions": actions,
    }


def yt_generate_viral_clips(
    topic_or_source: str,
    source_file: str = "input.mp4",
    start: str = "00:00:15",
    end: str = "00:00:45",
) -> Dict[str, Any]:
    """Generate viral clip hooks and ready-to-run vertical 9:16 FFmpeg commands."""
    topic = str(topic_or_source or "").strip() or "your topic"
    hooks = [
        f"Stop scrolling — 90% of people get {topic} completely wrong (here's the fix in 15s).",
        f"Nobody talks about this hidden trick behind {topic}...",
        f"I tested {topic} so you don't have to — watch what happened at the end.",
    ]
    safe_in = re.sub(r"[^A-Za-z0-9_./-]", "_", source_file.strip() or "input.mp4")
    ffmpeg_cmd = (
        f'ffmpeg -ss {start} -to {end} -i "{safe_in}" '
        f'-vf "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,eq=contrast=1.05:saturation=1.08" '
        f'-af "loudnorm=I=-14:TP=-1.5:LRA=11" -c:v libx264 -preset fast -crf 21 -c:a aac -b:a 128k clip_9x16.mp4'
    )
    return {
        "ok": True,
        "topic": topic,
        "hooks": hooks,
        "ffmpeg_vertical_clip_cmd": ffmpeg_cmd,
        "pacing_checklist": [
            "0-2s: Visual pattern interrupt + bold 3-word caption",
            "2-18s: Fast cuts every 2-3s, zero filler breaths",
            "18-30s: Payoff + seamless loop into frame 1",
        ],
    }
