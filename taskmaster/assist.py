"""Changes proposed by an AI assistant (the MCP server in scripts/mcp_server.py, or any client of
/api/assist/*): look things up, preview a batch of changes, apply the ones the owner confirmed.

Every change goes through items.py (or handover.py on a receiving copy), so it leaves the same
events as the UI. Each change may carry a `source_ref` (the email, message or meeting it came
from): applied refs are kept in `source_refs`, and a change whose ref was applied before is
skipped, so importing the same week twice adds nothing. Events written here are tagged
`meta.via = "assistant"` (shown as "imported" in History). Neither is synced.
"""

import re
import sqlite3
from datetime import timedelta

from . import db, handover, items, sync

MAX_CHANGES = 50
ACTIONS = ("create", "milestone", "update", "step")
MILESTONE_TYPES = items.MILESTONES  # active, waiting, delivered, parked, dropped, note
CREATE_FIELDS = ("title", "area", "project", "pertains_to", "description", "requester", "source",
                 "size", "due")
UPDATE_FIELDS = CREATE_FIELDS + ("nudge_days",)
STOP = set("a an and are as at be by for from in into is it of on or re fw fwd the to with "
           "about update request follow up new".split())


class Skip(Exception):
    """A change that is already in place (reported as skipped, not as an error)."""


# Reading -----------------------------------------------------------------------------------

def _day(ts):
    return db.local_date(ts).isoformat() if ts else None


def compact(r: dict) -> dict:
    """An item as the assistant sees it in lists."""
    out = {"key": r.get("ref") or None, "id": r["id"], "title": r["title"], "status": r["status"],
           "area": r["area"]}
    for k in ("project", "pertains_to", "requester", "waiting_on", "due", "park_until"):
        if r.get(k):
            out[k] = r[k]
    out["received"] = _day(r["created_at"])
    out["last_activity"] = _day(r["touched_at"])
    if r.get("delivered_at"):
        out["delivered"] = _day(r["delivered_at"])
    if r["origin"] != db.INSTANCE:
        out["synced_from"] = r["origin"]  # read-only here; milestones go to that copy
    if r.get("handover") and not r["handover"].endswith(":collected"):
        out["waiting_for_copy"] = r["handover"]
    return out


def context(conn) -> dict:
    """What an assistant needs before proposing anything: the vocabulary and what's open."""
    st = db.settings(conn)
    rows = [dict(r) for r in conn.execute("SELECT * FROM items")]
    open_ = [r for r in rows if r["status"] in (*items.OPEN, "parked")]
    open_.sort(key=lambda r: (items.STATUSES.index(r["status"]), r["rank"] is None, r["rank"] or 0,
                              r["created_at"]))
    since = (db.today() - timedelta(days=30)).isoformat()
    closed = [r for r in rows if r["status"] in ("delivered", "dropped") and r["closed_at"]
              and _day(r["closed_at"]) >= since]
    closed.sort(key=lambda r: r["closed_at"], reverse=True)
    people = {}
    for r in rows:
        for name in (r["requester"], r["waiting_on"]):
            if name:
                people[name] = people.get(name, 0) + 1
    return {
        "copy": db.INSTANCE,
        "today": db.today().isoformat(),
        "timezone": getattr(db.TZ, "key", None) or str(db.TZ),
        "key_prefix": db.ref_prefix(conn),
        "areas": st["areas"],
        "area_owner": handover.area_owners(conn) if sync.receives() else {},
        "projects": [{"name": p["name"], "open": p["open"], "total": p["items"]}
                     for p in items.projects(conn)],
        "people": sorted(people, key=lambda n: -people[n])[:40],
        "sources": items.SOURCES,
        "sizes": items.SIZES,
        "statuses": {
            "inbox": "received, not triaged yet",
            "active": "being worked on by the owner (next step is with the owner)",
            "waiting": "handed off; the next step is with someone else (waiting_on)",
            "parked": "set aside on purpose until a review date",
            "delivered": "finished and handed over; a later 'active' milestone reopens it",
            "dropped": "closed without delivering",
        },
        "milestone_types": list(MILESTONE_TYPES),
        "open_items": [compact(r) for r in open_[:200]],
        "closed_last_30_days": [compact(r) for r in closed[:60]],
    }


