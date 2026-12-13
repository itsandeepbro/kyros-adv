/** Live Talk, Offline-Only Termux Speech/TTS Guard, and Hands-Free "KYROS" Wake Word Engine. */

import { apiJson } from "./api.js";
import { toast } from "./nav.js";
import { setOrbState } from "./orb.js";

const WAKE_WORD_PREFIX_RE = /^(?:(?:hey|ok|okay|hi|hello|yo)\s+)?(kyros|kairos|kairo|chaos|cyrus)\b[\s,.:;-]*(.*)$/i;
const WAKE_WORD_INLINE_RE = /\b(kyros|kairos|kairo|chaos|cyrus)\b[\s,.:;-]*(.*)$/i;

let voiceSettings = {};
let sendHandler = null;
let liveTalkActive = false;
let liveTalkAbort = false;

let wakeActive = false;
let wakeBusy = false;
let wakeRecognition = null;
let wakeStream = null;
let lastWakeTriggerAt = 0;
let activeAudio = null;

export function configureVoice({ settings, onSendQuery }) {
  if (settings) voiceSettings = settings;
  if (onSendQuery) sendHandler = onSendQuery;
  refreshVoiceIndicators();
}

export function sanitizeSpeechText(raw) {
  return String(raw || "")
    .replace(/```[\s\S]*?```/g, " code block omitted. ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/https?:\/\/\S+/g, "")
    .replace(/[#*_~>|]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function isOfflineSpeechMode(forceOfflineFallback = false) {
  const mode = voiceSettings.voice_engine_mode || "auto";
  if (mode === "force_termux") return true;
  if (mode === "browser_only") return false;
  // Default 'auto': use Termux Speech & TTS ONLY when offline
  return forceOfflineFallback || !navigator.onLine;
}

export function matchWakeWord(transcript) {
  const clean = String(transcript || "").trim();
  if (!clean) return { matched: false, command: "" };
  const pre = clean.match(WAKE_WORD_PREFIX_RE);
  if (pre) return { matched: true, command: (pre[2] || "").trim() };
  const inl = clean.match(WAKE_WORD_INLINE_RE);
  if (inl) return { matched: true, command: (inl[2] || "").trim() };
  return { matched: false, command: clean };
}

function pickNaturalVoice() {
  if (!("speechSynthesis" in window)) return null;
  const voices = window.speechSynthesis.getVoices() || [];
  return (
    voices.find((v) => /en[-_]?IN/i.test(v.lang) && /natural|neural|prabhat|rishi|heera/i.test(v.name)) ||
    voices.find((v) => /en[-_]?IN/i.test(v.lang)) ||
    voices.find((v) => /en[-_](GB|US)/i.test(v.lang) && /natural|neural/i.test(v.name)) ||
    voices.find((v) => /^en/i.test(v.lang)) ||
    null
  );
}

function speakBrowser(cleanText) {
  return new Promise((resolve) => {
    if (!("speechSynthesis" in window)) {
      resolve(false);
      return;
    }
    try {
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(cleanText.slice(0, 750));
      const voice = pickNaturalVoice();
      if (voice) utter.voice = voice;
      utter.lang = voice?.lang || "en-IN";
      utter.rate = 1.02;
      utter.pitch = 0.98;
      let done = false;
      const finish = (ok) => {
        if (done) return;
        done = true;
        clearTimeout(guard);
        resolve(ok);
      };
      // Safety timer in case mobile WebView skips onend
      const estMs = Math.min(24000, Math.max(3500, cleanText.length * 85));
      const guard = setTimeout(() => finish(true), estMs);
      utter.onend = () => finish(true);
      utter.onerror = () => finish(false);
      window.speechSynthesis.speak(utter);
    } catch {
      resolve(false);
    }
  });
}

function playAudioBase64(b64, mimeType = "audio/mpeg") {
  return new Promise((resolve) => {
    try {
      stopSpeaking();
      const audio = new Audio(`data:${mimeType};base64,${b64}`);
      activeAudio = audio;
      const done = (ok) => {
        if (activeAudio === audio) activeAudio = null;
        resolve(ok);
      };
      audio.onended = () => done(true);
      audio.onerror = () => done(false);
      audio.play().catch(() => done(false));
    } catch {
      resolve(false);
    }
  });
}

export async function speakResponse(rawText, { forceSpeak = false } = {}) {
  if (!forceSpeak && !voiceSettings.voice_response) return false;
  const clean = sanitizeSpeechText(rawText);
  if (!clean) return false;

  const mode = voiceSettings.voice_engine_mode || "auto";
  if (mode === "browser_only") {
    return await speakBrowser(clean);
  }

  try {
    const res = await apiJson("/api/tts", {
      method: "POST",
      body: { text: clean, client_online: navigator.onLine },
    });
    if (res.audio_base64) {
      const played = await playAudioBase64(res.audio_base64, res.mime_type || "audio/mpeg");
      if (played) return true;
    }
    if (res.fallback === "browser" || !res.ok) {
      return await speakBrowser(clean);
    }
    return Boolean(res.ok);
  } catch {
    return await speakBrowser(clean);
  }
}

export function stopSpeaking() {
  if (activeAudio) {
    try {
      activeAudio.pause();
      activeAudio.src = "";
    } catch {}
    activeAudio = null;
  }
  if ("speechSynthesis" in window) {
    try { window.speechSynthesis.cancel(); } catch {}
  }
}

async function runOfflineStt(timeoutMs) {
  const res = await apiJson("/api/stt", {
    method: "POST",
    body: { client_online: navigator.onLine, timeout: Math.round(timeoutMs / 1000) },
  });
  if (!res.ok) {
    throw new Error(res.error || "Offline speech recognition unavailable.");
  }
  return { ok: true, text: res.text || "", engine: res.source || "termux-stt" };
}

export async function captureVoiceTurn({ onInterim = null, timeoutMs = 15000 } = {}) {
  stopSpeaking();
  const mode = voiceSettings.voice_engine_mode || "auto";
  if (isOfflineSpeechMode()) {
    return await runOfflineStt(timeoutMs);
  }

  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) {
    if (mode === "browser_only") {
      throw new Error("Browser SpeechRecognition is unsupported on this browser.");
    }
    return await runOfflineStt(timeoutMs);
  }

  return await new Promise((resolve, reject) => {
    const rec = new SR();
    rec.lang = "en-IN";
    rec.interimResults = true;
    rec.continuous = false;
    let finalBuf = "";
    let settled = false;

    const timer = setTimeout(() => {
      if (!settled) {
        try { rec.stop(); } catch {}
      }
    }, timeoutMs);

    rec.onresult = (ev) => {
      let interim = "";
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const piece = ev.results[i][0]?.transcript || "";
        if (ev.results[i].isFinal) finalBuf += ` ${piece}`;
        else interim += piece;
      }
      if (onInterim) onInterim((finalBuf + " " + interim).trim());
    };

    rec.onerror = async (e) => {
      if (settled) return;
      const fallbackErrs = new Set(["network", "not-allowed", "service-not-allowed", "audio-capture"]);
      if (fallbackErrs.has(e.error) && mode !== "browser_only") {
        settled = true;
        clearTimeout(timer);
        try {
          resolve(await runOfflineStt(timeoutMs));
        } catch (err) {
          reject(err);
        }
        return;
      }
      settled = true;
      clearTimeout(timer);
      if (e.error === "no-speech" || e.error === "aborted") {
        resolve({ ok: false, text: "", engine: "browser" });
      } else {
        reject(new Error(`Speech recognition error: ${e.error}`));
      }
    };

    rec.onend = () => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      const out = finalBuf.trim();
      resolve({ ok: Boolean(out), text: out, engine: "browser" });
    };

    try {
      rec.start();
    } catch (err) {
      settled = true;
      clearTimeout(timer);
      reject(err);
    }
  });
}

