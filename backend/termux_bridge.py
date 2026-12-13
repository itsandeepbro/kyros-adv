"""Termux-native device telemetry, Termux:API wrappers, and allowlisted command runner."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import is_sensitive_path, redact_secrets, resolve_safe_path

MAX_OUTPUT_CHARS = 16000


def _run_argv(
    argv: List[str],
    cwd: Optional[Path] = None,
    timeout: float = 8.0,
    stdin_text: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute an explicit argv list with shell=False and capture stdout, stderr, and exit_code."""
    started = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd) if cwd else None,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
        duration_ms = round((time.monotonic() - started) * 1000)
        stdout = redact_secrets(proc.stdout or "")
        stderr = redact_secrets(proc.stderr or "")
        truncated = len(stdout) > MAX_OUTPUT_CHARS or len(stderr) > MAX_OUTPUT_CHARS
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "timed_out": False,
            "duration_ms": duration_ms,
            "stdout": stdout[:MAX_OUTPUT_CHARS],
            "stderr": stderr[:MAX_OUTPUT_CHARS],
            "truncated": truncated,
            "argv": argv,
        }
    except subprocess.TimeoutExpired as exc:
        duration_ms = round((time.monotonic() - started) * 1000)
        out = exc.stdout if isinstance(exc.stdout, str) else ""
        err = exc.stderr if isinstance(exc.stderr, str) else ""
        return {
            "ok": False,
            "exit_code": -1,
            "timed_out": True,
            "duration_ms": duration_ms,
            "stdout": redact_secrets(out)[:MAX_OUTPUT_CHARS],
            "stderr": redact_secrets(err or f"Command timed out after {timeout}s.")[:MAX_OUTPUT_CHARS],
            "truncated": False,
            "argv": argv,
        }
    except FileNotFoundError:
        return {
            "ok": False,
            "exit_code": 127,
            "timed_out": False,
            "duration_ms": round((time.monotonic() - started) * 1000),
            "stdout": "",
            "stderr": f"Executable not found: {argv[0]}",
            "truncated": False,
            "argv": argv,
        }
    except OSError as exc:
        return {
            "ok": False,
            "exit_code": -1,
            "timed_out": False,
            "duration_ms": round((time.monotonic() - started) * 1000),
            "stdout": "",
            "stderr": redact_secrets(str(exc)),
            "truncated": False,
            "argv": argv,
        }


def _read_meminfo() -> Dict[str, Optional[int]]:
    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return {"total_bytes": None, "available_bytes": None, "used_bytes": None, "percent_used": None}
    vals_kb: Dict[str, int] = {}
    try:
        for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if ":" not in line:
                continue
            k, rest = line.split(":", 1)
            parts = rest.strip().split()
            if parts and parts[0].isdigit():
                vals_kb[k.strip()] = int(parts[0])
    except OSError:
        return {"total_bytes": None, "available_bytes": None, "used_bytes": None, "percent_used": None}

    total_kb = vals_kb.get("MemTotal")
    avail_kb = vals_kb.get("MemAvailable", vals_kb.get("MemFree"))
    if total_kb is None or avail_kb is None or total_kb <= 0:
        return {"total_bytes": None, "available_bytes": None, "used_bytes": None, "percent_used": None}
    total_b = total_kb * 1024
    avail_b = avail_kb * 1024
    used_b = max(0, total_b - avail_b)
    pct = round((used_b / total_b) * 100, 1)
    return {
        "total_bytes": total_b,
        "available_bytes": avail_b,
        "used_bytes": used_b,
        "percent_used": pct,
    }


def _read_storage(probe_path: Optional[Path] = None) -> Dict[str, Any]:
    target = Path("/data") if Path("/data").exists() else (probe_path or Path.home())
    try:
        st = os.statvfs(str(target))
        total_b = st.f_frsize * st.f_blocks
        avail_b = st.f_frsize * st.f_bavail
        used_b = max(0, total_b - (st.f_frsize * st.f_bfree))
        pct = round((used_b / total_b) * 100, 1) if total_b > 0 else None
        return {
            "mount": str(target),
            "total_bytes": total_b,
            "available_bytes": avail_b,
            "used_bytes": used_b,
            "percent_used": pct,
        }
    except OSError:
        return {"mount": str(target), "total_bytes": None, "available_bytes": None, "used_bytes": None, "percent_used": None}


