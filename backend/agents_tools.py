"""Fresh KYROS V1 Agent & Tool Registry + safe deterministic intent routing."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import SecretStore
from .database import KyrosDatabase
from .gemini_client import stream_gemini_chat
from .termux_bridge import (
    execute_allowlisted_command,
    get_device_telemetry,
    inspect_command_plan,
    probe_termux_api,
    run_termux_api,
    termux_api_requires_approval,
)

BLOCKED_SHELL_RE = re.compile(
    r"(\brm\s+-rf\b|\bsudo\b|\bsu\b|\bmkfs\b|\bdd\s+if=|\bchmod\s+777\b|"
    r"\bsh\s+-c\b|\bbash\s+-c\b|\bcurl\s+.*\|\s*(sh|bash)\b|"
    r"(\.env|\.ssh|id_rsa|secrets\.json|\.bridge_token))",
    re.IGNORECASE,
)


def get_tools_catalog(secrets: SecretStore) -> List[Dict[str, Any]]:
    """Return every tool with real availability grounded in current Termux/API state."""
    has_gemini = bool(secrets.get_key("gemini_api_key"))
    tapi = probe_termux_api()
    return [
        {
            "id": "device_telemetry",
            "name": "Device Telemetry",
            "category": "Termux System",
            "agent_ids": ["maya", "termux"],
            "risk": "low",
            "requires_approval": False,
            "available": True,
            "status_text": "Available",
            "description": "Read live RAM, internal storage, device model, Android version, and battery.",
            "params_hint": {},
        },
        {
            "id": "termux_battery",
            "name": "Termux:API Battery",
            "category": "Termux:API",
            "agent_ids": ["termux"],
            "risk": "low",
            "requires_approval": False,
            "available": tapi["battery"]["installed"],
            "status_text": "Binary ready" if tapi["battery"]["installed"] else "Install termux-api",
            "description": "Query live battery percentage, temperature, and charging status via Termux:API.",
            "params_hint": {},
        },
        {
            "id": "termux_notify",
            "name": "Termux Notification",
            "category": "Termux:API",
            "agent_ids": ["termux", "study"],
            "risk": "low",
            "requires_approval": False,
            "available": tapi["notify"]["installed"],
            "status_text": "Binary ready" if tapi["notify"]["installed"] else "Install termux-api",
            "description": "Post a local Android notification via termux-notification.",
            "params_hint": {"title": "KYROS Check", "content": "Test notification from Termux"},
        },
        {
            "id": "termux_clipboard_get",
            "name": "Read Clipboard",
            "category": "Termux:API",
            "agent_ids": ["termux", "maya"],
            "risk": "low",
            "requires_approval": False,
            "available": tapi["clipboard_get"]["installed"],
            "status_text": "Binary ready" if tapi["clipboard_get"]["installed"] else "Install termux-api",
            "description": "Read current Android clipboard text via termux-clipboard-get.",
            "params_hint": {},
        },
        {
            "id": "termux_tts",
            "name": "Termux TTS Speak",
            "category": "Termux:API",
            "agent_ids": ["termux", "maya"],
            "risk": "low",
            "requires_approval": False,
            "available": tapi["tts_speak"]["installed"],
            "status_text": "Binary ready" if tapi["tts_speak"]["installed"] else "Install termux-api",
            "description": "Speak text aloud on phone via termux-tts-speak.",
            "params_hint": {"text": "KYROS systems online in Termux."},
        },
        {
            "id": "workspace_ls",
            "name": "List Workspace Files",
            "category": "Termux Files & Git",
            "agent_ids": ["termux"],
            "risk": "low",
            "requires_approval": False,
            "available": True,
            "status_text": "Available",
            "description": "Inspect files inside approved KYROS workspace directories.",
            "params_hint": {"path": "."},
        },
        {
            "id": "git_status",
            "name": "Git Status",
            "category": "Termux Files & Git",
            "agent_ids": ["termux"],
            "risk": "low",
            "requires_approval": False,
            "available": True,
            "status_text": "Available",
            "description": "Run `git status --short --branch` in an approved project directory.",
            "params_hint": {"path": "."},
        },
        {
            "id": "git_log",
            "name": "Git Recent Commits",
            "category": "Termux Files & Git",
            "agent_ids": ["termux"],
            "risk": "low",
            "requires_approval": False,
            "available": True,
            "status_text": "Available",
            "description": "Show recent commits inside an approved project repository.",
            "params_hint": {"path": ".", "limit": 6},
        },
        {
            "id": "study_summary",
            "name": "Study Progress Snapshot",
            "category": "Study Command Center",
            "agent_ids": ["study", "maya"],
            "risk": "low",
            "requires_approval": False,
            "available": True,
            "status_text": "Available",
            "description": "Summarize chapters mastered, open tasks, due revisions, and test scores.",
            "params_hint": {},
        },
        {
            "id": "gemini_research",
            "name": "Gemini Web Research",
            "category": "AI Research",
            "agent_ids": ["research", "maya"],
            "risk": "low",
            "requires_approval": False,
            "available": has_gemini,
            "status_text": "Ready" if has_gemini else "Gemini API key missing",
            "description": "Run a grounded Gemini Google Search query returning verified source links.",
            "params_hint": {"query": "CBSE Class 10 2026-27 exam pattern updates"},
        },
        {
            "id": "run_tests",
            "name": "Run Workspace Unit Tests",
            "category": "Termux Files & Git",
            "agent_ids": ["termux"],
            "risk": "high",
            "requires_approval": True,
            "available": True,
            "status_text": "Requires Approval",
            "description": "Run `python3 -m unittest discover -s tests` inside the approved workspace.",
            "params_hint": {"path": "."},
        },
        {
            "id": "delete_file",
            "name": "Delete Workspace File",
            "category": "Termux Files & Git",
            "agent_ids": ["termux"],
            "risk": "high",
            "requires_approval": True,
            "available": True,
            "status_text": "Requires Approval",
            "description": "Permanently delete a single workspace file after explicit confirmation.",
            "params_hint": {"path": ""},
        },
    ]


def get_agents_catalog(secrets: SecretStore) -> List[Dict[str, Any]]:
    """Return fresh KYROS V1 agents with truthful live availability and assigned tools."""
    has_gemini = bool(secrets.get_key("gemini_api_key"))
    tools = get_tools_catalog(secrets)

    def tools_for(agent_id: str) -> List[Dict[str, Any]]:
        return [t for t in tools if agent_id in t["agent_ids"]]

    return [
        {
            "id": "maya",
            "badge": "M",
            "name": "MAYA",
            "role": "Everyday Companion",
            "description": "Conversational assistant powered by Gemini streaming, conversation memory, and safe read-only helpers.",
            "available": has_gemini,
            "status_text": "Ready" if has_gemini else "Needs Gemini API Key",
            "tools": tools_for("maya"),
        },
        {
            "id": "research",
            "badge": "R",
            "name": "RESEARCH",
            "role": "Gemini Web Grounding",
            "description": "Uses Gemini Google Search grounding to gather verifiable sources and separate facts from synthesis.",
            "available": has_gemini,
            "status_text": "Ready" if has_gemini else "Needs Gemini API Key",
            "tools": tools_for("research"),
        },
        {
            "id": "study",
            "badge": "S",
            "name": "STUDY",
            "role": "CBSE Study Coach",
            "description": "Tracks subjects, chapters, tasks, revisions, tests, and reminders from your local SQLite database.",
            "available": True,
            "status_text": "Ready (Local SQLite)",
            "tools": tools_for("study"),
        },
        {
            "id": "termux",
            "badge": "T",
            "name": "TERMUX",
            "role": "Device & Workspace Ops",
            "description": "Executes allowlisted Termux commands, Termux:API actions, and Git/file inspection inside approved paths.",
            "available": True,
            "status_text": "Ready (Local Termux)",
            "tools": tools_for("termux"),
        },
    ]


def invoke_tool(
    tool_id: str,
    params: Dict[str, Any],
    db: KyrosDatabase,
    secrets: SecretStore,
    roots: List[Path],
    approval_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute a registered tool or return an approval request when destructive/mutating."""
    if tool_id == "device_telemetry":
        return {"ok": True, "tool": tool_id, "output": get_device_telemetry(roots[0] if roots else None)}

    if tool_id == "study_summary":
        settings = db.get_all_settings()
        overview = db.get_study_overview(str(settings.get("study_class") or "10"))
        return {"ok": True, "tool": tool_id, "output": {"stats": overview["stats"], "due_revisions": overview["due_revisions"][:10]}}

    if tool_id in ("termux_battery", "termux_notify", "termux_clipboard_get", "termux_tts", "termux_info", "termux_toast", "termux_clipboard_set", "termux_brightness", "termux_volume"):
        action_map = {
            "termux_battery": "battery",
            "termux_notify": "notify",
            "termux_clipboard_get": "clipboard_get",
            "termux_clipboard_set": "clipboard_set",
            "termux_tts": "tts_speak",
            "termux_info": "info",
            "termux_toast": "toast",
            "termux_brightness": "brightness",
            "termux_volume": "volume",
        }
        api_action = action_map[tool_id]
        needs_appr = termux_api_requires_approval(api_action)
        if needs_appr and not approval_id:
            summary, consequence = needs_appr
            appr = db.create_approval("termux_api", summary, consequence, {"action": api_action, "params": params})
            return {"ok": False, "requires_approval": True, "approval": appr}
        if approval_id:
            consumed = db.consume_approval(approval_id, approve=True)
            if not consumed:
                return {"ok": False, "error": "Invalid or expired approval token."}
        res = run_termux_api(api_action, params)
        db.log_audit("termux_api", api_action, str(params)[:120], "ok" if res.get("ok") else "error", res.get("stderr", ""))
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("stderr") if not res.get("ok") else ""}

    cmd_map = {
        "workspace_ls": "ls_dir",
        "git_status": "git_status",
        "git_log": "git_log",
        "git_diff_stat": "git_diff_stat",
        "git_branch": "git_branch",
        "read_file": "read_file",
        "write_file": "write_file",
        "delete_file": "delete_file",
        "run_tests": "run_tests",
        "pwd": "pwd",
        "disk_usage": "disk_usage",
        "system_info": "system_info",
    }
    if tool_id in cmd_map:
        cmd_action = cmd_map[tool_id]
        try:
            plan = inspect_command_plan(cmd_action, params, roots)
        except (PermissionError, FileNotFoundError, ValueError) as exc:
            return {"ok": False, "tool": tool_id, "error": str(exc)}

        if plan["requires_approval"] and not approval_id:
            appr = db.create_approval(
                cmd_action,
                plan["summary"],
                plan["consequence"],
                {"tool_id": tool_id, "action": cmd_action, "params": params},
            )
            return {"ok": False, "requires_approval": True, "approval": appr}

        if approval_id:
            consumed = db.consume_approval(approval_id, approve=True)
            if not consumed:
                return {"ok": False, "tool": tool_id, "error": "Invalid or expired approval token."}

        res = execute_allowlisted_command(cmd_action, params, roots)
        db.log_audit("command", cmd_action, plan["resolved_path"], "ok" if res.get("ok") else "error", res.get("stderr", ""))
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("stderr") if not res.get("ok") else ""}

    if tool_id == "gemini_research":
        query = str(params.get("query") or "").strip()
        if not query:
            return {"ok": False, "tool": tool_id, "error": "Research query is required."}
        key = secrets.get_key("gemini_api_key")
        final_ev: Dict[str, Any] = {}
        for ev in stream_gemini_chat(key, "gemini-2.5-flash", [{"role": "user", "content": query}], research=True):
            if ev["type"] == "error":
                return {"ok": False, "tool": tool_id, "error": ev["error"]}
            if ev["type"] == "done":
                final_ev = ev
        return {"ok": True, "tool": tool_id, "output": final_ev}

    return {"ok": False, "tool": tool_id, "error": f"Unknown tool: {tool_id}"}


