"""Fresh KYROS V1 Agent & Tool Registry + safe deterministic Needle 3 / Artemis / MCP routing."""

from __future__ import annotations

import json
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

from .automation import (
    artemis_execute_in_app_query,
    artemis_open_app,
    artemis_open_multiple_apps,
    artemis_torch,
    build_in_app_intent_plan,
    get_text_hierarchy_status,
    list_installed_packages,
    needle3_route_command,
    parse_multi_app_open,
    split_multitask_clauses,
)
from .config import SecretStore
from .database import KyrosDatabase
from .mcp_client import mcp_call_tool
from .multi_agent import run_multi_agent_work
from .providers import has_any_ready_provider
from .repo_yt_tools import (
    commit_and_push_repo,
    get_repo_status,
    yt_clear_data,
    yt_diagnose_stall,
    yt_fetch_public_channel,
    yt_generate_viral_clips,
    yt_list_stats,
    yt_log_video,
    yt_upsert_channel,
)
from .termux_bridge import (
    execute_allowlisted_command,
    get_device_telemetry,
    inspect_command_plan,
    probe_termux_api,
    run_termux_api,
    termux_api_requires_approval,
)
from .device_tools import make_phone_call, save_contact, search_contacts
from .web_search import run_web_search

BLOCKED_SHELL_RE = re.compile(
    r"(\brm\s+-rf\b|\bsudo\b|\bsu\b|\bmkfs\b|\bdd\s+if=|\bchmod\s+777\b|"
    r"\bsh\s+-c\b|\bbash\s+-c\b|\bcurl\s+.*\|\s*(sh|bash)\b|"
    r"(\.env|\.ssh|id_rsa|secrets\.json|\.bridge_token))",
    re.IGNORECASE,
)