def _words(*texts) -> set[str]:
    out = set()
    for t in texts:
        out |= {w for w in re.findall(r"[a-z0-9]+", (t or "").lower()) if len(w) > 1 and w not in STOP}
    return out


WEIGHTS = {"title": 3, "pertains_to": 3, "project": 2, "requester": 2, "waiting_on": 2,
           "description": 1, "notepad": 1}


def find(conn, q: str = "", status: str | None = None, area: str | None = None,
         project: str | None = None, limit: int = 25) -> list[dict]:
    """Items matching any of the words in q (best matches first), with the fields that matched."""
    sql, args = "SELECT * FROM items WHERE 1=1", []
    if status:
        statuses = [s.strip() for s in status.split(",") if s.strip()]
        sql += f" AND status IN ({','.join('?' * len(statuses))})"
        args += statuses
    if area:
        sql += " AND area = ? COLLATE NOCASE"
        args.append(area)
    if project:
        sql += " AND project = ? COLLATE NOCASE"
        args.append(project)
    rows = [dict(r) for r in conn.execute(sql, args)]
    words = _words(q)
    key = (q or "").strip().upper()
    found = []
    for r in rows:
        if key and r["ref"] and r["ref"].upper() == key:
            found.append((100, r, ["key"]))
            continue
        if not words:
            found.append((0, r, []))
            continue
        score, hits = 0, []
        for field, w in WEIGHTS.items():
            n = len(words & _words(r[field]))
            if n:
                score += n * w
                hits.append(field)
        if score:
            found.append((score, r, hits))
    found.sort(key=lambda t: t[1]["touched_at"], reverse=True)  # then best score, open before closed
    found.sort(key=lambda t: (-t[0], t[1]["status"] in ("delivered", "dropped")))
    out = []
    for score, r, hits in found[:max(1, min(int(limit or 25), 100))]:
        c = compact(r)
        if hits:
            c["matched"] = hits
        out.append(c)
    return out


def item(conn, key: str) -> dict:
    """One item in full: fields, notepad, steps, and its history (oldest first)."""
    it = items.get(conn, items.resolve(conn, key))
    refs = [r["ref"] for r in conn.execute("SELECT ref FROM source_refs WHERE item_id = ? ORDER BY at",
                                           (it["id"],))]
    history = []
    for e in sorted(it["events"], key=lambda e: (e["at"], e["id"])):
        if e["type"] in ("notepad", "edit", "rank", "step"):
            continue
        local = db.parse_ts(e["at"]).astimezone(db.TZ)
        timed = e["meta"].get("time", (local.hour, local.minute) != (12, 0)) if e["meta"].get("backdated") else True
        h = {"event_id": e["id"], "date": local.strftime("%Y-%m-%d %H:%M" if timed else "%Y-%m-%d"),
             "type": {"created": "received", "reopened": "reopened"}.get(e["type"], e["type"])}
        if e["type"] in ("status", "reopened"):
            h["type"] = e["to_status"] if e["type"] == "status" else "reopened (active again)"
        if e["detail"]:
            h["note"] = e["detail"]
        if e["meta"].get("waiting_on"):
            h["waiting_on"] = e["meta"]["waiting_on"]
        if e["meta"].get("park_until"):
            h["park_until"] = e["meta"]["park_until"]
        if e["meta"].get("via") == "assistant":
            h["imported"] = True
        history.append(h)
    out = compact(it)
    out.update({
        "description": it["description"] or None,
        "source": it["source"] or None,
        "size": it["size"] or None,
        "notepad": it["notepad"] or None,
        "steps": [{"text": c["text"], "done": bool(c["done"])} for c in it["checklist"]],
        "history": history,
        "imported_from": refs,
    })
    pending = [a for a in it["remote_actions"] if a["state"] != "applied"]
    if pending:
        out["pending_for_other_copy"] = [{"type": a["kind"], "state": a["state"], **a["payload"]}
                                         for a in pending]
    return {k: v for k, v in out.items() if v not in (None, [], "")}