// ---------- Live Talk Continuous Hands-Free Mode ----------
function setLiveTalkUI(active, stateText = "", transcriptText = "") {
  const bar = document.getElementById("liveTalkBar");
  const homeBtn = document.getElementById("homeLiveTalkBtn");
  const chatBtn = document.getElementById("chatLiveBtn");
  const st = document.getElementById("liveTalkState");
  const eng = document.getElementById("liveTalkEngine");
  const tr = document.getElementById("liveTalkTranscript");

  if (bar) bar.hidden = !active;
  if (homeBtn) homeBtn.setAttribute("aria-pressed", String(active));
  if (chatBtn) chatBtn.setAttribute("aria-pressed", String(active));
  if (st && stateText) st.textContent = stateText;
  if (eng) {
    eng.textContent = isOfflineSpeechMode()
      ? "Engine: Termux Speech + TTS (Offline)"
      : "Engine: Browser Speech (Online · Auto Termux offline)";
  }
  if (tr && transcriptText) tr.textContent = transcriptText;
}

export function stopLiveTalk() {
  liveTalkAbort = true;
  liveTalkActive = false;
  stopSpeaking();
  setLiveTalkUI(false);
  setOrbState("idle");
}

export async function startLiveTalk() {
  if (liveTalkActive) return;
  if (!sendHandler) {
    toast("Chat handler not ready yet");
    return;
  }

  // Temporarily pause passive wake listener while full Live Talk owns the mic
  const resumeWakeAfter = wakeActive;
  if (wakeActive) pauseWakeListenerOnly();

  liveTalkActive = true;
  liveTalkAbort = false;
  setLiveTalkUI(true, "Live Talk Starting…", "Speak naturally — say 'stop live talk' to finish.");

  while (liveTalkActive && !liveTalkAbort) {
    try {
      setOrbState("listening");
      setLiveTalkUI(true, "Listening…", "Waiting for your voice…");
      const cap = await captureVoiceTurn({
        onInterim: (txt) => {
          if (txt) setLiveTalkUI(true, "Listening…", `Hearing: "${txt}"`);
        },
        timeoutMs: 14000,
      });
      if (!liveTalkActive || liveTalkAbort) break;
      if (!cap.ok || !cap.text) continue;

      const heard = cap.text.trim();
      if (/^(?:stop|exit|end|quit)\s*(?:live\s*talk|listening)?$/i.test(heard)) {
        setLiveTalkUI(true, "Ending Live Talk", heard);
        await speakResponse("Stopping live talk.", { forceSpeak: true });
        break;
      }

      setLiveTalkUI(true, "Thinking…", `You: "${heard}"`);
      setOrbState("thinking");
      const replyObj = await sendHandler(heard, { fromVoice: true, suppressAutoSpeak: true });
      if (!liveTalkActive || liveTalkAbort) break;

      const replyText = replyObj?.text || replyObj?.error || "Done.";
      setLiveTalkUI(true, "Speaking…", replyText.slice(0, 140));
      setOrbState("speaking");
      await speakResponse(replyText, { forceSpeak: true });
      await new Promise((r) => setTimeout(r, 250));
    } catch (err) {
      setLiveTalkUI(true, "Voice Notice", err.message || "Voice turn failed.");
      setOrbState("error");
      toast(err.message || "Live Talk error");
      break;
    }
  }

  stopLiveTalk();
  if (resumeWakeAfter) startWakeWord();
}

