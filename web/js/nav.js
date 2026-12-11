/** Navigation, live clock, toast, expandable cards, and sheet utilities. */

import { setOrbHomeActive } from "./orb.js";

let toastTimer = 0;
const tabListeners = [];

export function toast(msg) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 2400);
}

export function onTabChange(cb) {
  tabListeners.push(cb);
}

export function goTab(name) {
  const tabs = [...document.querySelectorAll(".tab")];
  const pill = document.getElementById("tabPill");
  const idx = tabs.findIndex((t) => t.dataset.tab === name);
  if (idx < 0) return;

  tabs.forEach((t) => t.setAttribute("aria-selected", String(t.dataset.tab === name)));
  if (pill) pill.style.transform = `translateX(${idx * 100}%)`;
  document.querySelectorAll("[data-screen]").forEach((s) => {
    s.classList.toggle("active", s.id === `screen-${name}`);
  });
  setOrbHomeActive(name === "home");
  tabListeners.forEach((cb) => cb(name));
}

export function setConnectionBadge(kind, text) {
  const dot = document.getElementById("termuxDot");
  const txt = document.getElementById("termuxStateTxt");
  if (dot) dot.className = `dot ${kind === "ok" ? "" : kind}`;
  if (txt) txt.textContent = text;
}

export function applyReducedBlur(enabled) {
  document.body.classList.toggle("reduced-blur", Boolean(enabled));
}

export function initNavigation() {
  document.querySelectorAll(".tab").forEach((t) => {
    t.addEventListener("click", () => goTab(t.dataset.tab));
  });

  document.getElementById("settingsBtn").addEventListener("click", () => {
    goTab("more");
  });

  document.querySelectorAll("[data-expand]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const card = btn.closest(".expand");
      const open = card.classList.toggle("open");
      btn.setAttribute("aria-expanded", String(open));
    });
  });

  function tickClock() {
    const d = new Date();
    const ct = document.getElementById("clockTime");
    const cd = document.getElementById("clockDate");
    const wt = document.getElementById("welcomeTitle");
    if (ct) ct.textContent = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    if (cd) cd.textContent = d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
    if (wt) {
      const h = d.getHours();
      wt.textContent = h < 5 ? "Burning the midnight oil." : h < 12 ? "Good morning." : h < 17 ? "Good afternoon." : h < 21 ? "Good evening." : "Good night.";
    }
  }
  tickClock();
  setInterval(tickClock, 30000);

  // Close secondary sheets cleanly on backdrop click or Escape
  document.querySelectorAll(".sheet-backdrop").forEach((bd) => {
    if (bd.id === "unlockSheet" || bd.id === "approvalSheet") return;
    bd.addEventListener("click", (e) => {
      if (e.target === bd) bd.classList.remove("open");
    });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      document.querySelectorAll(".sheet-backdrop.open").forEach((bd) => {
        if (bd.id !== "unlockSheet" && bd.id !== "approvalSheet") {
          bd.classList.remove("open");
        }
      });
    }
  });

  goTab("home");
}