# Changes -----------------------------------------------------------------------------------

def _similar(conn, title: str, pertains_to: str = "", project: str = "") -> list[dict]:
    """Existing items that look like the same piece of work (shared words)."""
    mine = _words(title, pertains_to, project)
    if not mine:
        return []
    out = []
    for r in conn.execute("SELECT * FROM items"):
        theirs = _words(r["title"], r["pertains_to"], r["project"])
        if not theirs:
            continue
        score = len(mine & theirs) / len(mine | theirs)
        if score >= 0.3:
            out.append((score, dict(r)))
    out.sort(key=lambda t: -t[0])
    return [{**{k: v for k, v in compact(r).items() if k in ("key", "title", "status", "area", "project",
                                                              "pertains_to", "received")},
             "similarity": round(s, 2)} for s, r in out[:3]]


def _area(conn, value) -> str:
    areas = db.settings(conn)["areas"]
    for a in areas:
        if a.lower() == str(value or "").strip().lower():
            return a
    raise items.Invalid(f"Unknown area {value!r}. Areas: {', '.join(areas)}.")


def _when(ch) -> str | None:
    """The date (or date and time) a milestone happened; None = now."""
    at = ch.get("date") or ch.get("at")
    if at in (None, ""):
        return None
    return str(at).strip()


def _entry(m: dict, n: str) -> dict:
    """A milestone in items._add_history's shape."""
    if not isinstance(m, dict):
        raise items.Invalid(f"{n}: each milestone must be an object.")
    kind = m.get("type") or m.get("status")
    if kind not in MILESTONE_TYPES:
        raise items.Invalid(f"{n}: type must be one of: {', '.join(MILESTONE_TYPES)}.")
    at = _when(m)
    if not at:
        raise items.Invalid(f"{n}: a date is required.")
    return {"status": kind, "at": at, "reason": m.get("note") or m.get("reason") or "",
            "waiting_on": m.get("waiting_on") or "", "park_until": m.get("park_until")}


def _describe_milestone(kind, m) -> str:
    what = {"active": "work started / back on the owner", "waiting": f"handed off to {m.get('waiting_on')}",
            "delivered": "delivered", "parked": f"parked until {m.get('park_until') or '?'}",
            "dropped": "dropped", "note": "journal entry"}[kind]
    return what + (f" ({_when(m)})" if _when(m) else " (now)")


def _create(conn, ch: dict) -> dict:
    data = {k: ch[k] for k in CREATE_FIELDS if ch.get(k) not in (None, "")}
    data["area"] = _area(conn, ch.get("area"))
    if not (data.get("title") or "").strip():
        raise items.Invalid("A title is required.")
    if data.get("source") and data["source"] not in items.SOURCES:
        raise items.Invalid(f"Source must be one of: {', '.join(items.SOURCES)}.")
    status = ch.get("status") or "inbox"
    if status not in ("inbox", "active"):
        raise items.Invalid("A new item starts as inbox or active; later states go in milestones.")
    data["status"] = status
    if ch.get("received") or ch.get("came_in"):
        data["came_in"] = str(ch.get("received") or ch.get("came_in")).strip()
    ms = ch.get("milestones") or []
    if not isinstance(ms, list):
        raise items.Invalid("milestones must be a list.")
    data["history"] = [_entry(m, f"milestone {i}") for i, m in enumerate(ms, 1)]
    if ch.get("note"):
        data["note"] = str(ch["note"])
    steps = ch.get("steps") or []
    if not isinstance(steps, list):
        raise items.Invalid("steps must be a list of texts.")
    data["checklist"] = [str(s) for s in steps]
    target = ch.get("handover_to")
    if target is None and sync.receives():
        target = handover.owner_for(conn, data["area"])
    if target:
        it = handover.create_for(conn, str(target), data)
    else:
        it = items.create(conn, data)
    parts = [f"{'Received' if data.get('came_in') else 'New'} in {data['area']}"
             + (f" · {data['project']}" if data.get("project") else "")]
    if data["history"]:
        parts.append(", ".join(_describe_milestone(m["status"], {**m, "date": m["at"], "note": m["reason"]})
                               for m in data["history"]))
    if target:
        parts.append(f"saved for the {target} copy (it collects it at its next sync)")
    return {"item": it, "summary": f"Create {it['ref']} “{it['title']}”: " + "; ".join(parts)}


