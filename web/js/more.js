/** More tab: Live Device Telemetry, Models, Agents, Tools Runner, Wake Word, and Settings. */

import { apiJson } from "./api.js";
import { handleServerApproval } from "./approval.js";
import { goTab, onTabChange, toast, applyReducedBlur } from "./nav.js";
import { setOrbState } from "./orb.js";
import { sendMessage, syncChatSettings } from "./chat.js";

let currentSettings = {};
let wakeRecognition = null;
let wakeStream = null;
let wakeActive = false;

function formatBytes(b) {
  if (typeof b !== "number" || Number.isNaN(b)) return null;
  if (b >= 1024 ** 3) return `${(b / 1024 ** 3).toFixed(2)} GB`;
  if (b >= 1024 ** 2) return `${(b / 1024 ** 2).toFixed(1)} MB`;
  return `${Math.round(b / 1024)} KB`;
}

export async function refreshDeviceTelemetry() {
  try {
    const d = await apiJson("/api/device");
    const ram = d.ram || {};
    const st = d.storage || {};
    const dev = d.device || {};
    const bat = d.battery || {};

    // RAM
    if (typeof ram.total_bytes === "number") {
      document.getElementById("devRamMain").textContent = `${formatBytes(ram.available_bytes)} / ${formatBytes(ram.total_bytes)}`;
      document.getElementById("devRamBar").style.width = `${Math.min(100, ram.percent_used || 0)}%`;
      document.getElementById("devRamSub").textContent = `${ram.percent_used ?? "?"}% used · /proc/meminfo`;
    } else {
      document.getElementById("devRamMain").textContent = "Unavailable";
      document.getElementById("devRamBar").style.width = "0%";
      document.getElementById("devRamSub").textContent = "RAM details unavailable";
    }

    // Internal Storage
    if (typeof st.total_bytes === "number") {
      document.getElementById("devStoreMain").textContent = `${formatBytes(st.available_bytes)} free / ${formatBytes(st.total_bytes)}`;
      document.getElementById("devStoreBar").style.width = `${Math.min(100, st.percent_used || 0)}%`;
      document.getElementById("devStoreSub").textContent = `${st.percent_used ?? "?"}% used · ${st.mount || "/data"}`;
    } else {
      document.getElementById("devStoreMain").textContent = "Unavailable";
      document.getElementById("devStoreBar").style.width = "0%";
      document.getElementById("devStoreSub").textContent = "Storage unavailable";
    }

    // Model & Android Version
    document.getElementById("devModelMain").textContent = dev.model || dev.platform || "Unavailable";
    document.getElementById("devAndroidSub").textContent = dev.android_version
      ? `Android ${dev.android_version} (SDK ${dev.sdk || "?"}) · ${dev.arch || ""}`
      : `${dev.arch || "Unknown arch"} · Python ${dev.python_version || ""}`;

    // Battery (Termux:API primary, browser getBattery fallback)
    if (bat.available && typeof bat.percentage === "number") {
      document.getElementById("devBatteryMain").textContent = `${bat.percentage}%`;
      document.getElementById("devBatteryBar").style.width = `${Math.min(100, bat.percentage)}%`;
      document.getElementById("devBatterySub").textContent = `${bat.status || "OK"}${bat.temperature ? ` · ${bat.temperature}°C` : ""} · Termux:API`;
    } else if (navigator.getBattery) {
      try {
        const b = await navigator.getBattery();
        const pct = Math.round(b.level * 100);
        document.getElementById("devBatteryMain").textContent = `${pct}%`;
        document.getElementById("devBatteryBar").style.width = `${pct}%`;
        document.getElementById("devBatterySub").textContent = `${b.charging ? "Charging" : "Discharging"} · Browser API`;
      } catch {
        document.getElementById("devBatteryMain").textContent = "Unavailable";
        document.getElementById("devBatterySub").textContent = bat.reason || "Termux:API unavailable";
      }
    } else {
      document.getElementById("devBatteryMain").textContent = "Unavailable";
      document.getElementById("devBatteryBar").style.width = "0%";
      document.getElementById("devBatterySub").textContent = bat.reason || "Battery API unavailable";
    }
    return d;
  } catch (err) {
    document.getElementById("devRamMain").textContent = "Offline";
    document.getElementById("devStoreMain").textContent = "Offline";
    document.getElementById("devRamSub").textContent = err.message;
    document.getElementById("devStoreSub").textContent = "Connect Termux backend";
    return null;
  }
}

