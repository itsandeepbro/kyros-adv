/** KYROS V1 Frontend Entrypoint */

import { apiJson, setAuthHooks, setCsrfToken } from "./api.js";
import { initChat, syncChatSettings } from "./chat.js";
import { initMore, refreshDeviceTelemetry } from "./more.js";
import { initNavigation, onTabChange, setConnectionBadge, toast } from "./nav.js";
import { applyTheme, initOrb } from "./orb.js";
import { initStudy } from "./study.js";

const unlockSheet = document.getElementById("unlockSheet");
const pairInput = document.getElementById("pairCodeInput");
const pairErr = document.getElementById("pairError");

let booted = false;

async function bootstrapApp() {
  if (booted) return;
  const setRes = await apiJson("/api/settings");
  const settings = setRes.settings || {};

  applyTheme(settings.theme_index || 0);

  syncChatSettings(settings);
  await initChat();
  const studyData = await initStudy(settings.study_class || "10");
  await initMore(settings);
  await updateHomeBrief(studyData);
  onTabChange(async (tab) => {
    if (tab === "home") {
      try {
        const s = await apiJson(`/api/study?class=${encodeURIComponent(settings.study_class || "10")}`);
        await updateHomeBrief(s);
      } catch {}
    }
  });
  booted = true;
}

async function updateHomeBrief(studyData) {
  try {
    const dev = await refreshDeviceTelemetry();
    const st = studyData?.stats || {};
    const ram = dev?.ram || {};
    const availGb = typeof ram.available_bytes === "number" ? `${(ram.available_bytes / 1024 ** 3).toFixed(1)} GB free RAM` : "RAM checked";
    document.getElementById("briefSummary").textContent = `${st.open_tasks || 0} open tasks · ${st.due_revisions || 0} due revisions · ${availGb}`;
    document.getElementById("briefBody").textContent =
      `Class ${studyData?.class_level || "10"}: ${st.completed_chapters || 0}/${st.total_chapters || 0} chapters completed (${st.progress_percent || 0}%). ` +
      `Termux backend bound strictly to 127.0.0.1 with allowlisted command safety.`;
  } catch {}
}

function showUnlockGate() {
  unlockSheet.classList.add("open");
  pairInput.focus();
}

async function checkAuthAndBoot() {
  setAuthHooks({
    unauthorized: showUnlockGate,
    statusChange: setConnectionBadge,
  });
  initNavigation();
  initOrb(async (nextIdx) => {
    try {
      await apiJson("/api/settings", { method: "PUT", body: { theme_index: nextIdx } });
    } catch {}
  });

  try {
    const st = await apiJson("/api/auth/status");
    if (st.authenticated) {
      setCsrfToken(st.csrf_token || "");
      setConnectionBadge("ok", "Termux live");
      await bootstrapApp();
    } else {
      setConnectionBadge("amber", "Locked");
      showUnlockGate();
    }
  } catch {
    setConnectionBadge("bad", "Termux offline");
    showUnlockGate();
  }
}

document.getElementById("pairSubmitBtn").addEventListener("click", async () => {
  pairErr.hidden = true;
  try {
    const res = await apiJson("/api/auth/pair", {
      method: "POST",
      body: { pairing_code: pairInput.value.trim() },
    });
    setCsrfToken(res.csrf_token || "");
    unlockSheet.classList.remove("open");
    pairInput.value = "";
    setConnectionBadge("ok", "Termux live");
    toast("Session unlocked");
    await bootstrapApp();
  } catch (err) {
    pairErr.textContent = err.message;
    pairErr.hidden = false;
  }
});

pairInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    document.getElementById("pairSubmitBtn").click();
  }
});

checkAuthAndBoot();
