/** Pearl Gray Liquid Glass particle orb — pauses rAF off-screen to save battery. */

export const THEMES = [
  { name: "Pearl Gray", rgb: [196, 208, 224], crgb: [215, 220, 230] },
  { name: "Neon Blue", rgb: [77, 148, 255], crgb: [96, 165, 255] },
  { name: "Neon Green", rgb: [52, 220, 130], crgb: [72, 230, 145] },
  { name: "Neon Cyan", rgb: [34, 211, 238], crgb: [52, 225, 250] },
];

const STATE_META = {
  idle: { label: "Idle · Ready", halo: 0.55 },
  listening: { label: "Listening · Speak now", halo: 1.0 },
  thinking: { label: "Thinking · Processing", halo: 0.8 },
  speaking: { label: "Speaking · Responding", halo: 0.9 },
  error: { label: "Error · Attention needed", halo: 0.35 },
};

let themeIdx = 0;
let orbCur = THEMES[0].crgb.slice();
let orbTarget = THEMES[0].crgb.slice();
let homeVisible = true;
let orbRunning = false;
let rafId = 0;
let lastDraw = 0;

const orbWrap = document.getElementById("orbWrap");
const canvas = document.getElementById("orbCanvas");
const ctx = canvas.getContext("2d");
const stateLabel = document.getElementById("stateLabel");
const halo = document.getElementById("halo");
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const PTS = [];
(function buildSphere() {
  const N = window.innerWidth < 480 ? 1100 : 1500;
  const ga = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < N; i++) {
    const y = 1 - (i / (N - 1)) * 2;
    const r = Math.sqrt(Math.max(0, 1 - y * y));
    const th = ga * i;
    PTS.push({ x: Math.cos(th) * r, y, z: Math.sin(th) * r, p: Math.random() * Math.PI * 2, s: 0.7 + Math.random() * 0.7 });
  }
})();

let CW = 0;
let CH = 0;
let R = 0;

function sizeOrb() {
  const rect = orbWrap.getBoundingClientRect();
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  CW = Math.max(160, rect.width || 220);
  CH = CW;
  canvas.width = CW * dpr;
  canvas.height = CH * dpr;
  canvas.style.width = `${CW}px`;
  canvas.style.height = `${CH}px`;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  R = CW * 0.36;
}

function drawFrame(now) {
  const t = now / 1000;
  const st = orbWrap.dataset.state || "idle";
  for (let k = 0; k < 3; k++) orbCur[k] += (orbTarget[k] - orbCur[k]) * 0.08;
  ctx.clearRect(0, 0, CW, CH);

  const cx = CW / 2;
  const cy = CH / 2;
  const speed = st === "thinking" ? 1.6 : st === "speaking" ? 0.35 : st === "listening" ? 0.5 : 0.22;
  const breathe = st === "listening"
    ? 1 + Math.sin(t * 2.2) * 0.045
    : st === "speaking"
      ? 1 + Math.sin(t * 5) * 0.02
      : 1 + Math.sin(t * 0.9) * 0.015;
  const tilt = 0.42;
  const cosT = Math.cos(tilt);
  const sinT = Math.sin(tilt);
  const rot = t * speed;
  const cosY = Math.cos(rot);
  const sinY = Math.sin(rot);

  const gc = orbCur.map((v) => Math.round(v)).join(",");
  const glow = ctx.createRadialGradient(cx, cy, 0, cx, cy, R * 1.05);
  glow.addColorStop(0, `rgba(${gc},${st === "error" ? 0.16 : 0.10})`);
  glow.addColorStop(1, `rgba(${gc},0)`);
  ctx.fillStyle = glow;
  ctx.beginPath();
  ctx.arc(cx, cy, R * 1.05, 0, 7);
  ctx.fill();

  const proj = [];
  for (let i = 0; i < PTS.length; i++) {
    const p = PTS[i];
    const x = p.x * cosY - p.z * sinY;
    const z = p.x * sinY + p.z * cosY;
    const y = p.y;
    const y2 = y * cosT - z * sinT;
    const z2 = y * sinT + z * cosT;
    const wob = st === "speaking"
      ? Math.sin(t * 6 + p.p) * 0.05
      : st === "listening"
        ? Math.sin(t * 3 + p.p) * 0.03
        : Math.sin(t * 1.4 + p.p) * 0.018;
    const depth = (z2 + 1) / 2;
    proj.push({
      x: cx + x * R * breathe * (1 + wob * 0.4),
      y: cy + y2 * R * breathe * (1 + wob * 0.4),
      d: depth,
      s: p.s * (0.7 + depth * 0.9) * (st === "thinking" ? 1.15 : 1),
    });
  }
  proj.sort((a, b) => a.d - b.d);
  for (let i = 0; i < proj.length; i++) {
    const q = proj[i];
    const a = st === "error" ? 0.25 + q.d * 0.6 : 0.22 + q.d * 0.72;
    ctx.fillStyle = `rgba(${gc},${a.toFixed(3)})`;
    ctx.beginPath();
    ctx.arc(q.x, q.y, Math.max(0.6, q.s * 1.35), 0, 7);
    ctx.fill();
  }
}

function tick(now) {
  if (!orbRunning) return;
  rafId = requestAnimationFrame(tick);
  if (now - lastDraw < 1000 / 45) return;
  lastDraw = now;
  drawFrame(now);
}

function syncLoop() {
  const shouldRun = !reducedMotion && homeVisible && !document.hidden;
  if (shouldRun && !orbRunning) {
    orbRunning = true;
    rafId = requestAnimationFrame(tick);
  } else if (!shouldRun && orbRunning) {
    orbRunning = false;
    cancelAnimationFrame(rafId);
  }
}

export function setOrbHomeActive(active) {
  homeVisible = Boolean(active);
  if (homeVisible) sizeOrb();
  syncLoop();
}

export function setOrbState(state) {
  const s = STATE_META[state] ? state : "idle";
  orbWrap.dataset.state = s;
  stateLabel.textContent = STATE_META[s].label;
  halo.style.opacity = String(STATE_META[s].halo);
}

export function applyTheme(index) {
  themeIdx = ((Number(index) % THEMES.length) + THEMES.length) % THEMES.length;
  const t = THEMES[themeIdx];
  document.documentElement.style.setProperty("--accent-rgb", t.rgb.join(","));
  orbTarget = t.crgb.slice();
  document.querySelectorAll("[data-theme]").forEach((b) => {
    b.setAttribute("aria-pressed", String(Number(b.dataset.theme) === themeIdx));
  });
  const hint = document.getElementById("themeHint");
  if (hint) hint.textContent = `${t.name} · tap KYROS to change`;
  if (reducedMotion) {
    orbCur = orbTarget.slice();
    drawFrame(performance.now());
  }
  return themeIdx;
}

export function initOrb(onThemePersist) {
  sizeOrb();
  window.addEventListener("resize", sizeOrb);
  document.addEventListener("visibilitychange", syncLoop);

  document.getElementById("wordmarkBtn").addEventListener("click", () => {
    const next = applyTheme(themeIdx + 1);
    if (onThemePersist) onThemePersist(next);
  });

  document.querySelectorAll("[data-theme]").forEach((b) => {
    b.addEventListener("click", () => {
      const next = applyTheme(Number(b.dataset.theme));
      if (onThemePersist) onThemePersist(next);
    });
  });

  if (reducedMotion) {
    orbCur = orbTarget.slice();
    drawFrame(performance.now());
  } else {
    syncLoop();
  }
}