export async function refreshModels() {
  const res = await apiJson("/api/models");
  const models = res.models || [];
  const menu = document.getElementById("modelMenu");
  const activeId = res.active_model || "gemini-2.5-flash";
  const activeObj = models.find((m) => m.id === activeId) || models[0];

  if (activeObj) {
    document.getElementById("modelValue").textContent = activeObj.label;
    const badge = document.getElementById("modelStatusBadge");
    badge.textContent = activeObj.available ? "Ready" : "Setup needed";
    badge.className = `badge-mini ${activeObj.available ? "ok" : "warn"}`;
  }

  menu.innerHTML = "";
  models.forEach((m) => {
    const btn = document.createElement("button");
    btn.setAttribute("role", "option");
    btn.setAttribute("aria-checked", String(m.id === activeId));
    const title = document.createElement("span");
    title.className = "grow";
    title.textContent = m.label;
    const meta = document.createElement("span");
    meta.className = "small muted";
    meta.textContent = m.status_text;
    const tick = document.createElement("span");
    tick.className = "tick";
    tick.textContent = "✓";
    btn.append(title, meta, tick);

    btn.addEventListener("click", async () => {
      menu.hidden = true;
      document.getElementById("modelBtn").setAttribute("aria-expanded", "false");
      const updated = await apiJson("/api/settings", {
        method: "PUT",
        body: { active_model: m.id, active_provider: m.provider },
      });
      currentSettings = updated.settings;
      syncChatSettings(currentSettings);
      await refreshModels();
      toast(`Model switched to ${m.label}`);
    });
    menu.appendChild(btn);
  });
}

async function runTool(toolId, params = {}) {
  const outBox = document.getElementById("toolRunOutput");
  outBox.hidden = false;
  outBox.textContent = `Running ${toolId}…`;
  try {
    const res = await apiJson("/api/tools/run", {
      method: "POST",
      body: { tool_id: toolId, params },
    });
    if (res.requires_approval) {
      outBox.textContent = `Awaiting approval for ${res.approval.action}…`;
      await handleServerApproval(res.approval, (execRes) => {
        outBox.textContent = JSON.stringify(execRes, null, 2);
      });
      return;
    }
    outBox.textContent = JSON.stringify(res, null, 2);
    toast(res.ok ? `${toolId} succeeded` : `${toolId} failed`);
  } catch (err) {
    outBox.textContent = `Error: ${err.message}`;
    toast(err.message);
  }
}

function openInspector(title, buildFn) {
  document.getElementById("inspTitle").textContent = title;
  const body = document.getElementById("inspBody");
  body.innerHTML = "";
  buildFn(body);
  document.getElementById("inspectorSheet").classList.add("open");
}