def _milestone(conn, ch: dict) -> dict:
    item_id = items.resolve(conn, ch.get("item"))
    row = items._row(conn, item_id)
    kind = ch.get("type") or ch.get("status")
    if kind not in MILESTONE_TYPES:
        raise items.Invalid(f"type must be one of: {', '.join(MILESTONE_TYPES)}.")
    at = _when(ch)
    note = str(ch.get("note") or ch.get("reason") or "")
    if row["origin"] != db.INSTANCE:
        it = handover.queue_action(conn, item_id, {"status": kind, "at": at, "reason": note,
                                                   "waiting_on": ch.get("waiting_on"),
                                                   "park_until": ch.get("park_until")})
        extra = f"; sent to the {row['origin']} copy at its next sync"
    elif at:
        it = items.add_milestone(conn, item_id, _entry({**ch, "type": kind}, "milestone"))
        extra = ""
    elif kind == "note":
        it = items.add_note(conn, item_id, note)
        extra = ""
    else:
        it = items.set_status(conn, item_id, {"status": kind, "reason": note,
                                              "waiting_on": ch.get("waiting_on"),
                                              "park_until": ch.get("park_until")})
        extra = ""
    return {"item": it, "summary": f"{it['ref'] or it['title']} “{it['title']}”: "
            + _describe_milestone(kind, ch) + (f": {note}" if note and kind == "note" else "") + extra}


def _update(conn, ch: dict) -> dict:
    item_id = items.resolve(conn, ch.get("item"))
    fields = ch.get("fields") if isinstance(ch.get("fields"), dict) else {}
    data = {k: v for k, v in fields.items() if k in UPDATE_FIELDS}
    if "area" in data:
        data["area"] = _area(conn, data["area"])
    if fields.get("received") or fields.get("came_in"):
        data["came_in"] = str(fields.get("received") or fields.get("came_in"))
    unknown = sorted(set(fields) - set(UPDATE_FIELDS) - {"received", "came_in"})
    if unknown:
        raise items.Invalid(f"Fields that can't be changed here: {', '.join(unknown)}. "
                            f"Changeable: {', '.join(UPDATE_FIELDS)}, received.")
    if not data:
        raise items.Invalid("Nothing to change: give fields.")
    before = items.get(conn, item_id, full=False)
    if all(before.get(k) == items._clean({k: v}).get(k) for k, v in data.items() if k != "came_in") \
            and "came_in" not in data:
        raise Skip("Already set; nothing to change.")
    it = items.update(conn, item_id, data)
    changed = [k for k in data if k != "came_in" and before.get(k) != it.get(k)]
    if "came_in" in data and before["created_at"] != it["created_at"]:
        changed.append("received")
    return {"item": it, "summary": f"{it['ref']} “{it['title']}”: "
            + (f"change {', '.join(changed)}" if changed else "no change (already set)")}


def _step(conn, ch: dict) -> dict:
    item_id = items.resolve(conn, ch.get("item"))
    text = " ".join(str(ch.get("text") or "").split())
    if conn.execute("SELECT 1 FROM checklist WHERE item_id = ? AND text = ? COLLATE NOCASE",
                    (item_id, text)).fetchone():
        raise Skip("The item already has this step.")
    it = items.add_check(conn, item_id, text)
    return {"item": it, "summary": f"{it['ref']} “{it['title']}”: add step “{str(ch.get('text')).strip()}”"}


