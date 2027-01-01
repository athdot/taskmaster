// Taskmaster "Today" widget for Scriptable (iOS): https://scriptable.app
// Shows what matters most today from a Taskmaster copy's /api/today: overdue, due today,
// follow-ups, then the top of the ranking. Areas that count working days (Settings) are
// left out on weekends, holidays and extra days off.
//
// Setup: open <Taskmaster address>/widget/today.js on the phone (the address is filled in
// there), copy it into a new Scriptable script, add a Scriptable widget (small, medium or
// large) to the Home Screen and choose this script. Parameter, if set, overrides the address.
// Tap a row to open that item; tap elsewhere to open Taskmaster.

const DEFAULT_URL = "http://127.0.0.1:8000";
const REFRESH_MINUTES = 30;

const BASE = ((args.widgetParameter || DEFAULT_URL) + "").trim().replace(/\/+$/, "");
const FAMILY = config.widgetFamily || "medium";
const ROWS = { small: 3, medium: 4, large: 10, extraLarge: 10 }[FAMILY] || 4;

const INK = Color.dynamic(new Color("#1C1F26"), new Color("#F2F4F8"));
const DIM = Color.dynamic(new Color("#6B7280"), new Color("#9AA3B2"));
const BG = Color.dynamic(new Color("#FFFFFF"), new Color("#15181E"));
const WHY = {
  overdue: { label: "Overdue", color: Color.dynamic(new Color("#C62828"), new Color("#FF6B6B")) },
  due_today: { label: "Due today", color: Color.dynamic(new Color("#B45309"), new Color("#FBBF24")) },
  follow_up: { label: "Follow up", color: Color.dynamic(new Color("#1D4ED8"), new Color("#7AA7FF")) },
  top: { label: "", color: Color.dynamic(new Color("#374151"), new Color("#C9D1DD")) },
  review_date: { label: "Review", color: Color.dynamic(new Color("#6D28D9"), new Color("#B794F6")) },
  triage: { label: "Triage", color: Color.dynamic(new Color("#6B7280"), new Color("#9AA3B2")) },
};

const fm = FileManager.local();
const CACHE = fm.joinPath(fm.documentsDirectory(), "taskmaster-today.json");

async function load() {
  try {
    const req = new Request(`${BASE}/api/today?limit=${ROWS}`);
    req.timeoutInterval = 10;
    const data = await req.loadJSON();
    if (req.response && req.response.statusCode === 404) throw new Error("This Taskmaster copy needs version 0.5.2 or later.");
    if (!data || !Array.isArray(data.items)) throw new Error("Unexpected reply from Taskmaster.");
    data.fetched = Date.now();
    fm.writeString(CACHE, JSON.stringify(data));
    return { data, offline: false };
  } catch (e) {
    if (fm.fileExists(CACHE)) return { data: JSON.parse(fm.readString(CACHE)), offline: true };
    return { data: null, offline: true, error: String(e && e.message || e) };
  }
}

function text(stack, s, size, color, weight) {
  const t = stack.addText(s);
  t.font = weight === "bold" ? Font.boldSystemFont(size)
    : weight === "medium" ? Font.mediumSystemFont(size) : Font.systemFont(size);
  t.textColor = color;
  t.lineLimit = 1;
  return t;
}

function timeOf(ms) {
  const f = new DateFormatter();
  f.useNoDateStyle();
  f.useShortTimeStyle();
  return f.string(new Date(ms));
}

function header(w, data, offline) {
  const h = w.addStack();
  h.centerAlignContent();
  const d = new DateFormatter();
  d.dateFormat = FAMILY === "small" ? "EEE d" : "EEEE, MMM d";
  text(h, "Today", FAMILY === "small" ? 15 : 17, INK, "bold");
  h.addSpacer(6);
  text(h, d.string(new Date()), 13, DIM);
  h.addSpacer();
  if (data && FAMILY !== "small") {
    const bits = [];
    if (data.off_areas && data.off_areas.length) bits.push(`${data.off_areas.join(", ")} off`);
    if (offline && data.fetched) bits.push(`offline · ${timeOf(data.fetched)}`);
    else if (data.total > data.items.length) bits.push(`${data.total} in all`);
    if (bits.length) text(h, bits.join(" · "), 12, DIM);
  }
}

function row(w, it) {
  const r = w.addStack();
  r.centerAlignContent();
  r.url = `${BASE}/${it.path}`;
  const why = WHY[it.why] || WHY.top;
  const dot = r.addStack();
  dot.size = new Size(6, 6);
  dot.cornerRadius = 3;
  dot.backgroundColor = why.color;
  r.addSpacer(8);
  if (it.ref && FAMILY !== "small") {
    text(r, it.ref, 12, DIM, "medium");
    r.addSpacer(6);
  }
  const t = text(r, it.title || "(untitled)", FAMILY === "small" ? 13 : 15, INK);
  t.minimumScaleFactor = 0.85;
  r.addSpacer();
  if (FAMILY !== "small") {
    const label = it.why === "follow_up" && it.waiting_on ? `Follow up: ${it.waiting_on}` : why.label;
    if (label) {
      r.addSpacer(6);
      text(r, label, 12, why.color, "medium");
    }
  }
}

async function build() {
  const { data, offline, error } = await load();
  const w = new ListWidget();
  w.backgroundColor = BG;
  w.setPadding(14, 16, 14, 16);
  w.url = BASE;
  w.refreshAfterDate = new Date(Date.now() + REFRESH_MINUTES * 60000);
  header(w, data, offline);
  w.addSpacer(FAMILY === "small" ? 6 : 8);
  if (!data) {
    text(w, "Can't reach Taskmaster", 14, INK, "medium");
    w.addSpacer(2);
    const e = text(w, error && /Taskmaster/.test(error) ? error : `Check the address (${BASE}) and the network.`, 12, DIM);
    e.lineLimit = 3;
  } else if (!data.items.length) {
    text(w, data.off_areas && data.off_areas.length ? "Day off: nothing due." : "Nothing pressing today.", 14, DIM);
  } else {
    data.items.slice(0, ROWS).forEach((it, i) => {
      if (i) w.addSpacer(FAMILY === "large" ? 9 : 6);
      row(w, it);
    });
  }
  w.addSpacer();
  return w;
}

const widget = await build();
if (config.runsInWidget) Script.setWidget(widget);
else if (FAMILY === "large") await widget.presentLarge();
else if (FAMILY === "small") await widget.presentSmall();
else await widget.presentMedium();
Script.complete();