export async function refreshAgentsAndTools() {
  const [agRes, toolRes] = await Promise.all([apiJson("/api/agents"), apiJson("/api/tools")]);
  const agents = agRes.agents || [];
  const tools = toolRes.tools || [];
  const activeAgent = currentSettings.active_agent || "maya";

  const grid = document.getElementById("agentGrid");
  grid.innerHTML = "";
  agents.forEach((ag) => {
    const card = document.createElement("button");
    card.className = "agent-card glass";
    card.setAttribute("aria-pressed", String(ag.id === activeAgent));

    const face = document.createElement("span");
    face.className = "agent-face";
    face.textContent = ag.badge;

    const name = document.createElement("b");
    name.style.display = "block";
    name.style.marginTop = "10px";
    name.style.fontSize = "14.5px";
    name.textContent = ag.name;

    const role = document.createElement("span");
    role.className = "small muted";
    role.style.display = "block";
    role.textContent = ag.role;

    const st = document.createElement("span");
    st.className = `badge-mini ${ag.available ? "ok" : "warn"}`;
    st.style.marginTop = "8px";
    st.textContent = ag.status_text;

    card.append(face, name, role, st);
    card.addEventListener("click", () => {
      openInspector(`${ag.name} · ${ag.role}`, (body) => {
        const desc = document.createElement("p");
        desc.className = "small muted";
        desc.textContent = ag.description;

        const useBtn = document.createElement("button");
        useBtn.className = "btn-primary";
        useBtn.textContent = ag.id === currentSettings.active_agent ? "Currently Active Agent" : `Switch Active Agent to ${ag.name}`;
        useBtn.addEventListener("click", async () => {
          const updated = await apiJson("/api/settings", { method: "PUT", body: { active_agent: ag.id } });
          currentSettings = updated.settings;
          syncChatSettings(currentSettings);
          document.getElementById("inspectorSheet").classList.remove("open");
          await refreshAgentsAndTools();
          toast(`${ag.name} active`);
        });

        const h = document.createElement("div");
        h.className = "section-title";
        h.textContent = `Assigned Tools (${ag.tools.length})`;

        const tlist = document.createElement("div");
        tlist.className = "list-card glass";
        ag.tools.forEach((t) => {
          const row = document.createElement("div");
          row.className = "tool-row";
          const info = document.createElement("div");
          info.className = "grow";
          const tb = document.createElement("b");
          tb.textContent = t.name;
          const ts = document.createElement("span");
          ts.className = "small muted";
          ts.style.display = "block";
          ts.textContent = `${t.status_text} · ${t.description}`;
          info.append(tb, ts);
          const rbtn = document.createElement("button");
          rbtn.className = "btn-soft";
          rbtn.textContent = "Run";
          rbtn.disabled = !t.available;
          rbtn.addEventListener("click", () => {
            document.getElementById("inspectorSheet").classList.remove("open");
            runTool(t.id, t.params_hint || {});
          });
          row.append(info, rbtn);
          tlist.appendChild(row);
        });

        body.append(desc, useBtn, h, tlist);
      });
    });
    grid.appendChild(card);
  });

  const toolsWrap = document.getElementById("toolsList");
  toolsWrap.innerHTML = "";
  tools.forEach((t) => {
    const row = document.createElement("div");
    row.className = "tool-row";

    const info = document.createElement("div");
    info.className = "grow";
    const b = document.createElement("b");
    b.style.fontSize = "14px";
    b.textContent = `${t.name} `;
    const badge = document.createElement("span");
    badge.className = `badge-mini ${!t.available ? "bad" : t.requires_approval ? "warn" : "ok"}`;
    badge.textContent = t.status_text;
    const sub = document.createElement("span");
    sub.className = "small muted";
    sub.style.display = "block";
    sub.style.marginTop = "2px";
    sub.textContent = `${t.category} · ${t.description}`;
    info.append(b, badge, sub);

    const runBtn = document.createElement("button");
    runBtn.className = "btn-soft";
    runBtn.textContent = "Run";
    runBtn.disabled = !t.available;
    runBtn.addEventListener("click", () => {
      if (t.id === "delete_file") {
        openInspector("Delete Workspace File", (body) => {
          const p = document.createElement("p");
          p.className = "small muted";
          p.textContent = "Enter a file path inside an approved workspace. An explicit confirmation modal will follow before deleting.";
          const f = document.createElement("div");
          f.className = "field";
          const lbl = document.createElement("label");
          lbl.textContent = "File path";
          const inp = document.createElement("input");
          inp.className = "text-input";
          inp.type = "text";
          inp.placeholder = "e.g. notes.txt";
          f.append(lbl, inp);
          const go = document.createElement("button");
          go.className = "btn-primary";
          go.textContent = "Continue";
          go.addEventListener("click", () => {
            const path = inp.value.trim();
            if (!path) return toast("Enter a file path");
            document.getElementById("inspectorSheet").classList.remove("open");
            runTool(t.id, { path });
          });
          body.append(p, f, go);
        });
        return;
      }
      if (t.id === "gemini_research") {
        openInspector("Gemini Web Research", (body) => {
          const f = document.createElement("div");
          f.className = "field";
          const lbl = document.createElement("label");
          lbl.textContent = "Research question";
          const inp = document.createElement("input");
          inp.className = "text-input";
          inp.type = "text";
          inp.value = t.params_hint?.query || "";
          f.append(lbl, inp);
          const go = document.createElement("button");
          go.className = "btn-primary";
          go.textContent = "Run Grounded Search";
          go.addEventListener("click", () => {
            const q = inp.value.trim();
            if (!q) return toast("Enter a research query");
            document.getElementById("inspectorSheet").classList.remove("open");
            runTool(t.id, { query: q });
          });
          body.append(f, go);
        });
        return;
      }
      runTool(t.id, t.params_hint || {});
    });

    row.append(info, runBtn);
    toolsWrap.appendChild(row);
  });
}

