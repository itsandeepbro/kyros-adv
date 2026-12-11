# KYROS V1 — Termux-Native Personal Assistant

A fresh, standalone Termux-native build of **KYROS** combining the approved **Liquid Glass** UI (`kyros-liquid-glass` visual design) with a zero-dependency Python standard-library backend, SQLite persistence, Gemini streaming + grounded web research, a full Study Command Center, and allowlisted Termux / `Termux:API` automation.

No React build, Node server, or Android APK is required to run and test KYROS V1 in Termux.

---

## Requirements in Termux

1. **Python 3.10+** (`pkg install python -y`)
2. **Git** (`pkg install git -y`) — optional, for `git status` / `git log` tools
3. **Termux:API** (`pkg install termux-api -y` + the Android **Termux:API** companion app) — optional, needed for `termux-battery-status`, `termux-notification`, `termux-clipboard-*`, and `termux-tts-speak`

No `pip install` or `npm install` is needed.

---

## Quick Start in Termux

```bash
cd ~/kyros-v1
python3 -m backend.server
```

1. Look at the **8-character Pairing Code** printed in your Termux terminal (e.g. `ABCD-2345`).
2. Open your Android browser to:
   ```text
   http://127.0.0.1:8765
   ```
3. Enter the pairing code to unlock your browser session (`HttpOnly` cookie + CSRF header, bound strictly to `127.0.0.1`).
4. Open **More -> AI & API Keys** to save your **Gemini API Key** (stored on the backend in `data/secrets.json` with `0600` permissions — never stored in browser `localStorage` or backups).

---

## Importing Your Existing `study.db` (Read-Only Safe)

If you have an existing SQLite `study.db` inside Termux or `/sdcard`:

```bash
# 1. Inspect tables safely without modifying the original database
python3 -m backend.study_importer --inspect /path/to/study.db

# 2. Import subjects, chapters, tasks, and tests safely read-only
python3 -m backend.study_importer --import-db /path/to/study.db
```

You can also inspect and import directly in the UI under **Study -> Reminders & DB**.

---

## Running Tests

```bash
cd ~/kyros-v1
python3 -m unittest discover -s tests -v
```

---

## Security Design

- Server binds strictly to **`127.0.0.1`** (never `0.0.0.0`) with cross-origin requests blocked.
- Every `/api/*` request requires pairing authentication (`HttpOnly; SameSite=Strict` cookie + `X-KYROS-CSRF`, or `Bearer` token from `data/.bridge_token`).
- API keys live strictly backend-side in `data/secrets.json` (`0600`) or environment variables (`GEMINI_API_KEY`) and are never included in settings/backup JSON.
- **No arbitrary AI shell execution:** only allowlisted commands with `shell=False` and `Path.resolve()` containment inside approved workspace roots (`KYROS_WORKSPACES`).
- Destructive operations (`delete_file`, `write_file`, deleting conversations/projects, brightness/volume changes) always prompt an explicit approval modal before running.

---

## Troubleshooting

| Symptom | Cause & Fix |
| --- | --- |
| Browser shows **Termux offline** | Keep the Termux session running `python3 -m backend.server`. On Xiaomi/MIUI (Redmi Note 9 Pro Max) or Moto G14, disable battery optimization for Termux or run `termux-wake-lock` during active sessions. |
| **Battery says Unavailable / Timed out** | Ensure both `pkg install termux-api` AND the **Termux:API** Android app are installed with permissions granted. |
| **Gemini Research shows "No verified search links"** | Ensure your Gemini key is saved and select a Gemini model (`gemini-2.5-flash` / `gemini-2.5-pro`). |
| **Wake word ("Always-on awareness") unavailable** | Wake word is OFF by default and uses browser `SpeechRecognition` + microphone permission on Android Chrome/WebView. On browsers without `SpeechRecognition`, tap the mic or type directly. |
| **Laggy scrolling on glass cards** | Toggle **More -> Reduced blur mode** ON to disable `backdrop-filter` blur overhead on budget GPUs. |