def _getprop(prop: str) -> str:
    gp = shutil.which("getprop")
    if not gp:
        return ""
    res = _run_argv([gp, prop], timeout=1.5)
    return res["stdout"].strip() if res["ok"] else ""


def get_termux_battery() -> Dict[str, Any]:
    """Query termux-battery-status with a short timeout so missing Termux:API never stalls."""
    bin_path = shutil.which("termux-battery-status")
    if not bin_path:
        return {"available": False, "source": "unavailable", "reason": "termux-battery-status binary not found"}
    res = _run_argv([bin_path], timeout=2.5)
    if not res["ok"]:
        reason = "Termux:API timed out (companion app may not be running)" if res["timed_out"] else (res["stderr"] or "Termux:API error")
        return {"available": False, "source": "termux-api", "reason": reason}
    try:
        data = json.loads(res["stdout"])
        status_val = data.get("status")
        if not status_val and "is_charging" in data:
            status_val = "CHARGING" if data.get("is_charging") else "DISCHARGING"
        return {
            "available": True,
            "source": "termux-api",
            "percentage": data.get("percentage"),
            "status": status_val,
            "plugged": data.get("plugged"),
            "health": data.get("health"),
            "temperature": data.get("temperature"),
        }
    except ValueError:
        return {"available": False, "source": "termux-api", "reason": "Invalid JSON from termux-battery-status"}


def get_device_telemetry(workspace_probe: Optional[Path] = None) -> Dict[str, Any]:
    """Gather genuine Termux/Android hardware, OS, RAM, storage, and battery statistics."""
    manufacturer = _getprop("ro.product.manufacturer")
    model = _getprop("ro.product.model")
    android_release = _getprop("ro.build.version.release")
    android_sdk = _getprop("ro.build.version.sdk")

    device_name = " ".join(part for part in (manufacturer, model) if part).strip()
    return {
        "ok": True,
        "source": "termux-backend",
        "ram": _read_meminfo(),
        "storage": _read_storage(workspace_probe),
        "device": {
            "model": device_name or None,
            "manufacturer": manufacturer or None,
            "android_version": android_release or None,
            "sdk": android_sdk or None,
            "platform": platform.platform(),
            "arch": platform.machine(),
            "python_version": platform.python_version(),
        },
        "battery": get_termux_battery(),
    }


TERMUX_API_BINARIES = {
    "battery": "termux-battery-status",
    "info": "termux-info",
    "notify": "termux-notification",
    "notification_list": "termux-notification-list",
    "toast": "termux-toast",
    "clipboard_get": "termux-clipboard-get",
    "clipboard_set": "termux-clipboard-set",
    "tts_speak": "termux-tts-speak",
    "tts_engines": "termux-tts-engines",
    "speech_to_text": "termux-speech-to-text",
    "torch": "termux-torch",
    "open_url": "termux-open-url",
    "brightness": "termux-brightness",
    "volume": "termux-volume",
}


def get_tts_engines() -> Dict[str, Any]:
    """Query offline/installed Android TTS engines via termux-tts-engines."""
    exe = shutil.which("termux-tts-engines")
    if not exe:
        return {"ok": False, "engines": [], "error": "termux-tts-engines is not installed in PATH."}
    res = _run_argv([exe], timeout=3.0)
    if not res["ok"]:
        return {"ok": False, "engines": [], "error": res.get("stderr") or "Failed querying TTS engines."}
    try:
        raw = json.loads(res["stdout"]) if res["stdout"].strip() else []
        return {"ok": True, "engines": raw if isinstance(raw, list) else []}
    except ValueError:
        return {"ok": False, "engines": [], "error": "Invalid JSON from termux-tts-engines."}


def run_termux_speech_to_text(timeout: float = 15.0) -> Dict[str, Any]:
    """Invoke Android Termux SpeechRecognizer (`termux-speech-to-text`) for offline voice capture."""
    exe = shutil.which("termux-speech-to-text")
    if not exe:
        return {"ok": False, "text": "", "error": "termux-speech-to-text is not installed in PATH."}
    res = _run_argv([exe], timeout=timeout)
    if not res["ok"]:
        err = "Speech recognition timed out or cancelled." if res.get("timed_out") else (res.get("stderr") or "Speech recognition failed.")
        return {"ok": False, "text": "", "error": err}
    recognized = (res.get("stdout") or "").strip()
    if not recognized:
        return {"ok": False, "text": "", "error": "No speech captured."}
    return {"ok": True, "text": recognized, "source": "termux-speech-to-text"}