// ---------- Opt-in Hey KYROS Wake Word (OFF by default) ----------
function setWakeUI(checked, statusText) {
  const sw = document.getElementById("wakeSwitch");
  const st = document.getElementById("wakeStatusText");
  if (sw) sw.setAttribute("aria-checked", String(checked));
  if (st) st.textContent = statusText;
}

function stopWakeWord() {
  wakeActive = false;
  if (wakeRecognition) {
    try { wakeRecognition.onend = null; wakeRecognition.stop(); } catch {}
    wakeRecognition = null;
  }
  if (wakeStream) {
    wakeStream.getTracks().forEach((tr) => tr.stop());
    wakeStream = null;
  }
  setWakeUI(false, "Hey KYROS wake word · Off by default");
}

async function startWakeWord() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!navigator.mediaDevices?.getUserMedia || !SR) {
    setWakeUI(false, "Unavailable: Web Speech API not supported in this browser");
    toast("Wake word requires browser SpeechRecognition support");
    return false;
  }
  setWakeUI(true, "Requesting microphone permission…");
  try {
    wakeStream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch {
    stopWakeWord();
    setWakeUI(false, "Microphone permission denied");
    toast("Microphone permission denied");
    return false;
  }

  wakeActive = true;
  setWakeUI(true, 'Listening for "Hey KYROS"');
  const bootRec = () => {
    if (!wakeActive) return;
    const rec = new SR();
    wakeRecognition = rec;
    rec.lang = "en-IN";
    rec.continuous = true;
    rec.interimResults = true;
    rec.onresult = async (ev) => {
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const text = (ev.results[i][0]?.transcript || "").trim();
        const m = text.match(/(?:hey\s+|ok\s+)?(kyros|kairos|kairo)\b[\s,.:;-]*(.*)/i);
        if (m && ev.results[i].isFinal) {
          const cmd = (m[2] || "").trim();
          setOrbState("listening");
          toast(cmd ? `Heard: "${cmd}"` : "KYROS listening…");
          if (cmd) {
            goTab("chat");
            await sendMessage(cmd);
          } else {
            goTab("chat");
            document.getElementById("chatInput").focus();
          }
        }
      }
    };
    rec.onerror = (e) => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed") {
        stopWakeWord();
        setWakeUI(false, "Microphone access blocked");
      }
    };
    rec.onend = () => {
      if (wakeActive) setTimeout(bootRec, 450);
    };
    try { rec.start(); } catch {}
  };
  bootRec();
  return true;
}

