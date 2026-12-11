/** SQLite-backed Study Command Center (Syllabus, Planner, Tests, Questions, Reminders, study.db import). */

import { apiJson } from "./api.js";
import { toast } from "./nav.js";

let activeClass = "10";

const STATUS_CYCLE = ["not_started", "in_progress", "revised", "mastered"];
const STATUS_LABELS = {
  not_started: "Not started",
  in_progress: "In progress",
  revised: "Revised",
  mastered: "Mastered",
};

export async function refreshStudy() {
  const data = await apiJson(`/api/study?class=${encodeURIComponent(activeClass)}`);
  const st = data.stats || {};

  document.getElementById("studyProgressChip").textContent = `${st.progress_percent || 0}% done`;
  document.getElementById("stChapRatio").textContent = `${st.completed_chapters || 0} / ${st.total_chapters || 0}`;
  document.getElementById("stChapBar").style.width = `${st.progress_percent || 0}%`;
  document.getElementById("stDueRev").textContent = String(st.due_revisions || 0);
  document.getElementById("stOpenTasksHint").textContent = `${st.open_tasks || 0} open tasks`;
  document.getElementById("studySub").textContent = `Class ${data.class_level} · SQLite Study Command Center`;

  document.querySelectorAll("#classPills button").forEach((b) => {
    b.setAttribute("aria-pressed", String(b.dataset.class === String(data.class_level)));
  });

  renderSubjects(data.subjects || []);
  renderTasks(data.tasks || []);
  renderTests(data.tests || []);
  renderQuestions(data.questions || []);
  renderReminders(data.reminders || []);
  return data;
}

function renderSubjects(subjects) {
  const wrap = document.getElementById("subjList");
  wrap.innerHTML = "";
  if (!subjects.length) {
    const card = document.createElement("div");
    card.className = "card glass";
    card.textContent = "No subjects found for this class.";
    wrap.appendChild(card);
    return;
  }

  subjects.forEach((s, si) => {
    const card = document.createElement("div");
    card.className = `subj-card glass${si === 0 ? " open" : ""}`;

    const head = document.createElement("button");
    head.className = "subj-head";
    head.type = "button";
    const ic = document.createElement("span");
    ic.className = "ic";
    ic.textContent = s.icon || "◎";
    const grow = document.createElement("span");
    grow.className = "grow";
    const b = document.createElement("b");
    b.textContent = s.name;
    const sub = document.createElement("span");
    const doneCh = (s.chapters || []).filter((c) => c.status === "revised" || c.status === "mastered").length;
    sub.textContent = `${doneCh}/${(s.chapters || []).length} done · ${s.meta || ""}`;
    grow.append(b, sub);
    head.append(ic, grow);
    head.insertAdjacentHTML("beforeend", '<svg class="chev" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="m6 9 6 6 6-6"/></svg>');
    head.addEventListener("click", () => card.classList.toggle("open"));
    card.appendChild(head);

    const list = document.createElement("div");
    list.className = "chapter-list";
    (s.chapters || []).forEach((ch, idx) => {
      const row = document.createElement("div");
      row.className = "chapter";

      const num = document.createElement("span");
      num.className = "num";
      num.textContent = String(idx + 1);

      const info = document.createElement("span");
      info.className = "grow";
      info.style.cursor = "pointer";
      const titleEl = document.createElement("b");
      titleEl.textContent = ch.title;
      const metaEl = document.createElement("span");
      metaEl.textContent = `${STATUS_LABELS[ch.status] || ch.status} · Rev ${ch.revision_count || 0}${ch.next_revision_date ? " · Next " + ch.next_revision_date : ""}`;
      info.append(titleEl, metaEl);

      const statusBtn = document.createElement("button");
      statusBtn.className = "badge-mini" + (ch.status === "mastered" || ch.status === "revised" ? " ok" : "");
      statusBtn.textContent = STATUS_LABELS[ch.status] || ch.status;
      statusBtn.addEventListener("click", async () => {
        const next = STATUS_CYCLE[(STATUS_CYCLE.indexOf(ch.status) + 1) % STATUS_CYCLE.length];
        await apiJson(`/api/study/chapters/${ch.id}`, { method: "PATCH", body: { status: next } });
        await refreshStudy();
      });

      const revBtn = document.createElement("button");
      revBtn.className = "star";
      revBtn.textContent = "+Rev";
      revBtn.title = "Mark revised today (schedules next spaced revision)";
      revBtn.addEventListener("click", async () => {
        await apiJson(`/api/study/chapters/${ch.id}`, { method: "PATCH", body: { mark_revised: true } });
        toast("Revision logged & next date scheduled");
        await refreshStudy();
      });

      row.append(num, info, statusBtn, revBtn);
      list.appendChild(row);

      if (ch.key_topics) {
        const tp = document.createElement("div");
        tp.className = "chapter topics";
        tp.hidden = true;
        const lbl = document.createElement("b");
        lbl.textContent = ch.important ? "Key topics (High weightage)" : "Key topics";
        const bodyTxt = document.createElement("div");
        bodyTxt.textContent = ch.key_topics;
        tp.append(lbl, bodyTxt);
        info.addEventListener("click", () => {
          tp.hidden = !tp.hidden;
        });
        list.appendChild(tp);
      }
    });
    card.appendChild(list);
    wrap.appendChild(card);
  });
}