def run_termux_tts_speak(text: str, engine: str = "", pitch: Optional[float] = None, rate: Optional[float] = None) -> Dict[str, Any]:
    """Speak text aloud via offline Android Termux:API (`termux-tts-speak`)."""
    clean = (text or "").strip()[:800]
    if not clean:
        return {"ok": False, "error": "Text is required for TTS."}
    exe = shutil.which("termux-tts-speak")
    if not exe:
        return {"ok": False, "error": "termux-tts-speak is not installed in PATH."}
    argv = [exe]
    if engine and re.match(r"^[A-Za-z0-9_.]+$", engine.strip()):
        argv.extend(["-e", engine.strip()])
    if pitch is not None:
        argv.extend(["-p", str(max(0.5, min(2.0, float(pitch))))])
    if rate is not None:
        argv.extend(["-r", str(max(0.5, min(2.0, float(rate))))])
    argv.append(clean)
    res = _run_argv(argv, timeout=20.0)
    return {"ok": res["ok"], "source": "termux-tts-speak", "stderr": res.get("stderr", ""), "exit_code": res["exit_code"]}


def transcribe_audio_blob(audio_bytes: bytes, mime_type: str = "audio/webm") -> Dict[str, Any]:
    """Transcribe an uploaded audio blob locally using faster-whisper, whisper, whisper.cpp, or vosk."""
    if not audio_bytes:
        return {"ok": False, "text": "", "error": "Empty audio payload."}

    ext = ".wav" if "wav" in mime_type else (".ogg" if "ogg" in mime_type else ".webm")
    with tempfile.TemporaryDirectory(prefix="kyros_stt_") as tmpdir:
        in_path = Path(tmpdir) / f"input{ext}"
        in_path.write_bytes(audio_bytes)
        wav_path = in_path
        if ext != ".wav":
            ffmpeg_exe = shutil.which("ffmpeg")
            if ffmpeg_exe:
                converted = Path(tmpdir) / "input.wav"
                conv_res = _run_argv([ffmpeg_exe, "-y", "-i", str(in_path), "-ar", "16000", "-ac", "1", str(converted)], timeout=12.0)
                if conv_res["ok"] and converted.is_file():
                    wav_path = converted

        # 1. faster-whisper
        try:
            from faster_whisper import WhisperModel  # type: ignore
            model = WhisperModel(os.environ.get("KYROS_WHISPER_MODEL", "tiny.en"), device="cpu", compute_type="int8")
            segments, _ = model.transcribe(str(wav_path), beam_size=1)
            txt = " ".join(seg.text.strip() for seg in segments).strip()
            if txt:
                return {"ok": True, "text": txt, "source": "faster-whisper"}
        except ImportError:
            pass
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "text": "", "error": f"faster-whisper failed: {exc}"}

        # 2. openai-whisper
        try:
            import whisper  # type: ignore
            model = whisper.load_model(os.environ.get("KYROS_WHISPER_MODEL", "tiny.en"))
            out = model.transcribe(str(wav_path), fp16=False)
            txt = str(out.get("text") or "").strip()
            if txt:
                return {"ok": True, "text": txt, "source": "whisper"}
        except ImportError:
            pass
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "text": "", "error": f"whisper failed: {exc}"}

        # 3. whisper.cpp CLI (whisper-cli / whisper)
        wcpp = shutil.which("whisper-cli") or shutil.which("whisper")
        wmodel = os.environ.get("KYROS_WHISPER_CPP_MODEL", "")
        if wcpp and wmodel and Path(wmodel).is_file():
            res = _run_argv([wcpp, "-m", wmodel, "-f", str(wav_path), "-nt"], timeout=20.0)
            if res["ok"] and res["stdout"].strip():
                return {"ok": True, "text": res["stdout"].strip(), "source": "whisper.cpp"}

        # 4. vosk
        try:
            import wave
            import vosk  # type: ignore
            vmodel_dir = os.environ.get("KYROS_VOSK_MODEL", "")
            if vmodel_dir and Path(vmodel_dir).is_dir() and wav_path.suffix == ".wav":
                wf = wave.open(str(wav_path), "rb")
                model = vosk.Model(vmodel_dir)
                rec = vosk.KaldiRecognizer(model, wf.getframerate())
                while True:
                    data = wf.readframes(4000)
                    if not data:
                        break
                    rec.AcceptWaveform(data)
                final_obj = json.loads(rec.FinalResult() or "{}")
                txt = str(final_obj.get("text") or "").strip()
                if txt:
                    return {"ok": True, "text": txt, "source": "vosk"}
        except ImportError:
            pass
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "text": "", "error": f"vosk failed: {exc}"}

    return {
        "ok": False,
        "text": "",
        "error": "No local audio transcriber (whisper.cpp, faster-whisper, vosk) installed; use termux-speech-to-text.",
    }


