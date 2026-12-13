"""Sandboxed AI Creation Builder & Refiner for KYROS (serves live HTML/CSS/JS apps under /creations/)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

CREATIONS_DIR_NAME = "creations"
MAX_CREATION_BYTES = 512 * 1024

CREATE_OR_REFINE_RE = re.compile(
    r"\b(?:make|build|create|generate|design|write|refine|improve|update|modify|fix|upgrade|add)\b",
    re.IGNORECASE,
)
RUN_OR_APP_RE = re.compile(
    r"\b(?:game|puzzle|app|ui|page|html|calculator|timer|dashboard|tool|simulator|quiz|run\s+it|preview)\b",
    re.IGNORECASE,
)


def creations_root(data_dir: Path) -> Path:
    root = Path(data_dir) / CREATIONS_DIR_NAME
    root.mkdir(parents=True, exist_ok=True)
    return root


def sanitize_creation_name(raw_name: str, fallback_prompt: str = "") -> str:
    base = re.sub(r"[^a-z0-9_-]+", "_", (raw_name or "").strip().lower()).strip("_")
    if base.endswith("_html"):
        base = base[:-5]
    if not base and fallback_prompt:
        words = [
            w for w in re.findall(r"[a-z0-9]+", fallback_prompt.lower())
            if w not in {"make", "build", "create", "a", "an", "the", "with", "and", "run", "it", "for", "me", "please", "ui"}
        ]
        base = "_".join(words[:3])
    base = (base or "kyros_app")[:48]
    return f"{base}.html"


def list_creations(data_dir: Path) -> List[Dict[str, Any]]:
    root = creations_root(data_dir)
    files = sorted(root.glob("*.html"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [
        {"filename": f.name, "url": f"/creations/{f.name}", "size": f.stat().st_size}
        for f in files[:20]
    ]


def get_latest_creation_context(data_dir: Path, user_message: str) -> Optional[str]:
    """If the user asks to refine/update a recent creation, include its current HTML so AI can edit it directly."""
    files = list_creations(data_dir)
    if not files:
        return None
    low = (user_message or "").lower()
    if not any(w in low for w in ("refine", "improve", "update", "modify", "fix", "add ", "change ", "upgrade")):
        return None

    chosen = files[0]["filename"]
    for f in files:
        stem = f["filename"].replace(".html", "").replace("_", " ")
        if f["filename"].lower() in low or (stem and stem in low):
            chosen = f["filename"]
            break

    target = creations_root(data_dir) / chosen
    if not target.is_file():
        return None
    content = target.read_text(encoding="utf-8", errors="replace")[:12000]
    return (
        f"Existing creation '{chosen}' (live at /creations/{chosen}):\n"
        f"```html\n{content}\n```"
    )


def extract_and_save_creation(data_dir: Path, ai_text: str, user_message: str) -> Optional[Dict[str, Any]]:
    """Detect an HTML creation/refinement in AI output, save to data/creations/, and return launch metadata."""
    txt = str(ai_text or "")
    tag_m = re.search(r"<!--\s*kyros-app:\s*([A-Za-z0-9_.-]+?)\s*-->", txt, re.IGNORECASE)
    html_blocks = re.findall(r"```(?:html)?\s*\n([\s\S]*?)```", txt, re.IGNORECASE)

    html_code = ""
    for blk in html_blocks:
        if "<!doctype html" in blk.lower() or "<html" in blk.lower() or tag_m:
            html_code = blk.strip()
            break

    if not html_code:
        # Check raw HTML without code fences if user clearly asked to build/run an app
        if CREATE_OR_REFINE_RE.search(user_message) and RUN_OR_APP_RE.search(user_message):
            raw_m = re.search(r"(<!DOCTYPE html[\s\S]*?</html>)", txt, re.IGNORECASE)
            if raw_m:
                html_code = raw_m.group(1).strip()

    if not html_code:
        return None

    want_app = bool(tag_m) or (CREATE_OR_REFINE_RE.search(user_message) and RUN_OR_APP_RE.search(user_message))
    if not want_app:
        return None

    encoded = html_code.encode("utf-8")
    if len(encoded) > MAX_CREATION_BYTES:
        return None

    raw_name = tag_m.group(1) if tag_m else ""
    filename = sanitize_creation_name(raw_name, fallback_prompt=user_message)
    out_path = creations_root(data_dir) / filename
    out_path.write_bytes(encoded)

    # Strip huge code fence from chat display so bubble stays clean with an Open button
    stripped = re.sub(r"```(?:html)?\s*\n[\s\S]*?```", "", txt, count=1, flags=re.IGNORECASE).strip()
    if not stripped:
        clean_reply = f"Built & updated **{filename}**. Tap below to run it live."
    else:
        clean_reply = f"{stripped}\n\nSaved **{filename}** — tap below to run it live."

    return {
        "saved": True,
        "filename": filename,
        "url": f"/creations/{filename}",
        "clean_reply": clean_reply,
    }