export async function initMore(initialSettings) {
  currentSettings = initialSettings || {};
  applyReducedBlur(Boolean(currentSettings.reduced_blur));

  document.getElementById("voiceSwitch").setAttribute("aria-checked", String(Boolean(currentSettings.voice_response)));
  document.getElementById("blurSwitch").setAttribute("aria-checked", String(Boolean(currentSettings.reduced_blur)));
  // Wake word MUST remain OFF by default until explicitly enabled in session
  setWakeUI(false, "Hey KYROS wake word · Off by default");

  const modelBtn = document.getElementById("modelBtn");
  const modelMenu = document.getElementById("modelMenu");
  modelBtn.addEventListener("click", () => {
    const open = modelMenu.hidden;
    modelMenu.hidden = !open;
    modelBtn.setAttribute("aria-expanded", String(open));
  });
  document.addEventListener("click", (e) => {
    if (!e.target.closest("#modelSelect")) {
      modelMenu.hidden = true;
      modelBtn.setAttribute("aria-expanded", "false");
    }
  });

  document.getElementById("refreshDeviceBtn").addEventListener("click", async () => {
    await refreshDeviceTelemetry();
    toast("Device telemetry refreshed");
  });

  document.getElementById("voiceSwitch").addEventListener("click", async () => {
    const next = !Boolean(currentSettings.voice_response);
    const res = await apiJson("/api/settings", { method: "PUT", body: { voice_response: next } });
    currentSettings = res.settings;
    syncChatSettings(currentSettings);
    document.getElementById("voiceSwitch").setAttribute("aria-checked", String(next));
    toast(`Voice responses ${next ? "on" : "off"}`);
  });

  document.getElementById("blurSwitch").addEventListener("click", async () => {
    const next = !Boolean(currentSettings.reduced_blur);
    const res = await apiJson("/api/settings", { method: "PUT", body: { reduced_blur: next } });
    currentSettings = res.settings;
    applyReducedBlur(next);
    document.getElementById("blurSwitch").setAttribute("aria-checked", String(next));
    toast(`Reduced blur ${next ? "on" : "off"}`);
  });

  document.getElementById("wakeSwitch").addEventListener("click", async () => {
    if (wakeActive) {
      stopWakeWord();
      await apiJson("/api/settings", { method: "PUT", body: { wake_word_enabled: false } });
      toast("Wake word disabled");
    } else {
      const ok = await startWakeWord();
      await apiJson("/api/settings", { method: "PUT", body: { wake_word_enabled: ok } });
    }
  });

  document.getElementById("openApiSettingsBtn").addEventListener("click", async () => {
    const st = await apiJson("/api/secrets/status");
    const s = st.secrets || {};
    openInspector("AI & API Keys (Backend Only)", (body) => {
      const p = document.createElement("p");
      p.className = "small muted";
      p.textContent = "Keys are stored strictly on the Termux backend in data/secrets.json (0600) and never saved in browser storage or backups.";

      const f1 = document.createElement("div");
      f1.className = "field";
      const lbl1 = document.createElement("label");
      lbl1.textContent = `Gemini API Key (${s.gemini_api_key?.configured ? "Configured " + s.gemini_api_key.hint : "Not set"})`;
      const gInp = document.createElement("input");
      gInp.className = "text-input";
      gInp.type = "password";
      gInp.placeholder = "Paste new Gemini API key (leave blank to keep current)";
      f1.append(lbl1, gInp);

      const f2 = document.createElement("div");
      f2.className = "field";
      const lbl2 = document.createElement("label");
      lbl2.textContent = "Local / OpenAI-Compatible Base URL";
      const uInp = document.createElement("input");
      uInp.className = "text-input";
      uInp.type = "url";
      uInp.value = currentSettings.openai_base_url || "http://127.0.0.1:11434/v1";
      f2.append(lbl2, uInp);

      const saveBtn = document.createElement("button");
      saveBtn.className = "btn-primary";
      saveBtn.textContent = "Save Credentials";
      saveBtn.addEventListener("click", async () => {
        if (gInp.value.trim()) {
          await apiJson("/api/secrets", { method: "PUT", body: { gemini_api_key: gInp.value.trim() } });
        }
        const upd = await apiJson("/api/settings", { method: "PUT", body: { openai_base_url: uInp.value.trim() } });
        currentSettings = upd.settings;
        document.getElementById("inspectorSheet").classList.remove("open");
        await refreshModels();
        await refreshAgentsAndTools();
        toast("Backend AI credentials saved");
      });

      const clrBtn = document.createElement("button");
      clrBtn.className = "btn-soft";
      clrBtn.style.marginTop = "10px";
      clrBtn.style.width = "100%";
      clrBtn.textContent = "Clear Stored Gemini Key";
      clrBtn.addEventListener("click", async () => {
        await apiJson("/api/secrets", { method: "PUT", body: { gemini_api_key: "" } });
        document.getElementById("inspectorSheet").classList.remove("open");
        await refreshModels();
        await refreshAgentsAndTools();
        toast("Gemini key cleared");
      });

      body.append(p, f1, f2, saveBtn, clrBtn);
    });
  });

  document.getElementById("openTermuxStatusBtn").addEventListener("click", async () => {
    const [health, audit] = await Promise.all([apiJson("/api/health"), apiJson("/api/audit")]);
    openInspector("Termux Bridge & Audit", (body) => {
      const pre = document.createElement("div");
      pre.className = "tool-output";
      pre.style.maxHeight = "340px";
      pre.textContent = JSON.stringify({
        version: health.version,
        bind: `${health.host}:${health.port}`,
        workspace_roots: health.workspace_roots,
        termux_api_binaries: health.termux_api,
        recent_audit: (audit.logs || []).slice(0, 12),
      }, null, 2);
      body.appendChild(pre);
    });
  });

  document.getElementById("exportBackupBtn").addEventListener("click", async () => {
    const res = await apiJson("/api/backup");
    const blob = new Blob([JSON.stringify(res.backup, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `kyros-v1-backup-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    toast("Backup exported (API keys excluded)");
  });

  document.getElementById("closeInspBtn").addEventListener("click", () => {
    document.getElementById("inspectorSheet").classList.remove("open");
  });

  onTabChange((tab) => {
    if (tab === "more") {
      refreshDeviceTelemetry();
      refreshModels();
      refreshAgentsAndTools();
    }
  });

  await Promise.all([refreshDeviceTelemetry(), refreshModels(), refreshAgentsAndTools()]);
}