def synthesize_edge_tts(text: str, voice: str = "en-IN-PrabhatNeural") -> Dict[str, Any]:
    """Synthesize natural neural speech via edge-tts when online and installed."""
    clean = (text or "").strip()[:800]
    if not clean:
        return {"ok": False, "error": "Text is required for TTS."}
    selected_voice = voice if re.match(r"^[A-Za-z0-9_-]+$", voice or "") else "en-IN-PrabhatNeural"
    try:
        import edge_tts  # type: ignore

        async def _synth() -> bytes:
            comm = edge_tts.Communicate(clean, selected_voice)
            chunks: List[bytes] = []
            async for item in comm.stream():
                if item.get("type") == "audio" and item.get("data"):
                    chunks.append(item["data"])
            return b"".join(chunks)

        audio_bytes = asyncio.run(_synth())
        if audio_bytes:
            return {
                "ok": True,
                "engine": "edge-tts",
                "voice": selected_voice,
                "mime_type": "audio/mpeg",
                "audio_base64": base64.b64encode(audio_bytes).decode("ascii"),
            }
        return {"ok": False, "error": "edge-tts returned empty audio."}
    except ImportError:
        return {"ok": False, "error": "edge-tts is not installed."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"edge-tts failed: {exc}"}


def probe_termux_api() -> Dict[str, Dict[str, Any]]:
    """Report which Termux:API CLI binaries exist in PATH."""
    out: Dict[str, Dict[str, Any]] = {}
    for action, binary in TERMUX_API_BINARIES.items():
        path = shutil.which(binary)
        out[action] = {
            "binary": binary,
            "installed": bool(path),
            "requires_approval": action in ("brightness", "volume"),
        }
    return out


def termux_api_requires_approval(action: str) -> Optional[Tuple[str, str]]:
    if action == "brightness":
        return ("Change screen brightness via Termux:API", "Modifies Android display brightness setting.")
    if action == "volume":
        return ("Change device audio volume via Termux:API", "Modifies Android audio stream volume.")
    return None