export function toggleLiveTalk() {
  if (liveTalkActive) stopLiveTalk();
  else startLiveTalk();
}

// ---------- Hands-Free "KYROS" Wake Word (OFF by default) ----------
function setWakeUI(checked, statusText) {
  const sw = document.getElementById("wakeSwitch");
  const st = document.getElementById("wakeStatusText");
  const qBtn = document.getElementById("homeWakeQuickBtn");
  if (sw) sw.setAttribute("aria-checked", String(checked));
  if (st) st.textContent = statusText;
  if (qBtn) {
    qBtn.setAttribute("aria-pressed", String(checked));
    qBtn.textContent = checked ? '👂 Listening for "KYROS"' : "👂 Hey KYROS: Off";
  }
}

function pauseWakeListenerOnly() {
  if (wakeRecognition) {
    try {
      wakeRecognition.onend = null;
      wakeRecognition.stop();
    } catch {}
    wakeRecognition = null;
  }
}

export function stopWakeWord() {
  wakeActive = false;
  wakeBusy = false;
  pauseWakeListenerOnly();
  if (wakeStream) {
    wakeStream.getTracks().forEach((tr) => tr.stop());
    wakeStream = null;
  }
  setWakeUI(false, 'Say "KYROS" for hands-free listen & reply · Off');
}