RUN = {"create": _create, "milestone": _milestone, "update": _update, "step": _step}


def _apply(conn, changes: list, similar_in) -> list[dict]:
    results, seen = [], set()
    token = items.EVENT_TAGS.set({"via": "assistant"})
    try:
        for n, ch in enumerate(changes, 1):
            res = {"n": n, "action": ch.get("action") if isinstance(ch, dict) else None}
            try:
                if not isinstance(ch, dict) or ch.get("action") not in ACTIONS:
                    raise items.Invalid(f"action must be one of: {', '.join(ACTIONS)}.")
                ref = str(ch.get("source_ref") or "").strip()[:500]
                if ref:
                    res["source_ref"] = ref
                    done = conn.execute("SELECT s.at, i.ref, i.title FROM source_refs s LEFT JOIN items i "
                                        "ON i.id = s.item_id WHERE s.ref = ? AND s.kind = ?",
                                        (ref, ch["action"])).fetchone()
                    if done or (ref, ch["action"], str(ch.get("item") or "")) in seen:
                        res["result"] = "skipped"
                        res["message"] = ("Already imported" + (f" on {_day(done['at'])}" if done else
                                          " earlier in this batch")
                                          + (f" ({done['ref']} “{done['title']}”)" if done and done["ref"] else
                                             " (that item was deleted since)" if done else "") + ".")
                        results.append(res)
                        continue
                if ch["action"] == "create":
                    res["possible_duplicates"] = similar_in(ch)
                out = RUN[ch["action"]](conn, ch)
                it = out["item"]
                if ref:
                    seen.add((ref, ch["action"], str(ch.get("item") or "")))
                    conn.execute("INSERT OR IGNORE INTO source_refs(ref, item_id, kind, at) VALUES(?, ?, ?, ?)",
                                 (ref, it["id"], ch["action"], db.now()))
                    conn.commit()
                res.update(result="ok", key=it.get("ref") or None, title=it["title"], summary=out["summary"])
                if not res.get("possible_duplicates"):
                    res.pop("possible_duplicates", None)
            except Skip as e:
                conn.rollback()
                res.update(result="skipped", message=str(e))
            except (items.Invalid, KeyError, ValueError) as e:
                conn.rollback()
                res["result"] = "error"
                msg = f"No item {e.args[0]!r}." if isinstance(e, KeyError) else str(e)
                if ch.get("action") == "milestone" if isinstance(ch, dict) else False:
                    msg = msg.replace("Milestone 1 is", "The milestone is").replace("Milestone 1: ", "")
                res["message"] = msg
            results.append(res)
    finally:
        items.EVENT_TAGS.reset(token)
    return results


def run(conn, changes, apply: bool) -> dict:
    """Preview (apply=False: done on an in-memory copy, nothing saved) or apply a batch."""
    if not isinstance(changes, list) or not changes:
        raise items.Invalid("changes must be a non-empty list.")
    if len(changes) > MAX_CHANGES:
        raise items.Invalid(f"At most {MAX_CHANGES} changes at a time; split the batch.")

    def similar(ch):  # against the data as it is, not the copy being changed
        others = _similar(conn, str(ch.get("title") or ""), str(ch.get("pertains_to") or ""),
                          str(ch.get("project") or ""))
        return others

    if apply:
        results = _apply(conn, changes, similar)
    else:
        scratch = sqlite3.connect(":memory:", check_same_thread=False)
        scratch.row_factory = sqlite3.Row
        conn.commit()
        conn.backup(scratch)
        scratch.execute("PRAGMA foreign_keys = ON")
        try:
            results = _apply(scratch, changes, similar)
        finally:
            scratch.close()
    counts = {k: sum(r["result"] == k for r in results) for k in ("ok", "skipped", "error")}
    return {"applied": apply, "counts": counts, "results": results,
            "note": None if apply else "Preview only: nothing was saved. Keys of new items are what "
                                        "they will be if nothing else is added first."}

