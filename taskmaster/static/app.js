// Taskmaster UI: one page, hash routes, no build step.

const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
const view = $("#view");
// A view that finishes loading after navigation must not draw over the new page.
const gone = (h) => h !== location.hash;

let S = null; // settings from the server
let area = localStorage.getItem("tm-area") || "";

// Helpers ----------------------------------------------------------------------------------

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

const STATUS_LABEL = {
  inbox: "Inbox", active: "Active", waiting: "Waiting", parked: "Parked", delivered: "Delivered", dropped: "Dropped",
};

function when(ts) {
  if (!ts) return "";
  const d = new Date(ts);
  const days = Math.floor((startOfDay(new Date()) - startOfDay(d)) / 864e5);
  const time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  if (days === 0) return `today ${time}`;
  if (days === 1) return `yesterday ${time}`;
  if (days < 7) return `${d.toLocaleDateString([], { weekday: "short" })} ${time}`;
  return d.toLocaleDateString([], { month: "short", day: "numeric", year: d.getFullYear() === new Date().getFullYear() ? undefined : "numeric" });
}
// Whether an event's time of day is known: live entries always; past ones only if a time was
// given (meta.time; before 0.5.1, dates alone were stored at noon).
function timeKnown(e) {
  if (!e.meta?.backdated) return true;
  if ("time" in e.meta) return !!e.meta.time;
  const d = new Date(e.at);
  return !(d.getHours() === 12 && d.getMinutes() === 0);
}
function hhmm(ts) { return new Date(ts).toTimeString().slice(0, 5); }
function evWhen(e) {
  if (!e.meta?.backdated) return when(e.at);
  const day = dayStr(localDay(e.at));
  return timeKnown(e) ? `${day}, ${new Date(e.at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}` : day;
}
function createdTime(it) {
  const c = (it.events || []).find((e) => e.type === "created");
  return c && !timeKnown(c) ? "" : hhmm(it.created_at);
}
function localDay(ts) { return new Date(ts).toLocaleDateString("en-CA"); } // YYYY-MM-DD, local
function todayStr() { return new Date().toLocaleDateString("en-CA"); }
// What can have happened to an item, for past milestones.
const MILESTONE = [
  ["delivered", "Delivered"], ["waiting", "Handed off"], ["active", "Active (started, resumed or reopened)"],
  ["parked", "Parked"], ["dropped", "Dropped"], ["note", "Note"],
];
const MILESTONE_HINT = { waiting: "Handed off to", note: "Note", parked: "Reason for parking", dropped: "Reason for dropping" };
function startOfDay(d) { return new Date(d.getFullYear(), d.getMonth(), d.getDate()); }
function dayStr(iso) {
  if (!iso) return "";
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
}
function daysUntil(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  return Math.round((new Date(y, m - 1, d) - startOfDay(new Date())) / 864e5);
}
function plural(n, w) { return `${n} ${w}${n === 1 ? "" : "s"}`; }
function fmtDays(x) {
  if (x == null) return "–";
  if (x < 1) return `${Math.round(x * 24)}h`;
  return `${x.toFixed(1)}d`;
}
function areaColor(name) {
  const i = S.areas.indexOf(name);
  return i >= 0 && i < 8 ? `var(--a${i})` : "var(--text-2)";
}
function areaTag(name) { return `<span><span class="dot" style="background:${areaColor(name)}"></span>${esc(name)}</span>`; }
// Projects: each keeps one color slot (Settings), so a color always means the same project.
function projColor(name) {
  const p = (S.projects || []).find((x) => x.name === name);
  return p && p.color != null ? `var(--a${p.color})` : "var(--text-2)";
}
function projTag(name) { return name ? `<span class="proj" style="--pc:${projColor(name)}">${esc(name)}</span>` : ""; }
// A list grouped under project headings (projects A–Z, then items without one); a plain list
// when no item has a project.
function byProject(rows, render, empty = "") {
  if (!rows.length) return `<ul class="list">${empty}</ul>`;
  if (!rows.some((r) => r.project)) return `<ul class="list">${rows.map((r) => render(r)).join("")}</ul>`;
  const groups = new Map();
  rows.forEach((r) => { const k = r.project || ""; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(r); });
  const keys = [...groups.keys()].sort((a, b) => (a === "") - (b === "") || a.localeCompare(b, undefined, { sensitivity: "base" }));
  return keys.map((k) => `<div class="group-h">${k ? projTag(k) : `<span>No project</span>`}<span class="n">${groups.get(k).length}</span></div>
    <ul class="list">${groups.get(k).map((r) => render(r)).join("")}</ul>`).join("");
}
function plusDays(n) {
  const d = new Date(); d.setDate(d.getDate() + n);
  return d.toLocaleDateString("en-CA");
}

let toastTimer;
function toast(html, { ms = 3500, keep = false } = {}) {
  const t = $("#toast");
  // Plain messages in one span, so a link inside stays part of the sentence (the toast is a flex row).
  t.innerHTML = /<(input|button)/.test(html) ? html : `<span>${html}</span>`;
  t.classList.add("show");
  clearTimeout(toastTimer);
  if (!keep) toastTimer = setTimeout(() => t.classList.remove("show"), ms);
  return t;
}
function hideToast() { $("#toast").classList.remove("show"); }
function fail(e) { toast(`⚠ ${esc(e.message || e)}`, { ms: 5000 }); }

