/** KYROS V1 Frontend Entrypoint */

import { apiJson, setAuthHooks, setCsrfToken } from "./api.js";
import { initChat, openConversation, syncChatSettings } from "./chat.js";
import { initMore, refreshDeviceTelemetry } from "./more.js";
import { goTab, initNavigation, onTabChange, setConnectionBadge, toast } from "./nav.js";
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
  await updateHomeLiveChats();
  await updateHomeLivePreview();
  onTabChange(async (tab) => {
    if (tab === "home") {
      updateHomeLivePreview();
      updateHomeLiveChats();
      try {
        const s = await apiJson(`/api/study?class=${encodeURIComponent(settings.study_class || "10")}`);
        await updateHomeBrief(s);
      } catch {}
    }
  });
  setInterval(() => {
    if (!document.hidden) updateHomeLivePreview();
  }, 2500);
  booted = true;
}

async function updateHomeLivePreview() {
  try {
    const res = await fetch("/api/hud/state", { cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json();
    const yEl = document.getElementById("homePreviewYou");
    const kEl = document.getElementById("homePreviewKyros");
    const isWake = ["WAKE", "LISTENING", "EXECUTING"].includes(String(data.mode || "").toUpperCase());
    document.body.classList.toggle("neon-wake", isWake);
    if (yEl && data.you) yEl.textContent = data.you;
    if (kEl && data.kyros) kEl.textContent = data.kyros;
  } catch {}
}

async function updateHomeLiveChats() {
  const host = document.getElementById("homeLiveChats");
  if (!host) return;
  try {
    const res = await apiJson("/api/conversations");
    const convs = (res.conversations || []).slice(0, 6);
    host.innerHTML = "";
    if (!convs.length) {
      host.innerHTML = `<div class="small muted">No live chats yet — hold to open Chat.</div>`;
      return;
    }
    convs.forEach((c) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "home-chat-item glass";
      const left = document.createElement("div");
      left.style.minWidth = "0";
      const title = document.createElement("b");
      title.style.display = "block";
      title.style.fontSize = "13px";
      title.textContent = c.title || "Untitled Chat";
      const sub = document.createElement("span");
      sub.className = "small muted";
      sub.textContent = `${c.model_id || "kyros"} • ${c.message_count || 0} msgs`;
      left.append(title, sub);
      const pill = document.createElement("span");
      pill.className = "badge-mini";
      pill.textContent = c.pinned ? "★ Open" : "Open →";
      btn.append(left, pill);
      btn.addEventListener("click", async () => {
        goTab("chat");
        await openConversation(c.id);
      });
      host.appendChild(btn);
    });
  } catch {}
}

async function updateHomeBrief(studyData) {
  try {
    const dev = await refreshDeviceTelemetry();
    const st = studyData?.stats || {};
    const ram = dev?.ram || {};
    const availGb = typeof ram.available_bytes === "number" ? `${(ram.available_bytes / 1024 ** 3).toFixed(1)} GB free RAM` : "RAM checked";
    document.getElementById("briefSummary").textContent = `${st.open_tasks || 0} tasks · ${st.completed_chapters || 0}/${st.total_chapters || 0} chapters · ${availGb}`;
    const br = await apiJson("/api/briefing");
    const newsEl = document.getElementById("briefNewsList");
    const tasksEl = document.getElementById("briefTasksList");
    if (newsEl) {
      newsEl.innerHTML = "";
      if ((br.news || []).length) {
        br.news.forEach((n) => {
          const d = document.createElement("div");
          d.style.marginBottom = "4px";
          d.textContent = "• " + n.title;
          newsEl.appendChild(d);
        });
      } else {
        newsEl.textContent = "Offline mode — top news loads when internet is connected.";
      }
    }
    if (tasksEl) {
      tasksEl.innerHTML = "";
      if ((br.tasks || []).length) {
        br.tasks.forEach((t) => {
          const d = document.createElement("div");
          d.style.marginBottom = "4px";
          d.textContent = "• " + t.title + (t.due_date ? ` (${t.due_date})` : "");
          tasksEl.appendChild(d);
        });
      } else {
        tasksEl.textContent = `Class ${studyData?.class_level || "10"}: No pending tasks right now.`;
      }
    }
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
      setConnectionBadge("ok", "On");
      await bootstrapApp();
    } else {
      setConnectionBadge("amber", "Lock");
      showUnlockGate();
    }
  } catch {
    setConnectionBadge("bad", "Off");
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
    setConnectionBadge("ok", "On");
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

// Top HUD pop-up launcher (HTML & 3D Big Window)
document.getElementById("topHudBtn")?.addEventListener("click", () => {
  if (window.KyrosNative?.openPopup) {
    window.KyrosNative.openPopup();
  } else {
    window.open("/mini?big=1", "_blank");
  }
});

document.getElementById("refreshHomeChatsBtn")?.addEventListener("click", updateHomeLiveChats);

// Hold-to-Open Chat Area (~420ms hold on Hold button or Orb)
function wireHoldToOpenChat(el) {
  if (!el) return;
  let holdTimer = 0;
  const startHold = () => {
    clearTimeout(holdTimer);
    holdTimer = setTimeout(() => {
      goTab("chat");
      document.getElementById("chatInput")?.focus();
      toast("Opened Chat");
    }, 420);
  };
  const cancelHold = () => clearTimeout(holdTimer);
  el.addEventListener("pointerdown", startHold);
  el.addEventListener("pointerup", cancelHold);
  el.addEventListener("pointercancel", cancelHold);
  el.addEventListener("pointerleave", cancelHold);
}
wireHoldToOpenChat(document.getElementById("homeHoldChatBtn"));
wireHoldToOpenChat(document.getElementById("orbWrap"));

checkAuthAndBoot();