def get_tools_catalog(secrets: SecretStore, db: Optional[KyrosDatabase] = None) -> List[Dict[str, Any]]:
    """Return every built-in, Needle 3, Artemis, Termux, Web Search, and connected MCP tool with real availability."""
    tapi = probe_termux_api()
    has_am_or_pkg = bool(shutil.which("cmd") or shutil.which("pm"))
    ai_ready = has_any_ready_provider(db, secrets) if db else bool(secrets.get_key("gemini_api_key"))

    tools: List[Dict[str, Any]] = [
        {
            "id": "device_telemetry",
            "name": "Device Telemetry",
            "category": "Termux System",
            "agent_ids": ["maya", "termux", "needle3"],
            "risk": "low",
            "requires_approval": False,
            "available": True,
            "status_text": "Available",
            "description": "Read live RAM, internal storage, device model, Android version, and battery.",
            "params_hint": {},
        },
        {
            "id": "web_search",
            "name": "Web Search",
            "category": "Web Research",
            "agent_ids": ["research", "maya"],
            "risk": "low",
            "requires_approval": False,
            "available": True,
            "status_text": "Available (Online)",
            "description": "Search the web via DuckDuckGo/Wikipedia or configured SearXNG/Brave/Tavily/Serper.",
            "params_hint": {"query": "CBSE Class 10 2026-27 sample paper updates"},
        },
        {
            "id": "artemis_open_app",
            "name": "Artemis Open App (Offline)",
            "category": "Artemis Offline",
            "agent_ids": ["artemis", "needle3"],
            "risk": "low",
            "requires_approval": False,
            "available": has_am_or_pkg,
            "status_text": "Offline Ready" if has_am_or_pkg else "Android am/cmd unavailable",
            "description": "Launch any installed Android app offline via non-privileged ActivityManager.",
            "params_hint": {"app": "Settings"},
        },
        {
            "id": "artemis_in_app_query",
            "name": "Artemis In-App Query (Offline)",
            "category": "Artemis Offline",
            "agent_ids": ["artemis", "needle3"],
            "risk": "low",
            "requires_approval": False,
            "available": bool(shutil.which("am") or tapi["open_url"]["installed"]),
            "status_text": "Offline Ready" if (shutil.which("am") or tapi["open_url"]["installed"]) else "Intent dispatcher unavailable",
            "description": "Open deep-link searches inside YouTube, Maps, Spotify, Chrome, or Settings panels offline.",
            "params_hint": {"app": "YouTube", "query": "CBSE Class 10 Physics"},
        },
        {
            "id": "artemis_installed_apps",
            "name": "Artemis Installed Apps",
            "category": "Artemis Offline",
            "agent_ids": ["artemis", "needle3"],
            "risk": "low",
            "requires_approval": False,
            "available": has_am_or_pkg,
            "status_text": "Offline Ready" if has_am_or_pkg else "Package manager unavailable",
            "description": "List installed Android package identifiers offline without root or ADB.",
            "params_hint": {"user_only": True, "filter": ""},
        },
        {
            "id": "artemis_text_hierarchy",
            "name": "Text Hierarchy Status",
            "category": "Artemis Offline",
            "agent_ids": ["artemis", "needle3"],
            "risk": "low",
            "requires_approval": False,
            "available": True,
            "status_text": "Awaits Phase 7 APK",
            "description": "Inspect Text Hierarchy availability, Phase 7 Accessibility contract, and Termux notifications.",
            "params_hint": {},
        },
        {
            "id": "artemis_notifications",
            "name": "Active Notifications",
            "category": "Termux:API",
            "agent_ids": ["artemis", "termux"],
            "risk": "low",
            "requires_approval": False,
            "available": tapi["notification_list"]["installed"],
            "status_text": "Binary ready" if tapi["notification_list"]["installed"] else "Install termux-api",
            "description": "Read active notification titles & text via Termux:API.",
            "params_hint": {},
        },
        {
            "id": "artemis_torch",
            "name": "Flashlight (Torch)",
            "category": "Artemis Offline",
            "agent_ids": ["artemis", "termux"],
            "risk": "low",
            "requires_approval": False,
            "available": tapi["torch"]["installed"],
            "status_text": "Binary ready" if tapi["torch"]["installed"] else "Install termux-api",
            "description": "Turn device flashlight on or off offline via Termux:API.",
            "params_hint": {"enabled": True},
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
            "description": "Speak text aloud offline via termux-tts-speak.",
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
            "agent_ids": ["study", "maya", "needle3"],
            "risk": "low",
            "requires_approval": False,
            "available": True,
            "status_text": "Available",
            "description": "Summarize chapters mastered, open tasks, due revisions, and test scores.",
            "params_hint": {},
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

    # Attach synced tools from custom MCP servers
    if db is not None:
        for srv in db.list_mcp_servers():
            if not srv.get("enabled"):
                continue
            for mt in srv.get("tools") or []:
                mname = str(mt.get("name") or "")
                if not mname:
                    continue
                schema_props = ((mt.get("inputSchema") or {}).get("properties") or {})
                sample_params = {k: "" for k in list(schema_props.keys())[:6]}
                tools.append({
                    "id": f"mcp:{srv['id']}:{mname}",
                    "name": f"{mname}",
                    "category": f"MCP · {srv['name']}",
                    "agent_ids": ["maya", "mcp"],
                    "risk": "medium",
                    "requires_approval": False,
                    "available": srv.get("last_status") == "connected",
                    "status_text": f"MCP ({srv['transport']})",
                    "description": mt.get("description") or f"Custom tool from MCP server '{srv['name']}'.",
                    "params_hint": sample_params,
                    "mcp_server_id": srv["id"],
                    "mcp_tool_name": mname,
                    "input_schema": mt.get("inputSchema") or {},
                })

    # Keep AI ready reference non-unused for clean linting
    _ = ai_ready
    return tools


def get_agents_catalog(secrets: SecretStore, db: Optional[KyrosDatabase] = None) -> List[Dict[str, Any]]:
    """Return fresh KYROS V1 agents (MAYA, RESEARCH, NEEDLE 3, ARTEMIS, STUDY, TERMUX, MCP)."""
    ai_ready = has_any_ready_provider(db, secrets) if db else bool(secrets.get_key("gemini_api_key"))
    tools = get_tools_catalog(secrets, db=db)
    mcp_servers = db.list_mcp_servers() if db else []
    mcp_ready = any(s.get("enabled") and s.get("last_status") == "connected" for s in mcp_servers)

    def tools_for(agent_id: str) -> List[Dict[str, Any]]:
        return [t for t in tools if agent_id in t["agent_ids"]]

    agents = [
        {
            "id": "maya",
            "badge": "M",
            "name": "MAYA",
            "role": "Everyday Companion",
            "description": "Multi-provider streaming assistant supporting Gemini, OpenAI, Claude, Groq, OpenRouter, Ollama & custom APIs.",
            "available": ai_ready,
            "status_text": "Ready" if ai_ready else "Configure Provider / API Key",
            "tools": tools_for("maya"),
            "is_custom": False,
        },
        {
            "id": "swarm",
            "badge": "SW",
            "name": "MULTI-AGENT TEAM",
            "role": "Parallel Agent Swarm",
            "description": "Runs Planner, Builder, Reviewer, and your custom working agents concurrently on complex tasks.",
            "available": ai_ready,
            "status_text": "Multi-Agent Ready" if ai_ready else "Configure AI Provider",
            "tools": tools_for("maya"),
            "is_custom": False,
        },
        {
            "id": "research",
            "badge": "R",
            "name": "RESEARCH",
            "role": "Web Search & Grounding",
            "description": "Combines Gemini Google Search grounding and DuckDuckGo/Wikipedia/SearXNG/Brave search with verified links.",
            "available": ai_ready,
            "status_text": "Ready" if ai_ready else "Configure AI Provider",
            "tools": tools_for("research"),
            "is_custom": False,
        },
        {
            "id": "needle3",
            "badge": "N3",
            "name": "NEEDLE 3",
            "role": "Offline Intent & Plans",
            "description": "Fast zero-network precision router turning spoken or typed instructions into app launches & Termux tasks.",
            "available": True,
            "status_text": "Offline Ready",
            "tools": tools_for("needle3"),
            "is_custom": False,
        },
        {
            "id": "artemis",
            "badge": "A",
            "name": "ARTEMIS",
            "role": "Offline App & UI Ops",
            "description": "Opens single or multiple installed apps offline, runs in-app deep-link queries, and tracks Text Hierarchy.",
            "available": True,
            "status_text": "Offline Ready",
            "tools": tools_for("artemis"),
            "is_custom": False,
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
            "is_custom": False,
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
            "is_custom": False,
        },
        {
            "id": "mcp",
            "badge": "MC",
            "name": "MCP HUB",
            "role": "Custom MCP Tools",
            "description": "Connects external tools over HTTP, SSE, and Raw JSON-RPC / Stdio MCP servers.",
            "available": mcp_ready,
            "status_text": f"{len(tools_for('mcp'))} synced tool(s)" if mcp_ready else "Add server in More -> MCP",
            "tools": tools_for("mcp"),
            "is_custom": False,
        },
    ]

    if db is not None:
        for ca in db.list_custom_agents():
            agents.append({
                "id": ca["id"],
                "badge": ca.get("badge") or "AG",
                "name": ca["name"],
                "role": ca.get("role") or "Custom Agent",
                "description": ca.get("system_prompt") or "Custom specialized working agent.",
                "available": ai_ready or bool(ca.get("enabled", 1)),
                "status_text": "Custom Worker",
                "tools": tools_for("maya"),
                "is_custom": True,
            })

    return agents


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

    if tool_id == "web_search":
        settings = db.get_all_settings()
        query = str(params.get("query") or "").strip()
        res = run_web_search(
            query=query,
            search_provider=str(settings.get("search_provider") or "auto"),
            search_base_url=str(settings.get("search_base_url") or ""),
            search_api_key=secrets.get_key("search_api_key"),
            max_results=int(params.get("max_results") or 6),
        )
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "")}

    # --- Artemis Offline Automation ---
    if tool_id == "artemis_installed_apps":
        res = list_installed_packages(user_only=bool(params.get("user_only", False)), filter_query=str(params.get("filter") or ""))
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "")}

    if tool_id == "artemis_open_multiple_apps":
        apps = params.get("apps") or []
        if not isinstance(apps, list) or not apps:
            return {"ok": False, "tool": tool_id, "error": "List of app names is required."}
        res = artemis_open_multiple_apps([str(a) for a in apps])
        db.log_audit("artemis", "open_multiple_apps", ",".join(str(a) for a in apps)[:120], "ok" if res.get("ok") else "error")
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "")}

    if tool_id == "multi_task":
        clauses = [str(c).strip() for c in (params.get("clauses") or []) if str(c).strip()]
        if not clauses:
            return {"ok": False, "tool": tool_id, "error": "No multitask clauses provided."}

        def _exec_clause(clause_txt: str) -> Dict[str, Any]:
            sub = classify_chat_command(clause_txt, allow_multi=False)
            if not sub:
                return {"clause": clause_txt, "ok": False, "error": "Not a deterministic tool"}
            if sub.get("type") == "blocked":
                return {"clause": clause_txt, "ok": False, "blocked": True, "error": sub["message"]}
            out_r = invoke_tool(sub["tool_id"], sub["params"], db, secrets, roots)
            if out_r.get("requires_approval"):
                return {"clause": clause_txt, "ok": False, "requires_approval": True, "approval": out_r["approval"]}
            return {"clause": clause_txt, "tool_id": sub["tool_id"], **out_r}

        with ThreadPoolExecutor(max_workers=min(4, len(clauses))) as pool:
            step_results = list(pool.map(_exec_clause, clauses))

        # Collect any launchable app/browser actions across tasks
        actions: List[Dict[str, Any]] = []
        for sr in step_results:
            o = sr.get("output")
            if isinstance(o, dict):
                if isinstance(o.get("actions"), list):
                    actions.extend(o["actions"])
                elif o.get("open_url") or o.get("launch_intent_url"):
                    actions.append({
                        "app": o.get("app") or sr.get("clause"),
                        "package": o.get("package") or "",
                        "open_url": o.get("open_url") or "",
                        "launch_intent_url": o.get("launch_intent_url") or "",
                    })
        return {
            "ok": any(r.get("ok") for r in step_results),
            "tool": tool_id,
            "output": {"count": len(step_results), "steps": step_results, "actions": actions},
        }

    if tool_id == "create_agent":
        name = str(params.get("name") or "").strip()
        role = str(params.get("role") or "Specialist Worker").strip()
        prompt = str(params.get("system_prompt") or params.get("instruction") or "").strip()
        if not name:
            return {"ok": False, "tool": tool_id, "error": "Agent name is required."}
        created = db.create_custom_agent(name=name, role=role, system_prompt=prompt)
        db.log_audit("agents", "create", created["name"], "ok")
        return {"ok": True, "tool": tool_id, "output": {"agent": created}}

    if tool_id == "multi_agent_work":
        goal = str(params.get("goal") or "").strip()
        res = run_multi_agent_work(goal, db, secrets, roots)
        db.log_audit("agents", "multi_agent_work", goal[:80], "ok" if res.get("ok") else "error")
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "")}

    if tool_id == "artemis_open_app":
        app = str(params.get("app") or params.get("package") or "").strip()
        if not app:
            return {"ok": False, "tool": tool_id, "error": "App name or package is required."}
        res = artemis_open_app(app)
        db.log_audit("artemis", "open_app", app, "ok" if res.get("ok") else "error", res.get("stderr", "") or res.get("error", ""))
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "") or res.get("stderr", "")}

    if tool_id == "artemis_in_app_query":
        app = str(params.get("app") or "").strip()
        query = str(params.get("query") or "").strip()
        if not app or not query:
            return {"ok": False, "tool": tool_id, "error": "Both `app` and `query` are required."}
        plan = build_in_app_intent_plan(app, query)
        if not plan.get("ok"):
            return {"ok": False, "tool": tool_id, "error": plan.get("error", "Invalid query plan.")}
        if plan.get("requires_approval") and not approval_id:
            appr = db.create_approval(
                "artemis_in_app_query",
                f"Open external message draft in {plan['app']}",
                f"Launches {plan['app']} with prefilled message/recipient URI ({plan['uri']}).",
                {"tool_id": tool_id, "action": "artemis_in_app_query", "params": {"app": app, "query": query}},
            )
            return {"ok": False, "requires_approval": True, "approval": appr}
        if approval_id and not db.consume_approval(approval_id, approve=True):
            return {"ok": False, "tool": tool_id, "error": "Invalid or expired approval token."}
        res = artemis_execute_in_app_query(app, query)
        db.log_audit("artemis", "in_app_query", f"{app}:{query[:60]}", "ok" if res.get("ok") else "error", res.get("stderr", ""))
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "") or res.get("stderr", "")}

    if tool_id == "artemis_text_hierarchy":
        sample_xml = str(params.get("xml") or "")
        return {"ok": True, "tool": tool_id, "output": get_text_hierarchy_status(sample_xml)}

    if tool_id == "artemis_notifications":
        res = run_termux_api("notification_list", {})
        parsed = res.get("stdout", "")
        try:
            if res.get("ok") and parsed.strip():
                parsed = json.loads(parsed)
        except ValueError:
            pass
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": parsed if res.get("ok") else res, "error": res.get("stderr", "")}

    if tool_id == "artemis_torch":
        enabled = bool(params.get("enabled", True))
        res = artemis_torch(enabled)
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "") or res.get("stderr", "")}

    # --- Repo & YouTube / Viral Clipper Management ---
    if tool_id == "repo_status":
        res = get_repo_status()
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "")}

    if tool_id == "repo_commit_push":
        res = commit_and_push_repo(
            message=str(params.get("message") or ""),
            remotes=params.get("remotes"),
            push=bool(params.get("push", False)),
        )
        db.log_audit("repo", "commit_push", str(res.get("commit_detail") or "")[:80], "ok" if res.get("ok") else "error")
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "")}

    if tool_id == "yt_stats":
        handle = str(params.get("handle") or "").strip()
        yt_key = secrets.get_key("youtube_api_key")
        stats = yt_list_stats(db.db_path, youtube_api_key=yt_key)
        if handle:
            stats["lookup"] = yt_fetch_public_channel(handle, youtube_api_key=yt_key)
        return {"ok": True, "tool": tool_id, "output": stats}

    if tool_id == "yt_clear_data":
        return {"ok": True, "tool": tool_id, "output": yt_clear_data(db.db_path)}

    if tool_id == "yt_add_channel":
        handle = str(params.get("handle") or "").strip()
        subs = int(params.get("subscribers") or 0)
        name = str(params.get("name") or handle or "").strip()
        yt_key = secrets.get_key("youtube_api_key")
        live_info: Dict[str, Any] = {}
        if handle:
            live_info = yt_fetch_public_channel(handle, youtube_api_key=yt_key)
            if live_info.get("ok"):
                if not subs and isinstance(live_info.get("subscriber_count"), int):
                    subs = live_info["subscriber_count"]
                if (not name or name.startswith("@")) and live_info.get("channel_title"):
                    name = live_info["channel_title"]
        res = yt_upsert_channel(
            db.db_path,
            name=name,
            handle=handle,
            niche=str(params.get("niche") or "").strip(),
            subscribers=subs,
        )
        if live_info:
            res["live"] = live_info
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "")}

    if tool_id == "yt_log_video":
        res = yt_log_video(
            db.db_path,
            channel_name=str(params.get("channel") or "Main Channel"),
            title=str(params.get("title") or ""),
            views=int(params.get("views") or 0),
            impressions=int(params.get("impressions") or 0),
            ctr_percent=float(params.get("ctr") or 0.0),
            avg_retention_percent=float(params.get("retention") or 0.0),
            duration_sec=int(params.get("duration_sec") or 60),
        )
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "")}

    if tool_id == "yt_diagnose_stall":
        res = yt_diagnose_stall(db.db_path, channel_name=str(params.get("channel") or ""))
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "")}

    if tool_id == "yt_viral_clipper":
        res = yt_generate_viral_clips(
            topic_or_source=str(params.get("topic") or "your video"),
            source_file=str(params.get("source_file") or "input.mp4"),
            start=str(params.get("start") or "00:00:15"),
            end=str(params.get("end") or "00:00:45"),
        )
        return {"ok": True, "tool": tool_id, "output": res}

    # --- Contacts & Offline Phone Call Automation ---
    if tool_id == "save_contact":
        res = save_contact(str(params.get("name") or ""), str(params.get("phone_number") or ""))
        db.log_audit("contacts", "save", str(params.get("name") or "")[:60], "ok" if res.get("ok") else "error")
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "")}

    if tool_id == "search_contacts":
        res = search_contacts(str(params.get("query") or ""))
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "")}

    if tool_id == "open_dialer" or tool_id == "make_phone_call":
        target = str(params.get("target") or params.get("phone_number") or params.get("contact_name") or "").strip()
        if not target:
            return {"ok": False, "tool": tool_id, "error": "Phone number or contact name is required."}
        # Resolve number/contact first without placing the call
        digits = re.sub(r"[^0-9+]", "", target)
        resolved_name = ""
        if len(re.sub(r"\D", "", digits)) < 3:
            c_res = search_contacts(target)
            matches = c_res.get("data") if isinstance(c_res, dict) else None
            if isinstance(matches, list) and matches:
                first = matches[0]
                resolved_name = str(first.get("name") or target)
                digits = re.sub(r"[^0-9+]", "", str(first.get("phone") or first.get("number") or ""))
            if len(re.sub(r"\D", "", digits)) < 3:
                return {
                    "ok": False,
                    "tool": tool_id,
                    "error": f"No phone number saved for '{target}'. Say 'save contact {target} <number>' or speak the full phone number.",
                }
        if tool_id == "open_dialer":
            am_bin = shutil.which("termux-am") or shutil.which("am")
            tel_uri = f"tel:{digits}"
            if am_bin:
                from .termux_bridge import _run_argv
                _run_argv([am_bin, "start", "--user", "0", "-a", "android.intent.action.DIAL", "-d", tel_uri], timeout=6.0)
            return {
                "ok": True,
                "tool": tool_id,
                "output": {
                    "phone_number": digits,
                    "contact_name": resolved_name,
                    "open_url": tel_uri,
                    "launch_intent_url": f"intent:{digits}#Intent;scheme=tel;action=android.intent.action.DIAL;end",
                    "stdout": f"Opened dialer for {resolved_name or digits} ({digits}).",
                },
            }
        if not approval_id:
            who = f"{resolved_name} ({digits})" if resolved_name else digits
            appr = db.create_approval(
                "make_phone_call",
                f"Place phone call to {who}",
                f"Initiates a cellular phone call to {who} via Android / Termux telephony.",
                {"tool_id": "make_phone_call", "action": "make_phone_call", "params": {"phone_number": digits, "contact_name": resolved_name}},
            )
            return {"ok": False, "requires_approval": True, "approval": appr}
        if approval_id and not db.consume_approval(approval_id, approve=True):
            return {"ok": False, "tool": tool_id, "error": "Invalid or expired approval token."}
        res = make_phone_call(phone_number=digits, contact_name=resolved_name)
        db.log_audit("telephony", "call", digits, "ok" if res.get("ok") else "error")
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("error", "") or res.get("stderr", "")}

    # --- Custom MCP Server Tool ---
    if tool_id.startswith("mcp:"):
        parts = tool_id.split(":", 2)
        if len(parts) != 3:
            return {"ok": False, "tool": tool_id, "error": "Malformed MCP tool identifier."}
        _, srv_id, mcp_tool_name = parts
        srv = db.get_mcp_server(srv_id)
        if not srv:
            return {"ok": False, "tool": tool_id, "error": "MCP server not found."}
        token = secrets.get_mcp_token(srv_id)
        res = mcp_call_tool(srv, mcp_tool_name, params, token=token)
        db.log_audit("mcp", mcp_tool_name, srv["name"], "ok" if res.get("ok") else "error", res.get("error", ""))
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res.get("result") if res.get("ok") else res, "error": res.get("error", "")}

    # --- Termux:API actions ---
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
        if approval_id and not db.consume_approval(approval_id, approve=True):
            return {"ok": False, "error": "Invalid or expired approval token."}
        res = run_termux_api(api_action, params)
        db.log_audit("termux_api", api_action, str(params)[:120], "ok" if res.get("ok") else "error", res.get("stderr", ""))
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("stderr") if not res.get("ok") else ""}

    # --- Allowlisted Workspace / Git actions ---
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

        if approval_id and not db.consume_approval(approval_id, approve=True):
            return {"ok": False, "tool": tool_id, "error": "Invalid or expired approval token."}

        res = execute_allowlisted_command(cmd_action, params, roots)
        db.log_audit("command", cmd_action, plan["resolved_path"], "ok" if res.get("ok") else "error", res.get("stderr", ""))
        return {"ok": bool(res.get("ok")), "tool": tool_id, "output": res, "error": res.get("stderr") if not res.get("ok") else ""}

    return {"ok": False, "tool": tool_id, "error": f"Unknown tool: {tool_id}"}