// A small form dialog. fields: [{name, label, type, value, required, options}]
function ask(title, fields, okLabel = "OK", { extra = null } = {}) {
  return new Promise((resolve) => {
    const dlg = $("#ask");
    $("#ask-extra")?.remove();
    if (extra) {
      $("#ask-cancel").insertAdjacentHTML("beforebegin", `<button type="button" id="ask-extra" class="link danger" style="margin-right:auto">${esc(extra)}</button>`);
    }
    $("#ask-title").textContent = title;
    $("#ask-error").textContent = "";
    $("#ask-ok").textContent = okLabel;
    $("#ask-body").innerHTML = fields.map((f) => {
      const req = f.required ? "required" : "";
      if (f.type === "textarea") return `<label>${esc(f.label)}<textarea name="${f.name}" rows="3" ${req}>${esc(f.value || "")}</textarea></label>`;
      if (f.type === "select") return `<label ${f.when ? `data-when="${f.when}"` : ""}>${esc(f.label)}<select name="${f.name}">${f.options.map(([v, l]) => `<option value="${v}" ${v === f.value ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>`;
      if (f.type === "choices") return `<div class="btns" style="margin-bottom:.6rem">${f.options.map(([v, l]) => `<button type="button" class="small" data-fill="${f.target}" data-v="${v}">${esc(l)}</button>`).join("")}</div>`;
      return `<label ${f.when ? `data-when="${f.when}"` : ""}>${esc(f.label)}<input name="${f.name}" type="${f.type || "text"}" value="${esc(f.value || "")}" ${req} ${f.max ? `max="${f.max}"` : ""} ${f.list ? `list="${f.list}"` : ""} autocomplete="off"></label>`;
    }).join("");
    // Fields shown only for some values of a select: when="select-name=value1,value2"
    const sync = () => $$("[data-when]", dlg).forEach((l) => {
      const [n, vs] = l.dataset.when.split("=");
      l.hidden = !vs.split(",").includes($(`[name=${n}]`, dlg)?.value);
    });
    $$("select", $("#ask-body")).forEach((sel) => sel.onchange = sync);
    sync();
    $$("[data-fill]", dlg).forEach((b) => b.onclick = () => { $(`[name=${b.dataset.fill}]`, dlg).value = b.dataset.v; });
    const form = $("#ask-form");
    const done = (v) => { dlg.close(); form.onsubmit = null; resolve(v); };
    form.onsubmit = (e) => {
      e.preventDefault();
      done(Object.fromEntries(new FormData(form)));
    };
    $("#ask-cancel").onclick = () => done(null);
    if (extra) $("#ask-extra").onclick = () => done({ __extra: true });
    dlg.oncancel = () => resolve(null);
    dlg.showModal();
    $("input, textarea", $("#ask-body"))?.focus();
  });
}

// Status changes ---------------------------------------------------------------------------

async function changeStatus(item, status) {
  let body = { status };
  if (status === "waiting") {
    const r = await ask("Hand off", [
      { name: "waiting_on", label: "Waiting on", required: true, list: "people", value: item.requester || "" },
      { name: "reason", label: "Expected deliverable (optional)", type: "textarea" },
    ], "Hand off");
    if (!r) return null;
    body = { ...body, ...r };
  } else if (status === "parked") {
    const r = await ask("Park item", [
      { name: "reason", label: "Reason for parking", type: "textarea", required: true },
      { type: "choices", target: "park_until", options: [[plusDays(7), "1 week"], [plusDays(14), "2 weeks"], [plusDays(30), "1 month"], [plusDays(90), "3 months"]] },
      { name: "park_until", label: "Review date", type: "date", required: true, value: plusDays(14) },
    ], "Park");
    if (!r) return null;
    body = { ...body, ...r };
  } else if (status === "dropped") {
    const r = await ask("Drop item", [{ name: "reason", label: "Reason for dropping", type: "textarea", required: true }], "Drop");
    if (!r) return null;
    body = { ...body, ...r };
  } else if (item.status === "delivered") {
    const r = await ask("Reopen item", [{ name: "reason", label: "Reason for reopening (optional)", type: "textarea" }], "Reopen");
    if (!r) return null;
    body = { ...body, ...r };
  }
  try {
    const out = await api("POST", `/api/items/${item.id}/status`, body);
    toast(`${esc(item.title)} → ${STATUS_LABEL[status]}`);
    return out;
  } catch (e) { fail(e); return null; }
}

function actionsFor(item) {
  const a = [];
  const s = item.status;
  if (s === "inbox" || s === "parked" || s === "waiting") a.push(["active", s === "waiting" ? "Resume" : "Start"]);
  if (s === "active" || s === "inbox") a.push(["waiting", "Hand off…"]);
  if (s === "waiting") a.push(["waiting", "Reassign…"]);
  if (s === "active" || s === "waiting") a.push(["delivered", "Mark delivered"]);
  if (s !== "parked" && s !== "delivered" && s !== "dropped") a.push(["parked", "Park…"]);
  if (s === "delivered") a.push(["active", "Reopen"]);
  if (s === "dropped") a.push(["inbox", "Return to inbox"]);
  if (s !== "dropped" && s !== "delivered") a.push(["dropped", "Drop…"]);
  return a;
}

// Cards ------------------------------------------------------------------------------------

function card(it, { drag = false, quick = true, proj = true } = {}) {
  const sub = [];
  if (it.project && proj) sub.push(projTag(it.project));
  if (!area) sub.push(areaTag(it.area));
  if (it.status === "waiting") sub.push(`<span>waiting on ${esc(it.waiting_on || "others")} · ${plural(it.waiting_days ?? 0, "day")}</span>`);
  if (it.requester) sub.push(`<span>requested by ${esc(it.requester)}</span>`);
  if (it.size) sub.push(`<span>${esc(it.size)}</span>`);
  if (it.due) {
    const n = daysUntil(it.due);
    const txt = n < 0 ? `overdue ${-n}d` : n === 0 ? "due today" : `due ${dayStr(it.due)}`;
    sub.push(`<span class="${n <= 1 ? "flag due" : ""}">${txt}</span>`);
  }
  if (it.status === "parked") sub.push(it.park_until && daysUntil(it.park_until) <= 0 ? `<span class="flag due">review date reached</span>` : `<span>review ${dayStr(it.park_until)}</span>`);
  if (it.steps?.total) sub.push(`<span>${it.steps.done}/${it.steps.total} steps</span>`);
  const wd = it.workdays ? ` title="Working days (weekends and holidays not counted)"` : "";
  if (it.stale) sub.push(`<span class="flag stale"${wd}>${it.status === "waiting" ? "follow-up due" : "no update"} ${it.idle_days}d</span>`);
  else if (["active", "waiting", "inbox"].includes(it.status)) sub.push(`<span${wd}>updated ${it.idle_days === 0 ? "today" : it.idle_days + "d ago"}</span>`);
  if (it.reopen_count) sub.push(`<span>reopened ×${it.reopen_count}</span>`);
  // Synced notes arrive without text unless the other copy shares journal entries.
  const note = it.last_note?.detail ? `<div class="note">“${esc(it.last_note.detail.slice(0, 140))}${it.last_note.detail.length > 140 ? "…" : ""}”</div>` : "";
  const synced = it.origin !== S.instance;
  if (synced) sub.unshift(`<span class="synced" title="Synced from the ${esc(it.origin)} copy (read-only)">Synced: ${esc(it.origin)}</span>`);
  if (it.handover) sub.unshift(`<span class="synced" title="Moves to the ${esc(it.handover.split(":")[0])} copy at its next sync">For ${esc(it.handover.split(":")[0])} copy</span>`);
  if (it.pertains_to) sub.push(`<span>${esc(it.pertains_to)}</span>`);
  let q = "";
  if (quick && !synced) {
    if (it.status === "inbox") q = `<button class="small" data-act="active" title="Start">Start</button>`;
    else if (it.status === "waiting") q = `<button class="small" data-act="active" title="Response received: resume work">Resume</button>`;
    else if (it.status === "active") q = `<button class="small" data-act="note" title="Add a journal entry">Note</button>`;
    else if (it.status === "parked") q = `<button class="small" data-act="active">Resume</button>`;
  }
  return `<li class="card${it.project ? " has-proj" : ""}" data-id="${it.id}"${it.project ? ` style="--pc:${projColor(it.project)}"` : ""}>
    ${drag ? `<span class="handle" title="Drag to re-rank" aria-label="Drag to re-rank">⋮⋮</span>` : ""}
    ${it.position && drag ? `<span class="pos">${it.position}</span>` : ""}
    <div class="body"><a class="title" href="#/item/${it.id}">${it.ref ? `<span class="key">${esc(it.ref)}</span>` : ""}${esc(it.title)}</a>
      <div class="sub">${sub.join("")}</div>${note}</div>
    ${q ? `<div class="quick">${q}</div>` : ""}
  </li>`;
}

function wireCards(root, items, refresh) {
  const byId = Object.fromEntries(items.map((i) => [i.id, i]));
  $$("[data-act]", root).forEach((b) => {
    b.onclick = async (e) => {
      e.preventDefault();
      const it = byId[b.closest(".card").dataset.id];
      if (b.dataset.act === "note") {
        const r = await ask(`Note on “${it.title}”`, [{ name: "text", label: "Current status", type: "textarea", required: true }], "Save");
        if (!r) return;
        try { await api("POST", `/api/items/${it.id}/notes`, r); toast("Note saved"); } catch (err) { return fail(err); }
      } else if (!(await changeStatus(it, b.dataset.act))) return;
      refresh();
    };
  });
}

// Drag to re-rank (pointer events: mouse and touch).
function enableDrag(list, refresh) {
  $$(".handle", list).forEach((h) => {
    h.onpointerdown = (e) => {
      const li = h.closest(".card");
      e.preventDefault();
      h.setPointerCapture(e.pointerId);
      const rect = li.getBoundingClientRect();
      const ph = document.createElement("li");
      ph.className = "card placeholder";
      ph.style.height = rect.height + "px";
      li.after(ph);
      li.classList.add("dragging");
      li.style.width = rect.width + "px";
      li.style.position = "fixed";
      li.style.left = rect.left + "px";
      const offset = e.clientY - rect.top;
      const startIdx = $$(".card:not(.dragging)", list).indexOf(ph);
      const moveTo = (y) => {
        li.style.top = y - offset + "px";
        const others = $$(".card:not(.dragging):not(.placeholder)", list);
        let placed = false;
        for (const o of others) {
          const r = o.getBoundingClientRect();
          if (y < r.top + r.height / 2) { o.before(ph); placed = true; break; }
        }
        if (!placed && others.length) others[others.length - 1].after(ph);
      };
      moveTo(e.clientY);
      h.onpointermove = (ev) => moveTo(ev.clientY);
      h.onpointerup = h.onpointercancel = async () => {
        h.onpointermove = h.onpointerup = h.onpointercancel = null;
        const endIdx = $$(".card:not(.dragging)", list).indexOf(ph);
        ph.replaceWith(li);
        li.classList.remove("dragging");
        li.style.cssText = "";
        if (endIdx === startIdx) return;
        const prev = li.previousElementSibling?.dataset.id;
        const next = li.nextElementSibling?.dataset.id;
        try {
          const moved = await api("POST", `/api/items/${li.dataset.id}/move`, { before_id: prev, after_id: next });
          askRankReason(moved.id);
          refresh();
        } catch (err) { fail(err); refresh(); }
      };
    };
  });
}

function askRankReason(id) {
  const t = toast(`Priority changed. Reason: <input id="why" placeholder="optional; shown in the status report"><button id="why-ok">Save</button><button id="why-x" aria-label="Dismiss">✕</button>`, { keep: true });
  const input = $("#why", t);
  const save = async () => {
    const reason = input.value.trim();
    hideToast();
    if (reason) await api("POST", `/api/items/${id}/rank-reason`, { reason }).catch(fail);
  };
  $("#why-ok", t).onclick = save;
  input.onkeydown = (e) => { if (e.key === "Enter") save(); if (e.key === "Escape") hideToast(); };
  $("#why-x", t).onclick = hideToast;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { if (document.activeElement !== input) hideToast(); }, 12000);
}

// Views ------------------------------------------------------------------------------------

const q = () => (area ? `?area=${encodeURIComponent(area)}` : "");

// Now: the working view. "Needs a decision" narrows it to what the weekly review is about
// (each card says why), with deliveries since the last review and "Mark review done".
async function viewNow(params = new URLSearchParams()) {
  const focus = params.get("focus") === "1";
  const h0 = location.hash;
  const b = await api("GET", "/api/board" + q());
  if (gone(h0)) return;
  const keep = (rows) => (focus ? rows.filter((i) => i.attention.length) : rows);
  const active = keep(b.active), waiting = keep(b.waiting), inbox = keep(b.inbox), parked = keep(b.parked);
  const last = b.last_review_at ? `Last review ${when(b.last_review_at)}.` : "No review done yet.";
  const n = b.needs_decision;
  const bar = focus
    ? `<div class="decide on"><div><b>${n ? `${plural(n, "item")} need${n === 1 ? "s" : ""} a decision` : "Nothing needs a decision"}</b>
        <span class="muted">· ${last} Resume, hand off, park, drop or add an update; each card says why it is here.</span></div>
        <div class="btns"><button class="primary small" id="reviewed">Mark review done</button><a class="button small" href="#/">Show everything</a></div></div>
      ${b.delivered_since_review.length ? `<details class="panel delivered-since"><summary>Delivered since the last review (${b.delivered_since_review.length})</summary>
        ${byProject(b.delivered_since_review, (i) => card(i, { proj: false, quick: false }))}</details>` : ""}`
    : `<div class="decide">${n ? `<div><b>${plural(n, "item")} need${n === 1 ? "s" : ""} a decision</b> <span class="muted">· ${last}</span></div>
        <a class="button small" href="#/?focus=1">Review them</a>` : `<div class="muted">Nothing needs a decision. ${last}</div>`}</div>`;
  const empty = (txt) => `<li class="empty">${focus ? "Nothing here needs a decision." : txt}</li>`;
  view.innerHTML = `
    ${bar}
    <div class="board">
      <section class="col">
        <h2>Active <span class="muted">${active.length}${focus ? "" : " · drag ⋮⋮ to set priority"}</span></h2>
        <ul class="list" id="active-list">${active.map((i) => card(i, { drag: !focus })).join("") || empty("No active items. Start one from the inbox.")}</ul>
      </section>
      <section class="col">
        <h2>Waiting on others <span class="muted">${waiting.length}</span></h2>
        ${byProject(waiting, (i) => card(i, { proj: false }), empty("No items waiting on others."))}
      </section>
      <section class="col">
        <h2>Inbox <span class="muted">${inbox.length} to triage</span></h2>
        ${byProject(inbox, (i) => card(i, { proj: false }), empty("The inbox is empty. New requests appear here (press N to add one)."))}
      </section>
      ${parked.length ? `<section class="col parked">
        <h2>Parked <span class="muted">${parked.length} · ${focus ? "review date reached" : "set aside until their review date"}</span></h2>
        ${byProject(parked, (i) => card(i, { proj: false }))}
      </section>` : ""}
    </div>`;
  const reload = () => viewNow(params);
  wireCards(view, [...b.active, ...b.waiting, ...b.inbox, ...b.parked, ...b.delivered_since_review], reload);
  if (!focus) enableDrag($("#active-list"), reload);
  if ($("#reviewed")) $("#reviewed").onclick = () => api("POST", "/api/review/done").then(() => { toast("Review marked as done"); location.hash = "#/"; }, fail);
}

// Notepad: one free-form text per item, saved as you type, local to this copy.
function notepadPanel(it, { steps = true } = {}) {
  return `<div class="panel notepad">
    <h3 class="split">Notepad <span class="muted small" id="np-state">${it.notepad ? "Saved" : ""}</span></h3>
    <textarea id="np" rows="8" placeholder="Working notes: meeting notes, open questions, changes to make. Saved automatically; not synced.">${esc(it.notepad || "")}</textarea>
    ${steps ? `<div class="actions"><button type="button" class="small" id="np-steps" title="Select one or more lines first">Add selected lines as steps</button></div>` : ""}
  </div>`;
}

function wireNotepad(it, reload) {
  const ta = $("#np");
  const state = $("#np-state");
  let timer = null;
  let saved = ta.value;
  const save = async () => {
    clearTimeout(timer);
    if (ta.value === saved) return;
    const text = ta.value;
    state.textContent = "Saving…";
    try {
      await api("PUT", `/api/items/${it.id}/notepad`, { text });
      saved = text;
      state.textContent = ta.value === saved ? "Saved" : "Unsaved changes";
    } catch (e) { state.textContent = "Not saved"; fail(e); }
  };
  ta.oninput = () => { state.textContent = "Unsaved changes"; clearTimeout(timer); timer = setTimeout(save, 800); };
  ta.onblur = save;
  // Save before leaving the page (hash change) as well.
  const leave = () => { save(); window.removeEventListener("hashchange", leave); };
  window.addEventListener("hashchange", leave);
  const btn = $("#np-steps");
  if (btn) btn.onclick = async () => {
    const { selectionStart: a, selectionEnd: b, value } = ta;
    // Whole lines touched by the selection.
    const start = value.lastIndexOf("\n", a - 1) + 1;
    const endNl = value.indexOf("\n", Math.max(a, b - 1));
    const block = value.slice(start, endNl === -1 ? value.length : endNl);
    const lines = (a === b ? [] : block.split("\n"))
      .map((l) => l.replace(/^\s*(?:[-*•]|\d+[.)]|\[[ xX]?\])\s*/, "").trim())
      .filter(Boolean);
    if (!lines.length) { toast("Select one or more lines in the notepad first."); return; }
    await save();
    try {
      for (const text of lines) await api("POST", `/api/items/${it.id}/checklist`, { text });
      toast(`${plural(lines.length, "step")} added`);
      reload();
    } catch (e) { fail(e); }
  };
}

async function viewItem(id) {
  let it;
  const h0 = location.hash;
  try { it = await api("GET", `/api/items/${id}`); } catch (e) { view.innerHTML = `<p>Item not found. <a href="#/">Back</a></p>`; return; }
  if (gone(h0)) return;
  const m = it.metrics;
  const editable = it.origin === S.instance && !(it.handover || "").endsWith(":collected");
  const canEdit = (e) => editable && ["status", "reopened", "note"].includes(e.type);
  const ev = it.events.map((e) => `<li><div class="when">${evWhen(e)}</div><div class="what">${eventText(e)}${e.meta?.edited ? ` <span class="muted">· corrected</span>` : e.meta?.backdated ? ` <span class="muted">· logged later</span>` : ""}${e.meta?.via === "assistant" ? ` <span class="muted" title="Added by an AI assistant through the Taskmaster MCP server">· imported</span>` : ""}${canEdit(e) ? `<button class="link small edit-ev no-print" data-eid="${e.id}" title="Correct or remove this entry">Edit</button>` : ""}</div></li>`).join("");
  const opt = (list, v) => list.map((x) => `<option ${x === v ? "selected" : ""}>${esc(x)}</option>`).join("");
  if (it.origin !== S.instance) {
    // Synced from another copy: bare and read-only here.
    view.innerHTML = `
      <p class="no-print"><a href="javascript:history.back()">← Back</a></p>
      <div class="item-head">${it.ref ? `<span class="key big">${esc(it.ref)}</span>` : ""}<h1>${esc(it.title)}</h1>
        <span class="status-pill s-${it.status}">${STATUS_LABEL[it.status]}${it.position ? " · #" + it.position : ""}</span>${projTag(it.project)}</div>
      <div class="alert" style="margin-bottom:1rem">Synced from the <b>${esc(it.origin)}</b> copy: the outline (area, status, size, dates), plus the title and journal text if that copy shares them. Pertains to, description, requester, names, steps and the notepad stay in that copy. Its priority can be set here.</div>
      <div class="grid2">
        <div>${remotePanel(it)}${notepadPanel(it, { steps: false })}<div class="panel"><h3>History</h3><ul class="timeline">${ev}</ul></div></div>
        <div class="panel"><h3>Metrics</h3><dl class="kv">
          <dt>Area</dt><dd>${areaTag(it.area)}</dd>
          ${it.project ? `<dt>Project</dt><dd>${projTag(it.project)}</dd>` : ""}
          ${it.size ? `<dt>Size</dt><dd>${esc(it.size)}</dd>` : ""}
          ${it.due ? `<dt>Due</dt><dd>${dayStr(it.due)}</dd>` : ""}
          ${it.park_until ? `<dt>Parked until</dt><dd>${dayStr(it.park_until)}</dd>` : ""}
          <dt>Received</dt><dd>${when(it.created_at)}</dd>
          ${it.first_delivered_at ? `<dt>First delivered</dt><dd>${when(it.first_delivered_at)} (${fmtDays(m.turnaround_days)})</dd>` : ""}
          <dt>Active time</dt><dd>${fmtDays(m.on_me_days)}</dd>
          <dt>Waiting on others</dt><dd>${fmtDays(m.waiting_days)}</dd>
          <dt>Reopened</dt><dd>${it.reopen_count}×</dd>
        </dl></div>
      </div>`;
    wireNotepad(it, () => viewItem(id));
    wireRemote(it, () => viewItem(id));
    return;
  }
  const ho = it.handover ? it.handover.split(":") : null;
  const hoNote = !ho ? "" : ho[1] === "collected"
    ? `<div class="alert" style="margin-bottom:1rem">Collected by the <b>${esc(ho[0])}</b> copy; read-only here. Once that copy syncs it back, only its outline is kept here.</div>`
    : `<div class="alert" style="margin-bottom:1rem">For the <b>${esc(ho[0])}</b> copy: it moves there, with all fields, the next time that copy syncs. It can still be edited here until then.${it.handover_error ? ` <span class="error">Last attempt: ${esc(it.handover_error)}</span>` : ""}</div>`;
  view.innerHTML = `
    <p class="no-print"><a href="javascript:history.back()">← Back</a></p>
    <div class="item-head">
      ${it.ref ? `<span class="key big" title="Item key: search for it, or give it to an assistant">${esc(it.ref)}</span>` : ""}
      <h1 id="title" contenteditable="plaintext-only" spellcheck="true" title="Click to edit">${esc(it.title)}</h1>
      <span class="status-pill s-${it.status}">${STATUS_LABEL[it.status]}${it.status === "waiting" ? " on " + esc(it.waiting_on) : ""}${it.position ? " · #" + it.position : ""}</span>
      ${projTag(it.project)}
    </div>
    ${hoNote}
    ${it.status === "parked" ? `<div class="alert" style="margin-bottom:1rem">Parked until ${dayStr(it.park_until)}: ${esc(it.park_reason)}</div>` : ""}
    <div class="btns" style="margin-bottom:1rem">${actionsFor(it).map(([s, l]) => `<button data-status="${s}" class="${s === "delivered" ? "primary" : ""}">${l}</button>`).join("")}</div>
    <div class="grid2">
      <div>
        <div class="panel">
          <h3 class="split">Journal entry <span class="muted small">dated; shown in History and the status report</span></h3>
          <form id="note-form"><textarea name="text" rows="3" placeholder="Progress update, e.g. first draft sent, blocked on data access" required></textarea>
          <div class="actions"><button class="primary">Add entry</button></div></form>
        </div>
        ${notepadPanel(it)}
        <div class="panel">
          <h3>Steps</h3>
          <ul class="steps">${it.checklist.map((c) => `<li class="${c.done ? "done" : ""}" data-cid="${c.id}"><input type="checkbox" ${c.done ? "checked" : ""} aria-label="done"><span>${esc(c.text)}</span><button class="link x" title="Remove">✕</button></li>`).join("")}</ul>
          <form id="step-form" class="row"><input name="text" placeholder="Add a step" required style="flex:3"><button style="flex:0 0 auto">Add</button></form>
        </div>
        <div class="panel"><h3 class="split">History <button class="small" id="past-ms" title="Add something that already happened">+ Past milestone</button></h3><ul class="timeline">${ev}</ul></div>
      </div>
      <div>
        <div class="panel">
          <h3>Details</h3>
          <form id="edit-form">
            <label>Project <span class="hint">groups and colors related items</span><input name="project" value="${esc(it.project || "")}" list="projects" autocomplete="off" maxlength="60"></label>
            <label>Pertains to <span class="hint">ticket, product or client; never synced</span><input name="pertains_to" value="${esc(it.pertains_to || "")}" autocomplete="off"></label>
            <label>Description<textarea name="description" rows="3">${esc(it.description)}</textarea></label>
            <div class="row">
              <label>Area<select name="area">${opt(S.areas.includes(it.area) ? S.areas : [...S.areas, it.area], it.area)}</select></label>
              <label>Size<select name="size"><option value="">–</option>${opt(S.sizes, it.size)}</select></label>
            </div>
            <div class="row">
              <label>Requester<input name="requester" value="${esc(it.requester)}" list="people"></label>
              <label>Source<select name="source"><option value="">–</option>${opt(S.sources, it.source)}</select></label>
            </div>
            <div class="row">
              <label>Received<span class="date-time"><input type="date" name="came_in" value="${localDay(it.created_at)}" max="${todayStr()}"><input type="time" name="came_in_time" value="${createdTime(it)}" aria-label="Time received (optional)" title="Time (optional; without one, 9:00 am)"></span></label>
              <label>Due <span class="hint">optional</span><input type="date" name="due" value="${it.due || ""}"></label>
            </div>
            <div class="row">
              <label>Flag after (days without update)<input type="number" min="1" name="nudge_days" value="${it.nudge_days || ""}" placeholder="${it.nudge_after ?? ""} (default)"></label>
            </div>
            <div class="actions"><button class="primary">Save</button></div>
          </form>
        </div>
        <div class="panel">
          <h3>Metrics</h3>
          <dl class="kv">
            <dt>Received</dt><dd>${when(it.created_at)}${it.load_at_intake ? ` · ${it.load_at_intake} other items open` : ""}</dd>
            ${it.first_delivered_at ? `<dt>First delivered</dt><dd>${when(it.first_delivered_at)} (${fmtDays(m.turnaround_days)})</dd>` : ""}
            <dt>Active time</dt><dd>${fmtDays(m.on_me_days)}</dd>
            <dt>Waiting on others</dt><dd>${fmtDays(m.waiting_days)}</dd>
            ${it.workdays ? `<dt></dt><dd class="muted small">Working days: weekends${S.workdays.holidays ? " and holidays" : ""} not counted</dd>` : ""}
            ${m.parked_days ? `<dt>Parked</dt><dd>${fmtDays(m.parked_days)}</dd>` : ""}
            <dt>Reopened</dt><dd>${it.reopen_count}×</dd>
            <dt>Last update</dt><dd>${it.idle_days === 0 ? "today" : it.idle_days + " days ago"}</dd>
          </dl>
        </div>
        <p class="no-print"><button class="link danger" id="del">Delete this item</button> <span class="muted">(Dropping keeps the item in the statistics; deleting removes it.)</span></p>
      </div>
    </div>`;

  const reload = () => viewItem(id);
  wireNotepad(it, reload);
  $$("[data-status]").forEach((b) => b.onclick = async () => { if (await changeStatus(it, b.dataset.status)) reload(); });
  const title = $("#title");
  title.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); title.blur(); } };
  title.onblur = async () => {
    const t = title.textContent.trim();
    if (t && t !== it.title) { await api("PATCH", `/api/items/${id}`, { title: t }).catch(fail); toast("Renamed"); }
    else title.textContent = it.title;
  };
  $("#note-form").onsubmit = async (e) => {
    e.preventDefault();
    await api("POST", `/api/items/${id}/notes`, Object.fromEntries(new FormData(e.target))).then(reload, fail);
  };
  $("#step-form").onsubmit = async (e) => {
    e.preventDefault();
    await api("POST", `/api/items/${id}/checklist`, Object.fromEntries(new FormData(e.target))).then(reload, fail);
  };
  $$(".steps li").forEach((li) => {
    $("input", li).onchange = (e) => api("PATCH", `/api/items/${id}/checklist/${li.dataset.cid}`, { done: e.target.checked }).then(reload, fail);
    $(".x", li).onclick = () => api("DELETE", `/api/items/${id}/checklist/${li.dataset.cid}`).then(reload, fail);
  });
  $("#edit-form").onsubmit = async (e) => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(e.target));
    // The received time is sent only when it was changed (it is stored to the second).
    if (body.came_in_time && (body.came_in_time !== createdTime(it) || body.came_in !== localDay(it.created_at))) body.came_in += `T${body.came_in_time}`;
    delete body.came_in_time;
    await api("PATCH", `/api/items/${id}`, body).then(async () => { toast("Saved"); await loadPeople(); reload(); }, fail);
  };
  $$(".edit-ev").forEach((b) => b.onclick = () => editEvent(it, it.events.find((e) => String(e.id) === b.dataset.eid), reload));
  $("#past-ms").onclick = async () => {
    const r = await ask("Add a past milestone", [
      { name: "status", label: "Milestone", type: "select", options: MILESTONE, value: "delivered" },
      { name: "date", label: "Date", type: "date", required: true, value: todayStr(), max: todayStr() },
      { name: "time", label: "Time (optional; without one, 9:00 am)", type: "time" },
      { name: "waiting_on", label: "Handed to", list: "people", when: "status=waiting" },
      { name: "reason", label: "Details or reason (required for notes, parking and dropping)", type: "textarea" },
      { name: "park_until", label: "Review date (if the item is still parked)", type: "date", when: "status=parked" },
    ], "Add");
    if (!r) return;
    const body = { status: r.status, at: r.time ? `${r.date}T${r.time}` : r.date, waiting_on: r.waiting_on, reason: r.reason, park_until: r.park_until || null };
    await api("POST", `/api/items/${id}/milestones`, body).then(() => { toast("Milestone added"); reload(); }, fail);
  };
  $("#del").onclick = async () => {
    if (!confirm(`Delete “${it.title}” and its history? This cannot be undone. (Dropping keeps the item in the statistics.)`)) return;
    await api("DELETE", `/api/items/${id}`).then(() => { toast("Deleted"); location.hash = "#/"; }, fail);
  };
}

// Correct or remove a milestone or journal entry. The history is checked again as a whole;
// nothing is saved if it no longer adds up.
async function editEvent(it, e, reload) {
  const kind = e.type === "note" ? "note" : e.to_status;
  const day = localDay(e.at);
  const t0 = timeKnown(e) ? hhmm(e.at) : "";
  const r = await ask("Correct this entry", [
    { name: "status", label: "Milestone", type: "select", options: MILESTONE, value: kind },
    { name: "date", label: "Date", type: "date", required: true, value: day, max: todayStr() },
    { name: "time", label: "Time (optional; without one, 9:00 am)", type: "time", value: t0 },
    { name: "waiting_on", label: "Handed to", list: "people", when: "status=waiting", value: e.meta?.waiting_on || "" },
    { name: "reason", label: "Details or reason (required for notes, parking and dropping)", type: "textarea", value: e.detail || "" },
    { name: "park_until", label: "Review date (if the item is still parked)", type: "date", when: "status=parked", value: e.meta?.park_until || "" },
  ], "Save", { extra: "Remove entry" });
  if (!r) return;
  const url = `/api/items/${it.id}/events/${e.id}`;
  if (r.__extra) {
    if (!confirm("Remove this entry from the history? The item's status and statistics are recalculated.")) return;
    return api("DELETE", url).then(() => { toast("Entry removed"); reload(); }, fail);
  }
  const body = { status: r.status, reason: r.reason, waiting_on: r.waiting_on, park_until: r.park_until || null };
  if (r.date !== day || (r.time || "") !== t0) body.at = r.time ? `${r.date}T${r.time}` : r.date;
  await api("PATCH", url, body).then(() => { toast("Entry corrected"); reload(); }, fail);
}

// Changes to another copy's item, collected and applied by that copy at its next sync.
function remotePanel(it) {
  const t = (S.handover_targets || []).find((x) => x.origin === it.origin);
  if (!t) return "";
  const STATE = { pending: "Waiting for the next sync", applied: "Applied", failed: "Not applied" };
  const rows = (it.remote_actions || []).filter((a) => a.state !== "applied" || Date.now() - new Date(a.done_at) < 14 * 864e5);
  return `<div class="panel">
    <h3 class="split">Changes for the ${esc(it.origin)} copy <button class="small" id="remote-add">+ Milestone or journal entry</button></h3>
    ${t.can_collect ? `<p class="muted small">Applied in the ${esc(it.origin)} copy at its next sync, dated when entered here.</p>`
      : `<p class="error small">The ${esc(it.origin)} copy runs version ${esc(t.version || "before 0.2.0")}, which can't collect changes. Update it to 0.3.0 or later.</p>`}
    ${rows.length ? `<ul class="timeline">${rows.map((a) => `<li data-aid="${a.id}"><div class="when">${when(a.payload.at)}</div><div class="what">${remoteText(a.payload)} <span class="muted">· ${STATE[a.state]}${a.state === "applied" && a.done_at ? " " + when(a.done_at) : ""}</span>${a.result ? ` <span class="error">${esc(a.result)}</span>` : ""}${a.state !== "applied" ? ` <button class="link x" title="${a.state === "pending" ? "Cancel" : "Dismiss"}">${a.state === "pending" ? "Cancel" : "Dismiss"}</button>` : ""}</div></li>`).join("")}</ul>` : ""}
  </div>`;
}

function remoteText(p) {
  const d = p.reason ? `: ${esc(p.reason)}` : "";
  if (p.status === "note") return `<b>Journal entry</b>${d}`;
  if (p.status === "waiting") return `<b>Handed off</b> to ${esc(p.waiting_on || "")}${d}`;
  if (p.status === "parked") return `<b>Parked</b> until ${dayStr(p.park_until)}${d}`;
  return `<b>${STATUS_LABEL[p.status]}</b>${d}`;
}

function wireRemote(it, reload) {
  const add = $("#remote-add");
  if (!add) return;
  add.onclick = async () => {
    const r = await ask(`Change for the ${it.origin} copy`, [
      { name: "status", label: "What happened", type: "select", options: [["note", "Journal entry"], ...MILESTONE.filter(([v]) => v !== "note")], value: "note" },
      { name: "date", label: "Date", type: "date", required: true, value: todayStr(), max: todayStr() },
      { name: "time", label: "Time (optional; without one, 9:00 am)", type: "time" },
      { name: "waiting_on", label: "Handed to", list: "people", when: "status=waiting" },
      { name: "reason", label: "Text or reason (required for journal entries, parking and dropping)", type: "textarea" },
      { name: "park_until", label: "Review date", type: "date", when: "status=parked" },
    ], "Queue");
    if (!r) return;
    const at = r.time ? `${r.date}T${r.time}` : r.date;
    await api("POST", `/api/items/${it.id}/remote_actions`, { status: r.status, at, waiting_on: r.waiting_on, reason: r.reason, park_until: r.park_until || null })
      .then(() => { toast(`Queued for the ${esc(it.origin)} copy`); reload(); }, fail);
  };
  $$("[data-aid] .x").forEach((b) => b.onclick = () =>
    api("DELETE", `/api/remote_actions/${b.closest("[data-aid]").dataset.aid}`).then(reload, fail));
}

function eventText(e) {
  const d = e.detail ? `: ${esc(e.detail)}` : "";
  switch (e.type) {
    case "created": return `<b>Received</b> (${STATUS_LABEL[e.to_status]})${e.meta?.load ? `, ${e.meta.load} other items open` : ""}${e.meta?.handed_over ? ", entered in another copy" : ""}`;
    case "note": return e.detail ? `<b>Note:</b> ${esc(e.detail)}` : "<b>Note added</b>";
    case "step": return e.detail ? `✓ Step done: ${esc(e.detail)}` : "✓ Step done";
    case "rank": return e.meta.from ? `<b>Priority changed</b> #${e.meta.from} → #${e.meta.to}${d}` : `<b>Priority changed</b>${d}`;
    case "reopened": return `<b>Reopened</b>${d}`;
    case "notepad": return "Notepad updated";
    case "edit": if (!Object.keys(e.meta).length) return "Edited";
      return `Edited ${Object.keys(e.meta).map((k) => `${k}${k === "description" ? "" : ` → “${esc(e.meta[k].to ?? "")}”`}`).join(", ")}`;
    case "status":
      if (e.to_status === "waiting") return `<b>Handed off</b>${e.meta.waiting_on ? " to " + esc(e.meta.waiting_on) : ""}${d}`;
      if (e.to_status === "parked") return `<b>Parked</b>${e.meta.park_until ? " until " + dayStr(e.meta.park_until) : ""}${d}`;
      if (e.from_status === "waiting" && e.to_status === "active") return `<b>Resumed</b>${d}`;
      return `<b>${STATUS_LABEL[e.to_status]}</b>${d}`;
    default: return esc(e.type) + d;
  }
}

// Decision log: every milestone of the period, item by item, grouped by project.
const LOG_LABEL = { received: "Received", started: "Started", resumed: "Resumed", delivered: "Delivered",
  reopened: "Reopened", dropped: "Dropped", back_to_inbox: "Moved back to the inbox" };
function logEntry(e) {
  let t;
  if (e.kind === "handed_off") t = "Handed off" + (e.waiting_on ? ` to ${esc(e.waiting_on)}` : "");
  else if (e.kind === "parked") t = "Parked" + (e.park_until ? ` until ${dayStr(e.park_until)}` : "");
  else if (e.kind === "priority") t = e.from && e.to ? `Priority ${e.to < e.from ? "raised" : "lowered"} (#${e.from} → #${e.to})` : "Priority changed";
  else t = LOG_LABEL[e.kind] || e.kind;
  return `<span class="muted">${dayStr(e.date)}</span> <b>${t}</b>${e.reason ? ` — ${esc(e.reason)}` : ""}`;
}
function logHtml(log) {
  if (!log.length) return `<p class="muted">No milestones in this period.</p>`;
  const one = (it) => `<div class="log-item"><a href="#/item/${it.id}">${esc(it.title)}</a> <span class="sub">${STATUS_LABEL[it.status]} now</span>
    <ul>${it.entries.map((e) => `<li>${logEntry(e)}</li>`).join("")}</ul></div>`;
  return reportGroups(log, one);
}
// Report lists grouped under project headings (when any item has a project).
function reportGroups(rows, render, wrap = (h) => h) {
  if (!rows.some((r) => r.project)) return wrap(rows.map((r) => render(r)).join(""));
  const groups = new Map();
  rows.forEach((r) => { const k = r.project || ""; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(r); });
  const keys = [...groups.keys()].sort((a, b) => (a === "") - (b === "") || a.localeCompare(b, undefined, { sensitivity: "base" }));
  return keys.map((k) => `<h3 class="group-h">${k ? projTag(k) : "No project"} <span class="n">${groups.get(k).length}</span></h3>${wrap(groups.get(k).map((r) => render(r)).join(""))}`).join("");
}

async function viewReport(params) {
  const rArea = params.get("area") ?? (S.areas.includes("Work") ? "Work" : area);
  const since = params.get("since") || "";
  const qs = new URLSearchParams();
  if (rArea) qs.set("area", rArea);
  if (since) qs.set("since", since);
  const h0 = location.hash;
  const r = await api("GET", "/api/report?" + qs);
  if (gone(h0)) return;
  const prog = (it) => (r.progress[it.id] || []).map((p) => `<div class="sub">· ${esc(p.detail)}</div>`).join("");
  const li = (it, extra = "") => `<li><a href="#/item/${it.id}">${esc(it.title)}</a>${it.requester ? ` <span class="sub">requested by ${esc(it.requester)}</span>` : ""}${extra}${prog(it)}</li>`;
  const list = (rows, f = li) => rows.length ? reportGroups(rows, f, (h) => `<ul>${h}</ul>`) : `<p class="muted">None.</p>`;

  view.innerHTML = `
    <div class="filters no-print">
      <label>Area<select id="r-area"><option value="">All</option>${S.areas.map((a) => `<option ${a === rArea ? "selected" : ""}>${esc(a)}</option>`).join("")}</select></label>
      <label>Since<input type="date" id="r-since" value="${since || localDay(r.since)}"></label>
      <button onclick="window.print()">Print / PDF</button>
      <a class="button" href="/api/report.md?${qs}" download>Download Markdown</a>
      <button class="primary" id="r-done" title="Next report starts from now">Mark as reported</button>
    </div>
    <article class="report panel">
      <h1>${esc(rArea || "All areas")}: status update</h1>
      <p class="muted">Since ${when(r.since)}${r.last_report_at ? "" : ""} · prepared ${new Date().toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" })}</p>
      <section><h2>Delivered (${r.delivered.length})</h2>${list(r.delivered)}</section>
      <section><h2>In progress, in priority order (${r.active.length})</h2>${r.active.length ? `<ol>${r.active.map((it) => li(it, `${it.project ? " " + projTag(it.project) : ""}${it.due ? ` <span class="sub">due ${dayStr(it.due)}</span>` : ""}`)).join("")}</ol>` : `<p class="muted">None.</p>`}</section>
      <section><h2>Waiting on others (${r.waiting.length})</h2>${list(r.waiting, (it) => li(it, ` <span class="sub">— waiting on ${esc(it.waiting_on)}, ${plural(it.waiting_days ?? 0, "day")}</span>`))}</section>
      <section><h2>Decision log</h2><p class="sub">Every milestone since ${dayStr(localDay(r.since))}: hand-offs, resumes, deliveries, priority changes, parking and drops.</p>${logHtml(r.log)}</section>
      <section><h2>New requests (${r.new.length})</h2>${list(r.new, (it) => li(it, ` <span class="sub">· ${STATUS_LABEL[it.status].toLowerCase()}</span>`))}</section>
      ${r.inbox.length ? `<section><h2>Not started yet (${r.inbox.length})</h2>${list(r.inbox)}</section>` : ""}
      ${r.parked.length ? `<section><h2>Parked (${r.parked.length})</h2>${list(r.parked, (it) => li(it, ` <span class="sub">— ${esc(it.park_reason)}; review ${dayStr(it.park_until)}</span>`))}</section>` : ""}
    </article>`;
  const go = () => {
    const p = new URLSearchParams({ area: $("#r-area").value, since: $("#r-since").value });
    location.hash = "#/report?" + p;
  };
  $("#r-area").onchange = go;
  $("#r-since").onchange = go;
  $("#r-done").onclick = () => {
    const qa = rArea ? `?area=${encodeURIComponent(rArea)}` : "";
    api("POST", "/api/report/done" + qa).then(() => { toast("Next report starts from now"); location.hash = "#/report" + (rArea ? `?area=${encodeURIComponent(rArea)}` : ""); }, fail);
  };
}

// Quarterly review -----------------------------------------------------------------------------

function quarterOptions(n = 8) {
  const t = new Date();
  let y = t.getFullYear(), q = Math.floor(t.getMonth() / 3) + 1;
  const out = [];
  for (let i = 0; i < n; i++) {
    out.push([`${y}-${q}`, `Q${q} ${y}${i === 0 ? " (current)" : ""}`]);
    if (--q === 0) { q = 4; y--; }
  }
  return out;
}

async function viewQuarter(params) {
  const opts = quarterOptions();
  const sel = params.get("q") || opts[0][0];
  const [year, qn] = sel.split("-");
  const qArea = params.get("area") ?? "";
  const qs = new URLSearchParams({ year, q: qn });
  if (qArea) qs.set("area", qArea);
  const h0 = location.hash;
  const d = await api("GET", "/api/quarter?" + qs);
  if (gone(h0)) return;
  const s = d.summary, p = d.previous;
  const cmp = (cur, prev, fmt = (v) => v) => `<div class="cmp">${d.previous_label}: ${prev == null ? "–" : fmt(prev)}</div>`;
  const pct = (v) => (v == null ? "–" : Math.round(v * 100) + "%");
  const tile = (v, l, prev, fmt) => `<div class="tile"><div class="v">${v}</div><div class="l">${l}</div>${cmp(null, prev, fmt)}</div>`;
  const last = d.in_progress ? new Date().toLocaleDateString("en-CA") : new Date(new Date(d.end + "T12:00").getTime() - 864e5).toLocaleDateString("en-CA");
  const groupTable = (rows, label) => rows.length ? `<div class="table-wrap"><table><thead><tr><th>${label}</th><th class="num">Received</th><th class="num">Delivered</th><th class="num">Median turnaround</th></tr></thead><tbody>${rows.map((r) => `<tr><td>${esc(r.key)}</td><td class="num">${r.received}</td><td class="num">${r.delivered}</td><td class="num">${fmtDays(r.median_turnaround)}</td></tr>`).join("")}</tbody></table></div>` : `<p class="muted">None.</p>`;
  const months = d.months.filter((m) => !m.future);
  view.innerHTML = `
    <div class="filters no-print">
      <label>Quarter<select id="q-sel">${opts.map(([v, l]) => `<option value="${v}" ${v === sel ? "selected" : ""}>${l}</option>`).join("")}</select></label>
      <label>Area<select id="q-area"><option value="">All</option>${S.areas.map((a) => `<option ${a === qArea ? "selected" : ""}>${esc(a)}</option>`).join("")}</select></label>
      <button onclick="window.print()">Print / PDF</button>
      <a class="button" href="/api/quarter.md?${qs}" download>Download Markdown</a>
    </div>
    <article class="report panel">
      <h1>Quarterly review, ${d.label}: ${esc(qArea || "All areas")}</h1>
      <p class="muted">${dayStr(d.start)} to ${dayStr(last)}${d.in_progress ? " (quarter in progress, figures to date)" : ""} · compared with ${d.previous_label}</p>
      <div class="tiles">
        ${tile(s.received, "received", p.received)}
        ${tile(s.delivered, "delivered", p.delivered)}
        ${tile(fmtDays(s.median_turnaround), "median turnaround", p.median_turnaround, fmtDays)}
        ${tile(fmtDays(s.median_active), "median active time", p.median_active, fmtDays)}
        ${tile(pct(s.share_waiting), "of time waiting on others", p.share_waiting, pct)}
        ${tile(s.reopened, "reopened", p.reopened)}
      </div>
      <section><h2>By month</h2><div class="grid2 q-months"><div>
        ${months.length ? barChart(months.map((m) => ({ label: m.month.split(" ")[0], tip: m.month })), [{ name: "Received", color: "var(--series-1)", values: months.map((m) => m.received) }, { name: "Delivered", color: "var(--series-2)", values: months.map((m) => m.delivered) }], { height: 170 }) : ""}</div>
        <table><thead><tr><th>Month</th><th class="num">Received</th><th class="num">Delivered</th></tr></thead><tbody>${d.months.map((m) => `<tr><td>${m.month}</td><td class="num">${m.future ? "–" : m.received}</td><td class="num">${m.future ? "–" : m.delivered}</td></tr>`).join("")}</tbody></table>
      </div></section>
      <div class="grid2">
        ${qArea ? "" : `<section><h2>By area</h2>${groupTable(d.by_area, "Area")}</section>`}
        <section><h2>By requester</h2>${groupTable(d.by_requester, "Requester")}</section>
        ${d.by_project?.length ? `<section><h2>By project</h2>${groupTable(d.by_project, "Project")}</section>` : ""}
      </div>
      <section><h2>Delivered (${d.delivered.length})</h2>${d.delivered.length ? `<div class="table-wrap"><table><thead><tr><th>Item</th><th>Delivered</th><th class="num">Turnaround</th><th class="num">Active</th><th class="num">Waiting</th><th class="num">Reopens</th></tr></thead><tbody>${d.delivered.map((x) => `<tr><td><a href="#/item/${x.id}">${esc(x.title)}</a> ${projTag(x.project)} <span class="muted">${esc(x.area)}${x.requester ? " · " + esc(x.requester) : ""}</span></td><td>${dayStr(x.delivered)}</td><td class="num">${fmtDays(x.turnaround_days)}</td><td class="num">${fmtDays(x.active_days)}</td><td class="num">${fmtDays(x.waiting_days)}</td><td class="num">${x.reopens}</td></tr>`).join("")}</tbody></table></div>` : `<p class="muted">None.</p>`}</section>
      <section><h2>Decision log</h2><p class="sub">Every milestone in the quarter, item by item: hand-offs, resumes, deliveries, priority changes, parking and drops.</p>${logHtml(d.log)}</section>
      <section><h2>${d.in_progress ? "Open now" : "Carried into next quarter"} (${d.carry_over.length})</h2>${d.carry_over.length ? reportGroups(d.carry_over, (c) => `<li><a href="#/item/${c.id}">${esc(c.title)}</a> <span class="sub">${STATUS_LABEL[c.status]} · ${esc(c.area)} · ${plural(c.age_days, "day")} old</span></li>`, (h) => `<ul>${h}</ul>`) : `<p class="muted">None.</p>`}</section>
    </article>`;
  const go = () => {
    const np = new URLSearchParams({ q: $("#q-sel").value });
    if ($("#q-area").value) np.set("area", $("#q-area").value);
    location.hash = "#/quarter?" + np;
  };
  $("#q-sel").onchange = go;
  $("#q-area").onchange = go;
  wireTips(view);
}

// Charts: thin bars, rounded tops, one axis, hover tooltips. series: [{name, color, values}]
function barChart(cats, series, { height = 200, fmt = (v) => v, unit = "" } = {}) {
  const W = 520, H = height, L = 44, R = 8, T = 10, B = 28;
  const max = Math.max(1, ...series.flatMap((s) => s.values.map((v) => v ?? 0)));
  const nice = niceMax(max);
  const bw = (W - L - R) / cats.length;
  const gap = 2;
  const inner = Math.min(bw * 0.7, 28 * series.length);
  const each = (inner - gap * (series.length - 1)) / series.length;
  const y = (v) => T + (H - T - B) * (1 - v / nice);
  let g = `<g class="grid">`;
  const ticks = [0, nice / 2, nice];
  ticks.forEach((t) => { g += `<line x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}"/>`; });
  g += `</g><g class="axis">`;
  ticks.forEach((t) => { g += `<text x="${L - 6}" y="${y(t) + 4}" text-anchor="end">${fmt(t)}</text>`; });
  const every = Math.ceil(cats.length / 8);
  cats.forEach((c, i) => { if (i % every === 0) g += `<text x="${L + bw * i + bw / 2}" y="${H - 8}" text-anchor="middle">${esc(c.label)}</text>`; });
  g += `</g>`;
  let bars = "";
  cats.forEach((c, i) => {
    const x0 = L + bw * i + (bw - inner) / 2;
    series.forEach((s, j) => {
      const v = s.values[i];
      if (v == null || v === 0) return;
      const x = x0 + j * (each + gap), top = y(v), h = y(0) - top;
      const r = Math.min(4, each / 2, h);
      bars += `<path fill="${s.color}" d="M${x},${y(0)} V${top + r} Q${x},${top} ${x + r},${top} H${x + each - r} Q${x + each},${top} ${x + each},${top + r} V${y(0)} Z"/>`;
    });
    const tip = series.map((s) => `${s.name}: ${s.values[i] == null ? "–" : fmt(s.values[i]) + unit}`).join(" · ");
    bars += `<rect x="${L + bw * i}" y="${T}" width="${bw}" height="${H - T - B}" fill="transparent" data-tip="${esc(c.tip || c.label)} — ${esc(tip)}"/>`;
  });
  return `<div class="chart">${series.length > 1 ? `<div class="legend">${series.map((s) => `<span><i style="background:${s.color}"></i>${esc(s.name)}</span>`).join("")}</div>` : ""}
    <svg viewBox="0 0 ${W} ${H}" role="img">${g}${bars}</svg><div class="tip"></div></div>`;
}
function niceMax(m) {
  const p = Math.pow(10, Math.floor(Math.log10(m)));
  for (const k of [1, 2, 2.5, 5, 10]) if (k * p >= m) return k * p;
  return 10 * p;
}
function wireTips(root) {
  $$(".chart", root).forEach((ch) => {
    const tip = $(".tip", ch);
    $$("[data-tip]", ch).forEach((r) => {
      r.onpointerenter = () => { tip.textContent = r.dataset.tip; tip.style.display = "block"; };
      r.onpointermove = (e) => {
        const b = ch.getBoundingClientRect();
        const x = Math.min(e.clientX - b.left + 12, b.width - tip.offsetWidth);
        tip.style.left = Math.max(0, x) + "px"; tip.style.top = e.clientY - b.top - 34 + "px";
      };
      r.onpointerleave = () => { tip.style.display = "none"; };
    });
  });
}

async function viewStats(params) {
  const days = params.get("days") || "90";
  const h0 = location.hash;
  const s = await api("GET", `/api/stats?days=${days}${area ? "&area=" + encodeURIComponent(area) : ""}`);
  if (gone(h0)) return;
  const sm = s.summary;
  const tile = (v, l) => `<div class="tile"><div class="v">${v}</div><div class="l">${l}</div></div>`;
  const table = (rows, label) => rows.length ? `<div class="table-wrap"><table><thead><tr><th>${label}</th><th class="num">Delivered</th><th class="num">Median turnaround</th><th class="num">Active</th><th class="num">Waiting</th><th class="num">Reopened</th></tr></thead><tbody>${rows.map((r) => `<tr><td>${esc(r.key ?? r.bucket)}${r.range ? ` <span class="muted">(${r.range})</span>` : ""}</td><td class="num">${r.n}</td><td class="num">${fmtDays(r.median_turnaround)}</td><td class="num">${fmtDays(r.median_on_me)}</td><td class="num">${fmtDays(r.median_waiting)}</td><td class="num">${r.reopened}</td></tr>`).join("")}</tbody></table></div>` : `<p class="muted">No items delivered yet.</p>`;
  const weekCats = s.weekly.map((w) => ({ label: dayStr(w.week).replace(/^\w+, /, ""), tip: "Week of " + dayStr(w.week) }));
  const load = s.by_load.filter((b) => b.n);
  view.innerHTML = `
    <div class="filters">
      <label>Period<select id="s-days">${[["30", "30 days"], ["90", "90 days"], ["180", "6 months"], ["365", "1 year"], ["3650", "All time"]].map(([v, l]) => `<option value="${v}" ${v === days ? "selected" : ""}>${l}</option>`).join("")}</select></label>
      <span class="muted">${area ? esc(area) : "All areas"} · delivered since ${dayStr(s.since)} · turnaround = received → first delivered</span>
    </div>
    <div class="tiles">
      ${tile(sm.n, "delivered")}
      ${tile(fmtDays(sm.median_turnaround), "median turnaround")}
      ${tile(fmtDays(sm.median_on_me), "median active time")}
      ${tile(s.share_waiting == null ? "–" : Math.round(s.share_waiting * 100) + "%", "of time spent waiting on others")}
      ${tile(sm.n ? Math.round((sm.reopened / sm.n) * 100) + "%" : "–", "reopened")}
      ${tile(s.now.open, `open now (${s.now.on_me} active or inbox, ${s.now.waiting} waiting)`)}
    </div>
    <div class="grid2">
      <section class="panel"><h2>Received vs delivered, per week</h2>
        ${barChart(weekCats, [{ name: "Received", color: "var(--series-1)", values: s.weekly.map((w) => w.in) }, { name: "Delivered", color: "var(--series-2)", values: s.weekly.map((w) => w.out) }], { fmt: (v) => Math.round(v * 10) / 10 })}
        <details><summary class="muted">Table</summary><table><thead><tr><th>Week of</th><th class="num">Received</th><th class="num">Delivered</th></tr></thead><tbody>${s.weekly.map((w) => `<tr><td>${dayStr(w.week)}</td><td class="num">${w.in}</td><td class="num">${w.out}</td></tr>`).join("")}</tbody></table></details>
      </section>
      <section class="panel"><h2>Turnaround by workload at intake</h2>
        ${load.length ? barChart(load.map((b) => ({ label: b.bucket, tip: `${b.bucket} (${b.range}), ${plural(b.n, "item")}` })), [{ name: "Active time", color: "var(--series-1)", values: load.map((b) => b.median_on_me) }, { name: "Waiting on others", color: "var(--series-2)", values: load.map((b) => b.median_waiting) }], { fmt: (v) => fmtDays(v) }) : `<p class="muted">Available once items have been delivered.</p>`}
        <p class="muted">Median days per item. Workload = number of open items when the item was received, split into thirds of the observed range.</p>
      </section>
    </div>
    <section class="panel"><h2>By workload</h2>${table(s.by_load.filter((b) => b.n), "Workload at intake")}</section>
    <div class="grid2">
      <section class="panel"><h2>By size</h2>${table(s.by_size, "Size")}</section>
      <section class="panel"><h2>By requester</h2>${table(s.by_requester, "Requester")}</section>
    </div>
    <div class="grid2">
      ${area ? "" : `<section class="panel"><h2>By area</h2>${table(s.by_area, "Area")}</section>`}
      <section class="panel"><h2>By source</h2>${table(s.by_source, "Source")}</section>
    </div>
    <section class="panel"><h2>Delivered items</h2>${s.delivered.length ? `<div class="table-wrap"><table><thead><tr><th>Item</th><th>Delivered</th><th class="num">Turnaround</th><th class="num">Active</th><th class="num">Waiting</th><th class="num">Workload</th><th class="num">Reopens</th></tr></thead><tbody>${s.delivered.map((d) => `<tr><td><a href="#/item/${d.id}">${esc(d.title)}</a> <span class="muted">${esc(d.area)}${d.size ? " · " + d.size : ""}</span></td><td>${dayStr(d.delivered)}</td><td class="num">${fmtDays(d.turnaround_days)}</td><td class="num">${fmtDays(d.on_me_days)}</td><td class="num">${fmtDays(d.waiting_days)}</td><td class="num">${d.load}</td><td class="num">${d.reopens}</td></tr>`).join("")}</tbody></table></div>` : `<p class="muted">No items delivered in this period.</p>`}</section>
    ${s.now.oldest_open ? `<p class="muted">Oldest open item: <a href="#/item/${s.now.oldest_open.id}">${esc(s.now.oldest_open.title)}</a>, ${plural(s.now.oldest_open.days, "day")} old. ${s.now.parked} parked.</p>` : ""}`;
  $("#s-days").onchange = (e) => (location.hash = "#/stats?days=" + e.target.value);
  wireTips(view);
}

async function viewAll(params) {
  const st = params.get("status") || "";
  const text = params.get("q") || "";
  const qs = new URLSearchParams();
  if (st) qs.set("status", st);
  if (text) qs.set("q", text);
  if (area) qs.set("area", area);
  const pj = params.get("project");
  if (pj !== null) qs.set("project", pj);
  const grouped = localStorage.getItem("tm-group") !== "0";
  const h0 = location.hash;
  const rows = await api("GET", "/api/items?" + qs);
  if (gone(h0)) return;
  const row = (r) => `<tr><td><a href="#/item/${r.id}">${r.ref ? `<span class="key">${esc(r.ref)}</span>` : ""}${esc(r.title)}</a>${grouped ? "" : " " + projTag(r.project)}</td><td><span class="status-pill s-${r.status}">${STATUS_LABEL[r.status]}</span></td><td>${areaTag(r.area)}</td><td>${esc(r.requester)}</td><td>${r.due ? dayStr(r.due) : ""}</td><td>${when(r.touched_at)}</td></tr>`;
  let body = rows.map(row).join("");
  if (grouped && rows.some((r) => r.project)) {
    const groups = new Map();
    rows.forEach((r) => { const k = r.project || ""; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(r); });
    const keys = [...groups.keys()].sort((a, b) => (a === "") - (b === "") || a.localeCompare(b, undefined, { sensitivity: "base" }));
    body = keys.map((k) => `<tr class="group-row"><th colspan="6"><span class="group-h">${k ? projTag(k) : "No project"} <span class="n">${groups.get(k).length}</span></span></th></tr>${groups.get(k).map(row).join("")}`).join("");
  }
  view.innerHTML = `
    <div class="filters">
      <label>Search<input id="a-q" value="${esc(text)}" placeholder="Title, person or notes"></label>
      <label>Status<select id="a-st"><option value="">Any</option>${S.statuses.map((s) => `<option value="${s}" ${s === st ? "selected" : ""}>${STATUS_LABEL[s]}</option>`).join("")}</select></label>
      ${(S.projects || []).length ? `<label>Project<select id="a-pj"><option value="__any">Any</option><option value="" ${pj === "" ? "selected" : ""}>No project</option>${S.projects.map((p) => `<option ${p.name === pj ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>
      <label class="check"><input type="checkbox" id="a-grp" ${grouped ? "checked" : ""}> Group by project</label>` : ""}
      <a href="/api/export" download="taskmaster-export.json">Export everything (JSON)</a>
    </div>
    <div class="panel table-wrap"><table><thead><tr><th>Item</th><th>Status</th><th>Area</th><th>Requester</th><th>Due</th><th>Updated</th></tr></thead>
    <tbody>${body || `<tr><td colspan="6" class="muted">No matching items.</td></tr>`}</tbody></table></div>`;
  const go = () => {
    const p = new URLSearchParams({ q: $("#a-q").value, status: $("#a-st").value });
    const v = $("#a-pj")?.value;
    if (v != null && v !== "__any") p.set("project", v);
    location.hash = "#/all?" + p;
  };
  $("#a-st").onchange = go;
  if ($("#a-pj")) $("#a-pj").onchange = go;
  if ($("#a-grp")) $("#a-grp").onchange = (e) => { localStorage.setItem("tm-group", e.target.checked ? "1" : "0"); route(); };
  $("#a-q").onkeydown = (e) => { if (e.key === "Enter") go(); };
}

async function viewSettings() {
  view.innerHTML = `
    <h1>Settings</h1>
    <form id="set-form" class="panel">
      <label>Areas <span class="hint">one per line, in display order</span><textarea name="areas" rows="7">${esc(S.areas.join("\n"))}</textarea></label>
      <h3>Flag items without an update after (days)</h3>
      <div class="row">
        <label>Inbox (not triaged)<input type="number" min="1" name="inbox" value="${S.nudge.inbox}"></label>
        <label>Top 3 active<input type="number" min="1" name="active_top" value="${S.nudge.active_top}"></label>
        <label>Other active<input type="number" min="1" name="active" value="${S.nudge.active}"></label>
        <label>Waiting on others<input type="number" min="1" name="waiting" value="${S.nudge.waiting}"></label>
      </div>
      <h3>Count working days only</h3>
      <p class="hint">In these areas, day counts (turnaround, active and waiting time, "updated 3d ago" and the flags) leave out weekends and holidays. Other areas count calendar days.</p>
      <div class="btns" id="wd-areas">${S.areas.map((a) => `<label class="check"><input type="checkbox" name="wd_area" value="${esc(a)}" ${S.workdays.areas.includes(a) ? "checked" : ""}> ${esc(a)}</label>`).join("")}</div>
      <div class="row">
        <label>Holidays<select name="wd_holidays">${Object.entries(S.holiday_presets).map(([v, l]) => `<option value="${v}" ${v === S.workdays.holidays ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>
        <label>Other days off <span class="hint">YYYY-MM-DD, one per line or comma-separated</span><textarea name="wd_extra" rows="2" placeholder="2026-11-27">${esc(S.workdays.extra.join("\n"))}</textarea></label>
      </div>
      <h3>Item keys</h3>
      <div class="row">
        <label>Prefix <span class="hint">items are numbered ${esc(S.ref_prefix)}-1, ${esc(S.ref_prefix)}-2, …; 1-6 letters or digits. Give each copy its own prefix.</span><input name="ref_prefix" value="${esc(S.ref_prefix)}" maxlength="6" autocapitalize="characters" autocomplete="off" style="max-width:8rem"></label>
      </div>
      <div class="actions"><button class="primary">Save</button></div>
    </form>
    ${(S.projects || []).length ? `<section class="panel" id="proj-panel"><h2>Projects</h2>
      <p class="hint">Each project keeps its color everywhere. Projects are created by typing a name in an item's Project field; rename one by editing its items.</p>
      <div class="table-wrap"><table><thead><tr><th>Project</th><th class="num">Open</th><th class="num">Items</th><th>Color</th></tr></thead><tbody>
      ${S.projects.map((p) => `<tr data-proj="${esc(p.name)}"><td>${projTag(p.name)}</td><td class="num">${p.open}</td><td class="num">${p.items}</td>
        <td><div class="swatches">${[0, 1, 2, 3, 4, 5, 6, 7].map((i) => `<button type="button" class="swatch ${p.color === i ? "on" : ""}" style="--pc:var(--a${i})" data-slot="${i}" aria-label="Color ${i + 1}"></button>`).join("")}<button type="button" class="swatch none ${p.color == null ? "on" : ""}" data-slot="" aria-label="No color" title="No color">–</button></div></td></tr>`).join("")}
      </tbody></table></div></section>` : ""}
    <section class="panel" id="sync-panel"><h2>Sync</h2><p class="muted">Loading…</p></section>
    <section class="panel"><h2>iPhone widget</h2>
      <p class="hint">A Home Screen widget of the <a href="/api/today">Today list</a> (overdue, due today, follow-ups, top priorities; working-day areas only on working days), for the free Scriptable app.</p>
      <ol class="hint"><li>On the phone, open <a href="/widget/today.js" target="_blank">the widget script</a> (this copy's address is already in it) and copy all of it.</li>
        <li>In Scriptable, tap +, paste, and name the script.</li>
        <li>Add a Scriptable widget to the Home Screen, then in Edit Widget choose the script.</li></ol>
      <p class="hint">After a Taskmaster update that changes the widget, copy the script again.</p></section>
    <p class="muted">Instance: <b>${esc(S.instance)}</b>. <a href="/api/export" download="taskmaster-export.json">Export everything (JSON)</a></p>`;
  renderSyncPanel();
  $$("#proj-panel [data-slot]").forEach((b) => b.onclick = async () => {
    const name = b.closest("[data-proj]").dataset.proj;
    try {
      S = { ...S, ...(await api("PUT", "/api/settings", { project_colors: { [name]: b.dataset.slot === "" ? null : Number(b.dataset.slot) } })) };
      viewSettings();
    } catch (err) { fail(err); }
  });
  $("#set-form").onsubmit = async (e) => {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.target));
    try {
      S = { ...S, ...(await api("PUT", "/api/settings", {
        areas: f.areas.split("\n"),
        nudge: { inbox: f.inbox, active: f.active, active_top: f.active_top, waiting: f.waiting },
        workdays: {
          areas: $$("[name=wd_area]:checked").map((c) => c.value),
          holidays: f.wd_holidays,
          extra: f.wd_extra.split(/[\s,]+/).filter(Boolean),
        },
        ref_prefix: f.ref_prefix,
      })) };
      toast("Saved");
      renderAreas();
    } catch (err) { fail(err); }
  };
}

// Intake -----------------------------------------------------------------------------------

function openIntake() {
  const dlg = $("#intake");
  const f = $("#intake-form");
  f.reset();
  $("#intake-error").textContent = "";
  f.area.innerHTML = S.areas.map((a) => `<option ${a === area ? "selected" : ""}>${esc(a)}</option>`).join("");
  const targets = S.handover_targets || [];
  $("#target-row").hidden = !targets.length;
  f.handover_to.innerHTML = `<option value="">This copy</option>` + targets.map((t) => `<option value="${esc(t.origin)}">The ${esc(t.origin)} copy</option>`).join("");
  // The area's owner (Settings) decides by default.
  const follow = () => { f.handover_to.value = (S.area_owner || {})[f.area.value] || ""; };
  f.area.onchange = follow;
  follow();
  $("#past").open = false;
  $("#past-rows").innerHTML = "";
  f.came_in.max = todayStr();
  pastToggle();
  dlg.showModal();
  f.title.focus();
}

// One row of the past-work list in the intake form.
function pastRow(status = "delivered") {
  const row = document.createElement("div");
  row.className = "past-row";
  row.innerHTML = `
    <span class="date-time"><input type="date" class="p-at" required max="${todayStr()}" aria-label="Date"><input type="time" class="p-time" aria-label="Time (optional)" title="Time (optional; without one, 9:00 am)"></span>
    <select class="p-status" aria-label="What happened">${MILESTONE.map(([v, l]) => `<option value="${v}" ${v === status ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>
    <input class="p-text" list="people" autocomplete="off">
    <label class="p-until">look again on<input type="date"></label>
    <button type="button" class="link x" title="Remove">✕</button>`;
  const sel = $(".p-status", row);
  const fit = () => {
    const v = sel.value;
    const t = $(".p-text", row);
    t.placeholder = MILESTONE_HINT[v] || "Note (optional)";
    t.required = v !== "delivered" && v !== "active";
    $(".p-until", row).hidden = v !== "parked";
  };
  sel.onchange = fit;
  fit();
  $(".x", row).onclick = () => row.remove();
  $("#past-rows").append(row);
  return row;
}

function pastToggle() {
  const on = $("#past").open;
  $("#start-row").hidden = on;
  $("#intake-form").came_in.required = on;
  $$("#past-rows input, #past-rows select").forEach((x) => x.disabled = !on);
  if (on && !$("#past-rows").children.length) pastRow();
}

async function submitIntake(e) {
  e.preventDefault();
  const f = e.target;
  const d = Object.fromEntries(new FormData(f));
  const body = {
    title: d.title, project: d.project, pertains_to: d.pertains_to, area: d.area, size: d.size, due: d.due || null, requester: d.requester,
    // Sent as chosen ("" = this copy), so the server applies the area's owner only when there is no choice.
    handover_to: $("#target-row").hidden ? undefined : d.handover_to,
    source: d.source, note: d.note, checklist: d.checklist.split("\n"), status: d.start ? "active" : "inbox",
  };
  if ($("#past").open) {
    const history = $$("#past-rows .past-row").map((r) => {
      const status = $(".p-status", r).value;
      const text = $(".p-text", r).value.trim();
      const t = $(".p-time", r).value;
      return { at: $(".p-at", r).value + (t ? `T${t}` : ""), status, waiting_on: status === "waiting" ? text : "",
               reason: status === "waiting" ? "" : text, park_until: $(".p-until input", r).value || null };
    });
    // The item starts Active unless the first milestone is starting work (then it starts in the inbox).
    body.status = history[0]?.status === "active" ? "inbox" : "active";
    body.came_in = d.came_in + (d.came_in_time ? `T${d.came_in_time}` : "");
    body.history = history;
  }
  try {
    const it = await api("POST", "/api/items", body);
    $("#intake").close();
    toast(`${body.history ? "Logged" : "Added"} <a href="#/item/${it.id}" style="color:inherit;text-decoration:underline">${esc(it.title)}</a>${it.handover ? ` for the ${esc(it.handover)} copy` : ""}`);
    await loadPeople();
    route();
  } catch (err) { $("#intake-error").textContent = err.message; }
}

// Suggestions for the name and project fields, and the projects' colors.
async function loadPeople() {
  const [rows, st] = await Promise.all([api("GET", "/api/items").catch(() => []), api("GET", "/api/settings").catch(() => null)]);
  const names = new Set();
  rows.forEach((r) => { if (r.requester) names.add(r.requester); if (r.waiting_on) names.add(r.waiting_on); });
  $("#people").innerHTML = [...names].sort().map((n) => `<option value="${esc(n)}">`).join("");
  if (st) S.projects = st.projects;
  $("#projects").innerHTML = (S.projects || []).map((p) => `<option value="${esc(p.name)}">`).join("");
}

// Stats menu (a popover: Stats, Status report, Quarterly review): placed under its button.
function wireReportsMenu() {
  const btn = $("#reports-btn");
  const menu = $("#reports-menu");
  if (!menu.showPopover) {  // browsers without popovers: the button goes to Stats
    btn.removeAttribute("popovertarget");
    btn.onclick = () => { location.hash = "#/stats"; };
    return;
  }
  menu.addEventListener("beforetoggle", (e) => {
    if (e.newState !== "open") return;
    const r = btn.getBoundingClientRect();
    menu.style.top = `${r.bottom + 6}px`;
    menu.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - Math.min(menu.offsetWidth || 260, window.innerWidth - 16) - 8))}px`;
  });
  $$("a", menu).forEach((a) => a.addEventListener("click", () => menu.hidePopover()));
  window.addEventListener("resize", () => menu.matches(":popover-open") && menu.hidePopover());
}

// Shell ------------------------------------------------------------------------------------

async function renderSyncPanel() {
  const el = $("#sync-panel");
  if (!el) return;
  const o = await api("GET", "/api/outbox").catch(() => null);
  if (!o) { el.innerHTML = `<h2>Sync</h2><p class="error">Could not load the sync status.</p>`; return; }
  // Copies that sync here may have appeared since the page loaded.
  if (o.receives) S = { ...S, ...(await api("GET", "/api/settings").catch(() => ({}))) };
  const parts = [`<h2>Sync</h2>`];
  const UPDATE = "In this copy's folder run <code>git pull</code>, then <code>uv sync --no-dev</code>, then restart it. Data and settings are kept; the database is upgraded automatically.";
  if (o.configured && o.update_required) {
    parts.push(`<div class="alert"><b>Update needed.</b> The other copy can't accept changes from this version (${esc(o.version)}). Changes are kept here until then. ${UPDATE}</div>`);
  } else if (o.configured && o.receiver_newer) {
    parts.push(`<p class="muted">A newer version (${esc(o.receiver_version)}) runs on the receiving copy; this copy is ${esc(o.version)}. Sync still works; updating is optional. ${UPDATE}</p>`);
  }
  if (o.configured) {
    const sh = S.sync_share || {};
    parts.push(`<p>Sends the outline of this copy's items (area, status, size, dates) to <code>${esc(o.url)}</code> every ${Math.round(o.every_seconds / 60)} min, and collects items and changes entered for this copy there.</p>
      <label class="check"><input type="checkbox" id="share-titles" ${sh.titles ? "checked" : ""}> Also share titles</label>
      <label class="check"><input type="checkbox" id="share-details" ${sh.details ? "checked" : ""}> Also share journal entries and the reasons given for status and priority changes</label>
      <p class="muted small">Never shared: Pertains to, description, requester, names in hand-offs, steps and the notepad.</p>
      <dl class="kv"><dt>Last success</dt><dd>${o.last_ok_at ? when(o.last_ok_at) : "never"}</dd>
      <dt>Waiting to send</dt><dd>${o.pending_changes ?? "–"} changes</dd>
      ${o.last_error ? `<dt>Last error</dt><dd class="error">${esc(o.last_error)} (${when(o.last_error_at)})</dd>` : ""}</dl>
      <p class="muted">When the other copy is unreachable, changes are queued and sent on the next successful sync.</p>
      <p><button id="sync-now">Sync now</button></p>`);
  }
  if (o.receives) {
    parts.push(o.received.length
      ? `<p>Receiving from: ${o.received.map((r) => `<b>${esc(r.origin)}</b> (last sync ${when(r.last_contact_at || r.last_push_at)}; version ${esc(r.version || (r.last_push_at ? "before 0.2.0" : "reported with its first item"))}${r.sender_older ? ", older than this copy; updating it is optional" : ""})`).join(", ")}</p>`
      : `<p class="muted">Ready to receive from other copies. Nothing received yet. After another copy's first sync, it is listed here, with <b>Area owners</b> to choose which areas belong to it.</p>`);
    parts.push(`<label class="check"><input type="checkbox" id="hide-synced" ${S.hide_synced ? "checked" : ""}> Hide items synced from other copies (everywhere: lists, report, stats)</label>`);
    const targets = S.handover_targets || [];
    if (targets.length) {
      const own = S.area_owner || {};
      const areas = [...new Set([...S.areas, ...targets.flatMap((t) => Object.keys(t.areas || {}))])];
      const used = (a) => targets.filter((t) => t.areas?.[a]).map((t) => `${t.areas[a]} from ${esc(t.origin)}`).join(", ");
      parts.push(`<h3>Area owners</h3>
        <p class="muted small">New items in an area go to the copy that owns it, without choosing each time (it can still be changed in the form). That copy collects them at its next sync; synced items from all copies show here together.</p>
        <div class="table-wrap"><table id="owners"><thead><tr><th>Area</th><th>Owned by</th><th class="num">Synced items</th></tr></thead><tbody>
        ${areas.map((a) => `<tr><td>${areaTag(a)}</td><td><select data-area="${esc(a)}" aria-label="Owner of ${esc(a)}"><option value="">This copy</option>${targets.map((t) => `<option value="${esc(t.origin)}" ${own[a] === t.origin ? "selected" : ""}>The ${esc(t.origin)} copy</option>`).join("")}</select></td><td class="num muted">${used(a) || "–"}</td></tr>`).join("")}
        </tbody></table></div>`);
    }
  }
  if (!o.configured && !o.receives) parts.push(`<p class="muted">Not configured. See the README, "Sync".</p>`);
  parts.push(`<p class="muted">This copy: version ${esc(o.version)} (sync protocol ${o.protocol}).</p>`);
  el.innerHTML = parts.join("");
  const btn = $("#sync-now");
  if (btn) btn.onclick = async () => {
    btn.disabled = true; btn.textContent = "Syncing…";
    try { const r = await api("POST", "/api/outbox/run"); toast(`Synced: ${r.sent.events} changes, ${r.sent.items} items`); }
    catch (e) { fail(e); }
    renderSyncPanel();
  };
  $$("#share-titles, #share-details").forEach((box) => box.onchange = async () => {
    const sync_share = { titles: $("#share-titles").checked, details: $("#share-details").checked };
    try {
      S = { ...S, ...(await api("PUT", "/api/settings", { sync_share })) };
      toast("Saved. The next sync applies it to all items.");
    } catch (e) { fail(e); }
  });
  $$("#owners select").forEach((sel) => sel.onchange = async () => {
    const area_owner = Object.fromEntries($$("#owners select").map((x) => [x.dataset.area, x.value]).filter(([, v]) => v));
    try {
      S = { ...S, ...(await api("PUT", "/api/settings", { area_owner })) };
      toast(sel.value ? `New ${esc(sel.dataset.area)} items go to the ${esc(sel.value)} copy` : `New ${esc(sel.dataset.area)} items stay in this copy`);
    } catch (e) { fail(e); }
  });
  const hide = $("#hide-synced");
  if (hide) hide.onchange = async () => {
    S = { ...S, ...(await api("PUT", "/api/settings", { hide_synced: hide.checked })) };
    toast(hide.checked ? "Synced items hidden" : "Synced items shown");
  };
}

function renderAreas() {
  const el = $("#areas");
  el.innerHTML = [["", "All"], ...S.areas.map((a) => [a, a])].map(([v, l]) =>
    `<button class="chip ${v === area ? "on" : ""}" data-area="${esc(v)}">${v ? `<span class="dot" style="background:${areaColor(v)}"></span>` : ""}${esc(l)}</button>`).join("");
  $$(".chip", el).forEach((c) => c.onclick = () => {
    area = c.dataset.area;
    localStorage.setItem("tm-area", area);
    renderAreas();
    route();
  });
}

async function route() {
  const [path, qs] = (location.hash.slice(1) || "/").split("?");
  const params = new URLSearchParams(qs || "");
  const name = path.split("/")[1] || "now";
  $$("#nav a, #reports-menu a").forEach((a) => a.classList.toggle("on", a.dataset.route === name));
  const rb = $("#reports-btn");
  rb.classList.toggle("on", rb.dataset.routes.split(" ").includes(name));
  rb.firstChild.textContent = name === "report" ? "Status report " : name === "quarter" ? "Quarterly review " : "Stats ";
  $("#areas").style.display = ["item", "settings", "report", "quarter"].includes(name) ? "none" : "";
  try {
    if (name === "item") await viewItem(path.split("/")[2]);
    else if (name === "review") location.replace("#/?focus=1");  // the old Review page
    else if (name === "report") await viewReport(params);
    else if (name === "quarter") await viewQuarter(params);
    else if (name === "stats") await viewStats(params);
    else if (name === "all") await viewAll(params);
    else if (name === "settings") await viewSettings();
    else await viewNow(params);
  } catch (e) {
    view.innerHTML = `<p class="error">Could not load this page: ${esc(e.message)}</p>`;
  }
}

async function start() {
  S = await api("GET", "/api/settings");
  if (area && !S.areas.includes(area)) area = "";
  const f = $("#intake-form");
  f.size.innerHTML += S.sizes.map((s) => `<option>${s}</option>`).join("");
  f.source.innerHTML += S.sources.map((s) => `<option>${s}</option>`).join("");
  f.onsubmit = submitIntake;
  $("#intake-cancel").onclick = () => $("#intake").close();
  $("#past").ontoggle = pastToggle;
  $("#past-add").onclick = () => pastRow($$("#past-rows .past-row").length ? "active" : "delivered");
  $("#new-btn").onclick = openIntake;
  document.addEventListener("keydown", (e) => {
    const typing = e.target.closest("input, textarea, select, [contenteditable]") || document.querySelector("dialog[open]");
    if (!typing && !e.metaKey && !e.ctrlKey && !e.altKey && e.key.toLowerCase() === "n") { e.preventDefault(); openIntake(); }
  });
  window.addEventListener("hashchange", route);
  wireReportsMenu();
  renderAreas();
  loadPeople();
  route();
}

start();