def run_termux_api(action: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Execute an allowlisted Termux:API command cleanly with shell=False."""
    if action not in TERMUX_API_BINARIES:
        return {"ok": False, "exit_code": -1, "stdout": "", "stderr": f"Unsupported Termux:API action: {action}"}
    binary = TERMUX_API_BINARIES[action]
    exe = shutil.which(binary)
    if not exe:
        return {"ok": False, "exit_code": 127, "stdout": "", "stderr": f"{binary} is not installed in PATH."}

    if action == "battery":
        return _run_argv([exe], timeout=3.0)
    if action == "info":
        return _run_argv([exe], timeout=4.0)
    if action == "clipboard_get":
        return _run_argv([exe], timeout=3.0)
    if action == "clipboard_set":
        text = str(params.get("text") or "")
        return _run_argv([exe], timeout=3.0, stdin_text=text)
    if action == "toast":
        text = str(params.get("text") or "KYROS update").strip()[:160]
        return _run_argv([exe, text], timeout=3.0)
    if action == "notify":
        title = str(params.get("title") or "KYROS Study Reminder").strip()[:100]
        content = str(params.get("content") or "").strip()[:300]
        nid = str(params.get("id") or "kyros_reminder").strip()[:40]
        return _run_argv([exe, "--id", nid, "--title", title, "--content", content], timeout=3.5)
    if action == "tts_speak":
        text = str(params.get("text") or "").strip()[:500]
        if not text:
            return {"ok": False, "exit_code": 1, "stdout": "", "stderr": "Text is required for speech."}
        return _run_argv([exe, text], timeout=6.0)
    if action == "brightness":
        level = max(0, min(255, int(params.get("level", 128))))
        return _run_argv([exe, str(level)], timeout=3.0)
    if action == "volume":
        stream = str(params.get("stream") or "music")
        if stream not in ("alarm", "call", "music", "notification", "ring", "system"):
            return {"ok": False, "exit_code": 1, "stdout": "", "stderr": f"Invalid audio stream: {stream}"}
        vol = max(0, min(15, int(params.get("volume", 5))))
        return _run_argv([exe, stream, str(vol)], timeout=3.0)
    return {"ok": False, "exit_code": 1, "stdout": "", "stderr": "Unhandled Termux:API action."}


# ---------------------------------------------------------------------------
# Strict Allowlisted Termux & Workspace Command Execution
# ---------------------------------------------------------------------------
READ_ONLY_ACTIONS = {
    "pwd",
    "ls_dir",
    "read_file",
    "git_status",
    "git_log",
    "git_diff_stat",
    "git_branch",
    "disk_usage",
    "system_info",
}

APPROVAL_REQUIRED_ACTIONS = {
    "write_file",
    "delete_file",
    "make_dir",
    "run_tests",
}


def inspect_command_plan(
    action: str, params: Dict[str, Any], roots: List[Path]
) -> Dict[str, Any]:
    """Validate an allowlisted command action and classify whether approval is required."""
    if action not in READ_ONLY_ACTIONS and action not in APPROVAL_REQUIRED_ACTIONS:
        raise PermissionError(
            f"Action '{action}' is not in the KYROS command allowlist. Unrestricted shell execution is blocked."
        )

    target_raw = str(params.get("path") or ".")
    resolved = resolve_safe_path(target_raw, roots)

    if action in READ_ONLY_ACTIONS:
        return {
            "action": action,
            "requires_approval": False,
            "resolved_path": str(resolved),
            "summary": f"Run safe read-only action '{action}'",
            "consequence": "Read-only inspection inside approved workspace.",
        }

    if action == "delete_file":
        if not resolved.exists():
            raise FileNotFoundError(f"File not found: {resolved}")
        if resolved.is_dir():
            raise PermissionError("Recursive directory deletion is blocked. Only single workspace files can be deleted.")
        return {
            "action": action,
            "requires_approval": True,
            "resolved_path": str(resolved),
            "summary": f"Delete file {resolved.name}",
            "consequence": f"Permanently deletes {resolved} inside workspace.",
        }

    if action == "write_file":
        exists = resolved.exists()
        byte_count = len(str(params.get("content") or "").encode("utf-8"))
        return {
            "action": action,
            "requires_approval": True,
            "resolved_path": str(resolved),
            "summary": f"{'Overwrite' if exists else 'Create'} file {resolved.name}",
            "consequence": f"{'Overwrites existing' if exists else 'Creates new'} file at {resolved} ({byte_count} bytes).",
        }

    if action == "make_dir":
        return {
            "action": action,
            "requires_approval": True,
            "resolved_path": str(resolved),
            "summary": f"Create directory {resolved.name}",
            "consequence": f"Creates folder at {resolved}.",
        }

    return {
        "action": action,
        "requires_approval": True,
        "resolved_path": str(resolved),
        "summary": "Run Python unit tests inside workspace",
        "consequence": f"Executes `python3 -m unittest` inside {resolved}.",
    }


def execute_allowlisted_command(
    action: str, params: Dict[str, Any], roots: List[Path]
) -> Dict[str, Any]:
    """Execute a previously validated allowlisted action with shell=False and path containment."""
    plan = inspect_command_plan(action, params, roots)
    target = Path(plan["resolved_path"])

    if action == "pwd":
        return {
            "ok": True,
            "exit_code": 0,
            "duration_ms": 1,
            "stdout": "\n".join(str(r) for r in roots),
            "stderr": "",
            "argv": ["pwd"],
        }

    if action == "ls_dir":
        if not target.is_dir():
            return {"ok": False, "exit_code": 1, "duration_ms": 1, "stdout": "", "stderr": f"Not a directory: {target}", "argv": ["ls"]}
        entries = []
        for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:120]:
            if is_sensitive_path(child):
                continue
            kind = "DIR " if child.is_dir() else "FILE"
            size = "-" if child.is_dir() else f"{child.stat().st_size}B"
            entries.append(f"{kind}  {size:>8}  {child.name}")
        return {
            "ok": True,
            "exit_code": 0,
            "duration_ms": 2,
            "stdout": "\n".join(entries) or "(empty directory)",
            "stderr": "",
            "argv": ["ls", str(target)],
        }

    if action == "read_file":
        if not target.is_file():
            return {"ok": False, "exit_code": 1, "duration_ms": 1, "stdout": "", "stderr": f"File not found: {target}", "argv": ["cat"]}
        raw = target.read_bytes()
        text = redact_secrets(raw[:32768].decode("utf-8", "replace"))
        return {
            "ok": True,
            "exit_code": 0,
            "duration_ms": 2,
            "stdout": text,
            "stderr": "" if len(raw) <= 32768 else "(truncated at 32 KB)",
            "truncated": len(raw) > 32768,
            "argv": ["cat", str(target)],
        }

    if action == "git_status":
        repo_dir = target if target.is_dir() else target.parent
        return _run_argv(["git", "-C", str(repo_dir), "status", "--short", "--branch"], timeout=6.0)

    if action == "git_log":
        repo_dir = target if target.is_dir() else target.parent
        limit = max(1, min(20, int(params.get("limit", 8))))
        return _run_argv(["git", "-C", str(repo_dir), "log", f"-n{limit}", "--oneline"], timeout=6.0)

    if action == "git_diff_stat":
        repo_dir = target if target.is_dir() else target.parent
        return _run_argv(["git", "-C", str(repo_dir), "diff", "--stat"], timeout=6.0)

    if action == "git_branch":
        repo_dir = target if target.is_dir() else target.parent
        return _run_argv(["git", "-C", str(repo_dir), "branch", "--list"], timeout=6.0)

    if action == "disk_usage":
        probe = "/data" if Path("/data").exists() else str(roots[0])
        return _run_argv(["df", "-h", probe], timeout=4.0)

    if action == "system_info":
        u = _run_argv(["uname", "-a"], timeout=3.0)
        py = _run_argv(["python3", "--version"], timeout=3.0)
        return {
            "ok": u["ok"] and py["ok"],
            "exit_code": 0 if (u["ok"] and py["ok"]) else 1,
            "duration_ms": u["duration_ms"] + py["duration_ms"],
            "stdout": f"{u['stdout'].strip()}\n{py['stdout'].strip()}",
            "stderr": (u["stderr"] + "\n" + py["stderr"]).strip(),
            "argv": ["uname -a", "python3 --version"],
        }

    if action == "write_file":
        content = str(params.get("content") or "")
        if len(content.encode("utf-8")) > 256_000:
            return {"ok": False, "exit_code": 1, "duration_ms": 1, "stdout": "", "stderr": "File write limited to 256 KB.", "argv": ["write_file"]}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {
            "ok": True,
            "exit_code": 0,
            "duration_ms": 2,
            "stdout": f"Wrote {len(content.encode('utf-8'))} bytes to {target}",
            "stderr": "",
            "argv": ["write_file", str(target)],
        }

    if action == "delete_file":
        target.unlink()
        return {
            "ok": True,
            "exit_code": 0,
            "duration_ms": 2,
            "stdout": f"Deleted {target}",
            "stderr": "",
            "argv": ["unlink", str(target)],
        }

    if action == "make_dir":
        target.mkdir(parents=True, exist_ok=True)
        return {
            "ok": True,
            "exit_code": 0,
            "duration_ms": 2,
            "stdout": f"Directory ready: {target}",
            "stderr": "",
            "argv": ["mkdir", str(target)],
        }

    if action == "run_tests":
        cwd = target if target.is_dir() else target.parent
        return _run_argv(["python3", "-m", "unittest", "discover", "-s", "tests"], cwd=cwd, timeout=30.0)

    return {"ok": False, "exit_code": 1, "duration_ms": 1, "stdout": "", "stderr": "Unsupported action.", "argv": []}