async function handleWakeActivation(inlineCmd) {
  if (wakeBusy || !wakeActive) return;
  wakeBusy = true;
  pauseWakeListenerOnly();

  try {
    setOrbState("listening");
    let query = inlineCmd.trim();
    if (!query) {
      toast('Heard "KYROS" — speak your command');
      await speakResponse("Listening.", { forceSpeak: true });
      const cap = await captureVoiceTurn({ timeoutMs: 11000 });
      query = (cap.text || "").trim();
    }
    if (!query) {
      setOrbState("idle");
      return;
    }
    setOrbState("thinking");
    if (sendHandler) {
      const res = await sendHandler(query, { fromVoice: true, suppressAutoSpeak: true });
      const answer = res?.text || res?.error || "Done.";
      setOrbState("speaking");
      await speakResponse(answer, { forceSpeak: true });
    }
  } catch (err) {
    setOrbState("error");
    toast(err.message || "Wake command failed");
  } finally {
    wakeBusy = false;
    setOrbState("idle");
    if (wakeActive && !liveTalkActive) {
      setTimeout(() => bootWakeRecognizer(), 320);
    }
  }
}

function bootWakeRecognizer() {
  if (!wakeActive || wakeBusy || liveTalkActive) return;
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return;

  const rec = new SR();
  wakeRecognition = rec;
  rec.lang = "en-IN";
  rec.continuous = true;
  rec.interimResults = true;

  rec.onresult = (ev) => {
    if (!wakeActive || wakeBusy) return;
    for (let i = ev.resultIndex; i < ev.results.length; i++) {
      if (!ev.results[i].isFinal) continue;
      const text = (ev.results[i][0]?.transcript || "").trim();
      const matched = matchWakeWord(text);
      if (matched.matched) {
        const now = Date.now();
        if (now - lastWakeTriggerAt < 1800) return;
        lastWakeTriggerAt = now;
        handleWakeActivation(matched.command);
        return;
      }
    }
  };

  rec.onerror = (e) => {
    if (e.error === "not-allowed" || e.error === "service-not-allowed") {
      stopWakeWord();
      setWakeUI(false, "Microphone permission denied");
      return;
    }
    if (e.error === "network") {
      stopWakeWord();
      setWakeUI(false, "Offline: use Live Talk (Termux Speech) for offline voice");
      toast("Passive browser wake-word requires online speech service; use Live Talk for offline Termux STT.");
    }
  };

  rec.onend = () => {
    if (wakeActive && !wakeBusy && !liveTalkActive) {
      setTimeout(bootWakeRecognizer, 420);
    }
  };

  try {
    rec.start();
  } catch {}
}

export async function startWakeWord() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!navigator.mediaDevices?.getUserMedia || !SR) {
    setWakeUI(false, "Unavailable: browser SpeechRecognition not supported");
    toast("Browser SpeechRecognition unsupported here; use Live Talk offline.");
    return false;
  }
  setWakeUI(true, "Requesting microphone permission…");
  try {
    if (!wakeStream) {
      wakeStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    }
  } catch {
    stopWakeWord();
    setWakeUI(false, "Microphone permission denied");
    toast("Microphone permission denied");
    return false;
  }

  wakeActive = true;
  setWakeUI(true, 'Listening for "KYROS" (hands-free reply)');
  bootWakeRecognizer();
  return true;
}

export function isWakeActive() {
  return wakeActive;
}

export function refreshVoiceIndicators() {
  const sum = document.getElementById("voiceEngineSummary");
  if (!sum) return;
  const mode = voiceSettings.voice_engine_mode || "auto";
  if (mode === "force_termux") {
    sum.textContent = "Force Termux Speech & TTS (even online)";
  } else if (mode === "browser_only") {
    sum.textContent = "Browser Web Speech only";
  } else {
    sum.textContent = navigator.onLine
      ? "Auto · Browser online / Termux Speech & TTS offline"
      : "Auto (Currently Offline · Termux Speech & TTS active)";
  }
}

window.addEventListener("online", refreshVoiceIndicators);
window.addEventListener("offline", refreshVoiceIndicators);