def classify_chat_command(raw_text: str) -> Optional[Dict[str, Any]]:
    """Intercept explicit Termux / destructive / local study commands deterministically."""
    text = raw_text.strip()
    lower = text.lower()

    if BLOCKED_SHELL_RE.search(text):
        return {
            "type": "blocked",
            "message": "Blocked by KYROS safety rules: unrestricted shell execution, destructive flags (`rm -rf`, `sudo`), and credential/secret file access are never allowed.",
        }

    if re.match(r"^(?:device\s+(?:info|stats|status)|check\s+(?:ram|storage|memory)|termux\s+status)$", lower):
        return {"type": "tool", "tool_id": "device_telemetry", "params": {}}

    if re.match(r"^(?:battery|check\s+battery|termux\s+battery)$", lower):
        return {"type": "tool", "tool_id": "termux_battery", "params": {}}

    if re.match(r"^(?:git\s+status|repo\s+status)$", lower):
        return {"type": "tool", "tool_id": "git_status", "params": {"path": "."}}

    if re.match(r"^(?:git\s+log|recent\s+commits)$", lower):
        return {"type": "tool", "tool_id": "git_log", "params": {"path": ".", "limit": 6}}

    if re.match(r"^(?:ls|list\s+files|workspace\s+files)$", lower):
        return {"type": "tool", "tool_id": "workspace_ls", "params": {"path": "."}}

    if re.match(r"^(?:study\s+(?:progress|summary|status)|how\s+is\s+my\s+study)$", lower):
        return {"type": "tool", "tool_id": "study_summary", "params": {}}

    m_del = re.match(r"^(?:delete|remove)\s+(?:file\s+)?([^\s]+)$", text, re.IGNORECASE)
    if m_del:
        return {"type": "tool", "tool_id": "delete_file", "params": {"path": m_del.group(1)}}

    m_read = re.match(r"^(?:read|show|cat)\s+(?:file\s+)?([^\s]+)$", text, re.IGNORECASE)
    if m_read:
        return {"type": "tool", "tool_id": "read_file", "params": {"path": m_read.group(1)}}

    if re.match(r"^(?:/tests|run\s+tests)$", lower):
        return {"type": "tool", "tool_id": "run_tests", "params": {"path": "."}}

    return None