def classify_chat_command(raw_text: str, allow_multi: bool = True) -> Optional[Dict[str, Any]]:
    """Intercept explicit Termux, Needle 3 / Artemis, Multi-Task, Multi-App, or Multi-Agent commands."""
    text = raw_text.strip()
    lower = text.lower()

    if BLOCKED_SHELL_RE.search(text):
        return {
            "type": "blocked",
            "message": "Blocked by KYROS safety rules: unrestricted shell execution, destructive flags (`rm -rf`, `sudo`), and credential/secret file access are never allowed.",
        }

    if allow_multi:
        # A. Create custom working agent via chat ("create agent Coder: ...", "make agent StudyBot for ...")
        m_ca = re.match(
            r"^(?:create|make|add|new)\s+(?:an?\s+|working\s+)?agent\s+([A-Za-z0-9 _.-]{2,40}?)(?:\s*(?::|-|\bfor\b|\bto\b)\s*(.+))?$",
            text,
            re.IGNORECASE,
        )
        if m_ca:
            ag_name = m_ca.group(1).strip()
            ag_inst = (m_ca.group(2) or f"Specialized working agent for {ag_name}").strip()
            return {
                "type": "tool",
                "tool_id": "create_agent",
                "params": {"name": ag_name, "role": "Custom Worker", "system_prompt": ag_inst},
            }

        # B. Invoke multi-agent working team ("use multiple agents to ...", "multi agent ...", "swarm ...")
        m_ma = re.match(
            r"^(?:use\s+(?:multiple|multi)\s+agents?\s+(?:for|to|on)|(?:multi[\s-]?agent|agent\s+team|swarm)\s*(?::|-|\bon\b|\bfor\b|\bto\b)?)\s+(.+)$",
            text,
            re.IGNORECASE,
        )
        if m_ma:
            return {"type": "tool", "tool_id": "multi_agent_work", "params": {"goal": m_ma.group(1).strip()}}

        # C. Open multiple apps in one instruction ("open youtube and whatsapp", "launch chrome, spotify and settings")
        multi_apps = parse_multi_app_open(text)
        if len(multi_apps) >= 2:
            return {"type": "tool", "tool_id": "artemis_open_multiple_apps", "params": {"apps": multi_apps}}

        # D. Compound multitask ("check battery and turn on flashlight then repo status")
        clauses = split_multitask_clauses(text)
        if len(clauses) >= 2:
            matched_clauses = [classify_chat_command(c, allow_multi=False) for c in clauses]
            if any(m and m.get("type") == "blocked" for m in matched_clauses):
                return next(m for m in matched_clauses if m and m.get("type") == "blocked")
            if all(m is not None for m in matched_clauses):
                return {"type": "tool", "tool_id": "multi_task", "params": {"clauses": clauses}}

    if re.match(r"^(?:device\s+(?:info|stats|status)|check\s+(?:ram|storage|memory)|termux\s+status)$", lower):
        return {"type": "tool", "tool_id": "device_telemetry", "params": {}}

    # Save contact ("save contact Mom 9876543210", "add contact Rahul +919876543210")
    m_save_cnt = re.match(
        r"^(?:save|add|store)\s+(?:new\s+)?(?:contact|number)\s+([A-Za-z][A-Za-z0-9 ._'-]{1,40}?)\s+(?:as\s+|number\s+)?(\+?[0-9][0-9\s-]{4,18})$",
        text,
        re.IGNORECASE,
    )
    if m_save_cnt:
        return {
            "type": "tool",
            "tool_id": "save_contact",
            "params": {"name": m_save_cnt.group(1).strip(), "phone_number": m_save_cnt.group(2).strip()},
        }

    # Search contacts ("contacts", "list contacts", "find contact mom")
    m_find_cnt = re.match(r"^(?:find|search|show|list|get)\s+(?:my\s+)?contacts?(?:\s+(?:for|named)?\s*(.+))?$", lower)
    if m_find_cnt or lower == "contacts":
        return {"type": "tool", "tool_id": "search_contacts", "params": {"query": (m_find_cnt.group(1) or "").strip() if m_find_cnt else ""}}

    # Open dialer without auto-calling ("open dialer 9876543210", "dialer for mom")
    m_dialer = re.match(r"^(?:open\s+)?dialer\s+(?:for\s+)?([+0-9A-Za-z][+0-9A-Za-z\s._'-]{1,40})$", lower)
    if m_dialer:
        return {"type": "tool", "tool_id": "open_dialer", "params": {"target": m_dialer.group(1).strip()}}

    # Phone call automation ("call mom", "call +919876543210", "make a call to dad", "dial 9876543210")
    m_call = re.match(
        r"^(?:please\s+|can\s+you\s+)?(?:make\s+(?:a\s+)?(?:phone\s+)?call\s+(?:to\s+)?|call|dial|ring)\s+([+0-9A-Za-z][+0-9A-Za-z\s._'-]{1,40})$",
        text,
        re.IGNORECASE,
    )
    if m_call:
        target = m_call.group(1).strip()
        if target.lower() not in ("me", "back", "it", "this", "that", "function", "api"):
            return {"type": "tool", "tool_id": "make_phone_call", "params": {"phone_number": target}}

    if re.match(r"^(?:battery|check\s+battery|termux\s+battery)$", lower):
        return {"type": "tool", "tool_id": "termux_battery", "params": {}}

    if re.match(r"^(?:git\s+status|repo\s+status)$", lower):
        return {"type": "tool", "tool_id": "repo_status", "params": {}}

    m_push = re.match(r"^(?:commit\s+(?:and\s+)?push|push\s+(?:repo|to\s+github|changes)|commit\s+changes)(?:\s*[:\-]\s*(.+))?$", text, re.IGNORECASE)
    if m_push:
        msg = (m_push.group(1) or "").strip()
        want_push = "push" in lower
        return {"type": "tool", "tool_id": "repo_commit_push", "params": {"message": msg, "push": want_push, "remotes": ["origin", "adv"]}}

    m_yt_add = re.match(r"^(?:add|link|save|track)\s+(?:yt|youtube)\s+(?:channel\s+)?(.+)$", text, re.IGNORECASE)
    if m_yt_add and "video" not in lower:
        spec = m_yt_add.group(1).strip()
        h_m = re.search(r"(@[A-Za-z0-9_.-]+)", spec)
        sub_m = re.search(r"(\d+)\s*subs?", spec, re.I)
        return {
            "type": "tool",
            "tool_id": "yt_add_channel",
            "params": {
                "name": spec.split("@")[0].strip() or (h_m.group(1) if h_m else spec),
                "handle": h_m.group(1) if h_m else "",
                "subscribers": int(sub_m.group(1)) if sub_m else 0,
            },
        }

    m_yt_handle = re.search(r"(?:yt|youtube|channel).*?(@[A-Za-z0-9_.-]+)", text, re.IGNORECASE)
    if m_yt_handle:
        return {"type": "tool", "tool_id": "yt_stats", "params": {"handle": m_yt_handle.group(1)}}

    if re.search(r"\b(?:clear|reset|delete)\s+(?:yt|youtube)\s+(?:data|logs?|stats?|db)\b", lower):
        return {"type": "tool", "tool_id": "yt_clear_data", "params": {}}

    if re.search(r"\b(?:yt|youtube|channel)\s+(?:stats?|status|analytics|overview|metrics|check|report)\b", lower) or re.search(
        r"\b(?:last|latest|recent|new)\s+(?:vd|video|short|upload)s?\b.*\bviews?\b|\bviews?\b.*\b(?:last|latest|recent)\s+(?:vd|video|short|upload)\b|kitne\s+views",
        lower,
    ) or re.match(r"^(?:check|show|my)\s+(?:yt|youtube)(?:\s+channel)?(?:\s+(?:status|stats?))?$", lower):
        return {"type": "tool", "tool_id": "yt_stats", "params": {}}

    if re.search(r"(?:kyu\s+views?\s+ruk|views?\s+kyu\s+ruk|why\s+views?\s+stop|diagnose\s+yt|yt\s+views?\s+(?:down|stalled?)|views?\s+kam)", lower):
        return {"type": "tool", "tool_id": "yt_diagnose_stall", "params": {}}

    m_yt_log = re.match(r"^(?:log|add)\s+(?:yt|youtube)\s+video\s+(.+)$", text, re.IGNORECASE)
    if m_yt_log:
        raw_spec = m_yt_log.group(1)
        title = raw_spec.split("|")[0].strip()
        views_m = re.search(r"views?\s+(\d+)", raw_spec, re.I)
        imp_m = re.search(r"impressions?\s+(\d+)", raw_spec, re.I)
        ctr_m = re.search(r"ctr\s+(\d+(?:\.\d+)?)", raw_spec, re.I)
        ret_m = re.search(r"retention\s+(\d+(?:\.\d+)?)", raw_spec, re.I)
        ch_m = re.search(r"channel\s+([^|]+)", raw_spec, re.I)
        return {
            "type": "tool",
            "tool_id": "yt_log_video",
            "params": {
                "title": title,
                "channel": ch_m.group(1).strip() if ch_m else "Main Channel",
                "views": int(views_m.group(1)) if views_m else 0,
                "impressions": int(imp_m.group(1)) if imp_m else 0,
                "ctr": float(ctr_m.group(1)) if ctr_m else 0.0,
                "retention": float(ret_m.group(1)) if ret_m else 0.0,
            },
        }

    m_clip = re.match(r"^(?:viral\s+clip(?:s|per)?|generate\s+viral\s+hooks?|ffmpeg\s+clip)\s+(?:for\s+)?(.+)$", text, re.IGNORECASE)
    if m_clip:
        return {"type": "tool", "tool_id": "yt_viral_clipper", "params": {"topic": m_clip.group(1).strip()}}

    if re.match(r"^(?:git\s+log|recent\s+commits)$", lower):
        return {"type": "tool", "tool_id": "git_log", "params": {"path": ".", "limit": 6}}

    if re.match(r"^(?:ls|list\s+files|workspace\s+files)$", lower):
        return {"type": "tool", "tool_id": "workspace_ls", "params": {"path": "."}}

    if re.match(r"^(?:study\s+(?:progress|summary|status|tasks|chapters|data|database)|how\s+is\s+my\s+study|what\s+should\s+i\s+study|due\s+revisions)$", lower):
        return {"type": "tool", "tool_id": "study_summary", "params": {}}

    if re.match(r"^(?:text\s+hierarchy|hierarchy\s+status|inspect\s+screen)$", lower):
        return {"type": "tool", "tool_id": "artemis_text_hierarchy", "params": {}}

    m_del = re.match(r"^(?:delete|remove)\s+(?:file\s+)?([^\s]+)$", text, re.IGNORECASE)
    if m_del:
        return {"type": "tool", "tool_id": "delete_file", "params": {"path": m_del.group(1)}}

    m_read = re.match(r"^(?:read|show|cat)\s+(?:file\s+)?([^\s]+)$", text, re.IGNORECASE)
    if m_read:
        return {"type": "tool", "tool_id": "read_file", "params": {"path": m_read.group(1)}}

    if re.match(r"^(?:/tests|run\s+tests)$", lower):
        return {"type": "tool", "tool_id": "run_tests", "params": {"path": "."}}

    # Route offline Needle 3 / Artemis automation commands deterministically
    n3 = needle3_route_command(text)
    if n3:
        return {"type": "tool", "tool_id": n3["tool_id"], "params": n3["params"], "engine": "needle3"}

    return None