function renderTasks(tasks) {
  const wrap = document.getElementById("taskList");
  wrap.innerHTML = "";
  if (!tasks.length) {
    const empty = document.createElement("div");
    empty.className = "list-row";
    empty.textContent = "No study tasks yet. Add one above.";
    wrap.appendChild(empty);
    return;
  }
  tasks.forEach((t) => {
    const row = document.createElement("div");
    row.className = "list-row";

    const btn = document.createElement("button");
    btn.className = `task grow ${t.done ? "done" : ""}`;
    btn.style.padding = "0";
    const chk = document.createElement("span");
    chk.className = "check";
    chk.textContent = "✓";
    const info = document.createElement("span");
    info.className = "grow";
    const b = document.createElement("b");
    b.textContent = t.title;
    const sp = document.createElement("span");
    sp.className = "small muted";
    sp.textContent = `${t.priority.toUpperCase()}${t.due_date ? " · Due " + t.due_date : ""}`;
    info.append(b, sp);
    btn.append(chk, info);
    btn.addEventListener("click", async () => {
      await apiJson(`/api/study/tasks/${t.id}`, { method: "PATCH", body: { done: !t.done } });
      await refreshStudy();
    });

    const del = document.createElement("button");
    del.className = "icon-btn";
    del.style.width = "32px";
    del.style.height = "32px";
    del.textContent = "✕";
    del.addEventListener("click", async () => {
      await apiJson(`/api/study/tasks/${t.id}`, { method: "DELETE" });
      toast("Task removed");
      await refreshStudy();
    });

    row.append(btn, del);
    wrap.appendChild(row);
  });
}

function renderTests(tests) {
  const wrap = document.getElementById("testList");
  wrap.innerHTML = "";
  if (!tests.length) {
    const empty = document.createElement("div");
    empty.className = "list-row";
    empty.textContent = "No tests recorded yet.";
    wrap.appendChild(empty);
    return;
  }
  tests.forEach((tt) => {
    const row = document.createElement("div");
    row.className = "list-row";
    const pct = Math.round((tt.score / tt.max_score) * 100);
    const info = document.createElement("span");
    info.className = "grow";
    const b = document.createElement("b");
    b.textContent = tt.title;
    const sp = document.createElement("span");
    sp.textContent = `${tt.test_date} · ${tt.score}/${tt.max_score}`;
    info.append(b, sp);
    const badge = document.createElement("span");
    badge.className = `badge-mini ${pct >= 80 ? "ok" : "warn"}`;
    badge.textContent = `${pct}%`;
    row.append(info, badge);
    wrap.appendChild(row);
  });
}

function renderQuestions(questions) {
  const wrap = document.getElementById("questionList");
  wrap.innerHTML = "";
  if (!questions.length) {
    const empty = document.createElement("div");
    empty.className = "list-row";
    empty.textContent = "No practice questions yet. Add one above.";
    wrap.appendChild(empty);
    return;
  }
  questions.forEach((q) => {
    const row = document.createElement("div");
    row.className = "list-row";
    const info = document.createElement("span");
    info.className = "grow";
    const b = document.createElement("b");
    b.textContent = q.question;
    const ans = document.createElement("span");
    ans.textContent = q.answer || "(Tap to review)";
    ans.hidden = true;
    info.style.cursor = "pointer";
    info.addEventListener("click", () => {
      ans.hidden = !ans.hidden;
    });
    info.append(b, ans);

    const nextStatus = q.status === "mastered" ? "review" : "mastered";
    const btn = document.createElement("button");
    btn.className = `badge-mini ${q.status === "mastered" ? "ok" : ""}`;
    btn.textContent = q.status;
    btn.addEventListener("click", async () => {
      await apiJson(`/api/study/questions/${q.id}`, { method: "PATCH", body: { status: nextStatus } });
      await refreshStudy();
    });

    row.append(info, btn);
    wrap.appendChild(row);
  });
}

function renderReminders(reminders) {
  const wrap = document.getElementById("remList");
  wrap.innerHTML = "";
  reminders.forEach((r) => {
    const row = document.createElement("div");
    row.className = "list-row";
    const info = document.createElement("span");
    info.className = "grow";
    const b = document.createElement("b");
    b.textContent = r.title;
    const sp = document.createElement("span");
    sp.textContent = `${r.remind_at || "No time"} · ${r.delivered ? "Delivered" : "Scheduled"}`;
    info.append(b, sp);
    const del = document.createElement("button");
    del.className = "icon-btn";
    del.style.width = "32px";
    del.style.height = "32px";
    del.textContent = "✕";
    del.addEventListener("click", async () => {
      await apiJson(`/api/study/reminders/${r.id}`, { method: "DELETE" });
      await refreshStudy();
    });
    row.append(info, del);
    wrap.appendChild(row);
  });
}

export async function initStudy(initialClass = "10") {
  activeClass = String(initialClass || "10");

  document.querySelectorAll("#classPills button").forEach((b) => {
    b.addEventListener("click", async () => {
      activeClass = b.dataset.class;
      await apiJson("/api/settings", { method: "PUT", body: { study_class: activeClass } });
      await refreshStudy();
      toast(`Class ${activeClass} loaded`);
    });
  });

  document.querySelectorAll("[data-study-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.studyTab;
      document.querySelectorAll("[data-study-tab]").forEach((x) => x.setAttribute("aria-pressed", String(x === btn)));
      ["syllabus", "planner", "practice", "import"].forEach((p) => {
        document.getElementById(`studyPanel-${p}`).hidden = p !== target;
      });
    });
  });

  document.getElementById("addTaskBtn").addEventListener("click", async () => {
    const titleEl = document.getElementById("taskTitle");
    const title = titleEl.value.trim();
    if (!title) return toast("Enter a task title");
    await apiJson("/api/study/tasks", {
      method: "POST",
      body: {
        title,
        due_date: document.getElementById("taskDue").value,
        priority: document.getElementById("taskPriority").value,
      },
    });
    titleEl.value = "";
    await refreshStudy();
    toast("Task saved to SQLite");
  });

  document.getElementById("addTestBtn").addEventListener("click", async () => {
    const titleEl = document.getElementById("testTitle");
    const title = titleEl.value.trim();
    if (!title) return toast("Enter a test title");
    await apiJson("/api/study/tests", {
      method: "POST",
      body: {
        title,
        score: Number(document.getElementById("testScore").value || 0),
        max_score: Number(document.getElementById("testMax").value || 100),
      },
    });
    titleEl.value = "";
    document.getElementById("testScore").value = "";
    await refreshStudy();
    toast("Test score logged");
  });

  document.getElementById("addQBtn").addEventListener("click", async () => {
    const qEl = document.getElementById("qPrompt");
    const aEl = document.getElementById("qAnswer");
    if (!qEl.value.trim()) return toast("Enter a question");
    await apiJson("/api/study/questions", {
      method: "POST",
      body: { question: qEl.value.trim(), answer: aEl.value.trim() },
    });
    qEl.value = "";
    aEl.value = "";
    await refreshStudy();
    toast("Practice question saved");
  });

  document.getElementById("remAdd").addEventListener("click", async () => {
    const tEl = document.getElementById("remTitle");
    const wEl = document.getElementById("remWhen");
    if (!tEl.value.trim()) return toast("Add a title first");
    await apiJson("/api/study/reminders", {
      method: "POST",
      body: { title: tEl.value.trim(), remind_at: wEl.value },
    });
    tEl.value = "";
    wEl.value = "";
    await refreshStudy();
    toast("Reminder scheduled");
  });

  const outBox = document.getElementById("importDbResult");
  document.getElementById("inspectDbBtn").addEventListener("click", async () => {
    const path = document.getElementById("importDbPath").value.trim();
    outBox.hidden = false;
    outBox.textContent = "Inspecting read-only…";
    try {
      const res = await apiJson("/api/study/inspect-db", { method: "POST", body: { path } });
      outBox.textContent = JSON.stringify(res, null, 2);
    } catch (err) {
      outBox.textContent = err.message;
    }
  });

  document.getElementById("importDbBtn").addEventListener("click", async () => {
    const path = document.getElementById("importDbPath").value.trim();
    outBox.hidden = false;
    outBox.textContent = "Importing read-only…";
    try {
      const res = await apiJson("/api/study/import-db", { method: "POST", body: { path, class_level: activeClass } });
      outBox.textContent = JSON.stringify(res, null, 2);
      await refreshStudy();
      toast("Study records imported safely");
    } catch (err) {
      outBox.textContent = err.message;
    }
  });

  return refreshStudy();
}
