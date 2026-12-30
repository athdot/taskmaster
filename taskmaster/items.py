"""Items and their life cycle. All writes go through here so each one leaves an event."""

import json
import sqlite3
from datetime import UTC, date, datetime, time, timedelta

from . import db

# inbox: captured, not triaged yet. active: the ball is with me. waiting: the ball is with
# someone else. parked: set aside on purpose, comes back on park_until. delivered: handed over
# (can be reopened). dropped: decided not to do it.
STATUSES = ["inbox", "active", "waiting", "parked", "delivered", "dropped"]
OPEN = ("inbox", "active", "waiting")
RANKED = ("active", "waiting")
SOURCES = ["verbal", "email", "chat", "meeting", "ticket", "self", "other"]
SIZES = ["S", "M", "L", "XL"]

EDITABLE = {"title", "pertains_to", "description", "area", "requester", "source", "size", "due", "nudge_days"}


class Invalid(ValueError):
    pass


def _event(conn, item_id, type_, *, from_status=None, to_status=None, detail="", meta=None, at=None):
    conn.execute(
        "INSERT INTO events(item_id, at, type, from_status, to_status, detail, meta) "
        "VALUES(?, ?, ?, ?, ?, ?, ?)",
        (item_id, at or db.now(), type_, from_status, to_status, detail or "", json.dumps(meta or {})),
    )


def _check_date(value, field):
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise Invalid(f"{field.capitalize()} must be a date (YYYY-MM-DD).")


def _past_ts(value, field) -> str:
    """A past moment from 'YYYY-MM-DD' (taken as noon, local time) or 'YYYY-MM-DDTHH:MM'."""
    try:
        if isinstance(value, str) and len(value) == 10:
            d = date.fromisoformat(value)
            if d == db.today():
                return db.now()  # "today" means now, so it sorts after today's events
            local = datetime.combine(d, time(12, 0), db.TZ)
        else:
            local = datetime.fromisoformat(value)
            local = local.replace(tzinfo=db.TZ) if local.tzinfo is None else local
    except (TypeError, ValueError):
        raise Invalid(f"{field.capitalize()} must be a date (YYYY-MM-DD) or a date and time.")
    ts = local.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    if ts > db.now():
        raise Invalid(f"{field.capitalize()} cannot be in the future.")
    return ts


def _clean(fields: dict) -> dict:
    out = {}
    for k, v in fields.items():
        if k not in EDITABLE:
            continue
        if k == "due":
            v = _check_date(v, "due")
        elif k == "nudge_days":
            v = int(v) if v not in (None, "") else None
            if v is not None and v < 1:
                raise Invalid("The flag interval must be at least 1 day.")
        elif k == "size":
            v = v or ""
            if v and v not in SIZES:
                raise Invalid(f"Size must be one of: {', '.join(SIZES)}.")
        else:
            v = (v or "").strip()
        out[k] = v
    if "title" in out and not out["title"]:
        raise Invalid("A title is required.")
    if "area" in out and not out["area"]:
        raise Invalid("An area is required.")
    return out


def _bottom_rank(conn) -> float:
    row = conn.execute(
        f"SELECT MAX(rank) AS r FROM items WHERE status IN {RANKED}"
    ).fetchone()
    return (row["r"] or 0) + 1


def open_load(conn, area=None) -> int:
    sql = f"SELECT COUNT(*) AS n FROM items WHERE status IN {OPEN}"
    args = ()
    if area:
        sql += " AND area = ?"
        args = (area,)
    return conn.execute(sql, args).fetchone()["n"]


def create(conn: sqlite3.Connection, data: dict) -> dict:
    fields = _clean(data)
    if not fields.get("title") or not fields.get("area"):
        raise Invalid("A title and an area are required.")
    status = data.get("status") or "inbox"
    if status not in ("inbox", "active"):
        raise Invalid("A new item must start in the inbox or as active.")
    ts = db.now()
    came_in = _past_ts(data["came_in"], "came in") if data.get("came_in") else ts
    item = {
        "id": db.new_id(),
        "description": "",
        "pertains_to": "",
        "requester": "",
        "source": "",
        "size": "",
        "due": None,
        "nudge_days": None,
        **fields,
        "status": status,
        "rank": _bottom_rank(conn) if status in RANKED else None,
        # Load is counted before this item joins it (as it was then, for past work).
        "load_at_intake": open_load(conn) if came_in == ts else load_at(conn, came_in),
        "load_at_intake_area": (open_load(conn, fields["area"]) if came_in == ts
                                else load_at(conn, came_in, fields["area"])),
        "origin": db.INSTANCE,
        "created_at": came_in,
        "updated_at": ts,
        "touched_at": came_in,
    }
    cols = ", ".join(item)
    conn.execute(
        f"INSERT INTO items({cols}) VALUES({', '.join('?' * len(item))})", tuple(item.values())
    )
    _event(conn, item["id"], "created", to_status=status, at=came_in,
           meta={"load": item["load_at_intake"], "load_area": item["load_at_intake_area"],
                 **({"backdated": True} if came_in != ts else {})})
    if data.get("note"):
        _event(conn, item["id"], "note", detail=data["note"].strip(), at=came_in)
    for i, text in enumerate(data.get("checklist") or []):
        if text.strip():
            conn.execute(
                "INSERT INTO checklist(item_id, text, position) VALUES(?, ?, ?)",
                (item["id"], text.strip(), i + 1),
            )
    history = data.get("history") or []
    if history:
        try:
            _add_history(conn, item["id"], history)
        except Exception:
            conn.rollback()
            raise
    conn.commit()
    return get(conn, item["id"])


def _row(conn, item_id) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if not row:
        raise KeyError(item_id)
    return row


def _own(conn, item_id) -> sqlite3.Row:
    """The item, if this copy may change it. Items synced from another copy are read-only
    here (only their place in the ranking is local)."""
    row = _row(conn, item_id)
    if row["origin"] != db.INSTANCE:
        raise Invalid(f"This item is synced from the {row['origin']} copy and is read-only here. Edit it in that copy.")
    if row["handover"].endswith(":collected"):
        raise Invalid(f"This item was handed over to the {row['handover'].split(':')[0]} copy and "
                      "is read-only here. Further changes are made there.")
    return row


def get(conn: sqlite3.Connection, item_id: str, full: bool = True) -> dict:
    item = dict(_row(conn, item_id))
    if full:
        item["events"] = [
            {**dict(e), "meta": json.loads(e["meta"])}
            for e in conn.execute(
                "SELECT * FROM events WHERE item_id = ? ORDER BY at DESC, id DESC", (item_id,)
            )
        ]
        item["checklist"] = [
            dict(c)
            for c in conn.execute(
                "SELECT * FROM checklist WHERE item_id = ? ORDER BY position", (item_id,)
            )
        ]
        item["remote_actions"] = [
            {**dict(r), "payload": json.loads(r["payload"])}
            for r in conn.execute("SELECT * FROM remote_actions WHERE item_id = ? ORDER BY id", (item_id,))
        ]
    return item


def update(conn, item_id, data: dict) -> dict:
    old = dict(_own(conn, item_id))
    fields = _clean(data)
    if data.get("came_in"):
        ts = _past_ts(data["came_in"], "came in")
        if db.local_date(ts) != db.local_date(old["created_at"]) or len(data["came_in"]) > 10:
            first = conn.execute(
                "SELECT MIN(at) AS at FROM events WHERE item_id = ? AND type != 'created' "
                "AND type != 'edit'", (item_id,)).fetchone()["at"]
            if first and ts > first:
                raise Invalid("The received date cannot be later than the first milestone "
                              f"({db.local_date(first).isoformat()}).")
            fields["created_at"] = ts
    changed = {k: v for k, v in fields.items() if old.get(k) != v}
    if changed:
        ts = db.now()
        sets = ", ".join(f"{k} = ?" for k in changed)
        conn.execute(
            f"UPDATE items SET {sets}, updated_at = ?, touched_at = ? WHERE id = ?",
            (*changed.values(), ts, ts, item_id),
        )
        _event(conn, item_id, "edit", at=ts,
               meta={k: {"from": old.get(k), "to": v} for k, v in changed.items()})
        if "created_at" in changed:
            conn.execute("UPDATE events SET at = ? WHERE item_id = ? AND type = 'created'",
                         (changed["created_at"], item_id))
            _replay(conn, item_id)
        conn.commit()
    return get(conn, item_id)


def set_status(conn, item_id, data: dict) -> dict:
    old = dict(_own(conn, item_id))
    new = data.get("status")
    if new not in STATUSES:
        raise Invalid(f"Status must be one of: {', '.join(STATUSES)}.")
    reason = (data.get("reason") or "").strip()
    waiting_on = (data.get("waiting_on") or "").strip()
    park_until = _check_date(data.get("park_until"), "park_until")
    frm = old["status"]
    if new == frm and not (new == "waiting" and waiting_on and waiting_on != old["waiting_on"]):
        raise Invalid(f"The item is already {new}.")
    if new == "waiting" and not waiting_on:
        raise Invalid("Specify who the item is waiting on.")
    if new == "parked":
        if not park_until or not reason:
            raise Invalid("Parking requires a reason and a review date.")
        if park_until <= db.today().isoformat():
            raise Invalid("The review date must be in the future.")
    if new == "dropped" and not reason:
        raise Invalid("Dropping requires a reason.")

    ts = db.now()
    upd = {"status": new, "updated_at": ts, "touched_at": ts}
    upd["waiting_on"] = waiting_on if new == "waiting" else ""
    if new == "parked":
        upd["park_until"], upd["park_reason"] = park_until, reason
    elif frm == "parked":
        upd["park_until"], upd["park_reason"] = None, ""
    if new in RANKED and old["rank"] is None:
        upd["rank"] = _bottom_rank(conn)
    elif new not in RANKED:
        upd["rank"] = None
    if new == "delivered":
        upd["delivered_at"] = ts
        upd["first_delivered_at"] = old["first_delivered_at"] or ts
    if new in ("delivered", "dropped"):
        upd["closed_at"] = ts
    elif frm in ("delivered", "dropped"):
        upd["closed_at"] = None

    type_ = "status"
    if frm == "delivered" and new in OPEN:
        type_ = "reopened"
        upd["reopen_count"] = old["reopen_count"] + 1

    sets = ", ".join(f"{k} = ?" for k in upd)
    conn.execute(f"UPDATE items SET {sets} WHERE id = ?", (*upd.values(), item_id))
    meta = {}
    if waiting_on and new == "waiting":
        meta["waiting_on"] = waiting_on
    if park_until and new == "parked":
        meta["park_until"] = park_until
    _event(conn, item_id, type_, from_status=frm, to_status=new, detail=reason, meta=meta, at=ts)
    conn.commit()
    return get(conn, item_id)


# Past milestones ---------------------------------------------------------------------------
# For work that already happened: a milestone is a status change (or a note) with a date in
# the past. It is stored as an ordinary event at that time, then the item's state is replayed
# from its whole history, so stats count it exactly as if it had been logged live.

MILESTONES = ("active", "waiting", "delivered", "parked", "dropped", "note")


def load_at(conn, ts: str, area: str | None = None) -> int:
    """How many items were open (inbox, active, waiting) at a past moment."""
    sql = (f"SELECT COUNT(*) AS n FROM items i WHERE (SELECT to_status FROM events e "
           f"WHERE e.item_id = i.id AND e.to_status IS NOT NULL AND e.at <= ? "
           f"ORDER BY e.at DESC, e.id DESC LIMIT 1) IN {OPEN}")
    args = [ts]
    if area:
        sql += " AND i.area = ?"
        args.append(area)
    return conn.execute(sql, args).fetchone()["n"]


def add_milestone(conn, item_id, data: dict) -> dict:
    _own(conn, item_id)
    try:
        _add_history(conn, item_id, [data])
    except Exception:
        conn.rollback()
        raise
    conn.commit()
    return get(conn, item_id)


def _add_history(conn, item_id, entries: list) -> None:
    created = conn.execute(
        "SELECT at FROM events WHERE item_id = ? AND type = 'created'", (item_id,)).fetchone()["at"]
    if len(entries) > 100:
        raise Invalid("At most 100 milestones can be added at a time.")
    for n, e in enumerate(entries, 1):
        if not isinstance(e, dict):
            raise Invalid("Each milestone needs a date and a type.")
        kind = e.get("status")
        if kind not in MILESTONES:
            raise Invalid(f"Milestone {n}: the type must be one of: {', '.join(MILESTONES)}.")
        at = _past_ts(e.get("at"), f"milestone {n} date")
        if at < created:
            raise Invalid(f"Milestone {n} is dated before the item was received "
                          f"({db.local_date(created).isoformat()}).")
        reason = (e.get("reason") or "").strip()
        meta = {"backdated": True}
        if kind == "note":
            if not reason:
                raise Invalid(f"Milestone {n}: the note is empty.")
            _event(conn, item_id, "note", detail=reason, at=at, meta=meta)
            continue
        if kind == "waiting":
            meta["waiting_on"] = (e.get("waiting_on") or "").strip()
            if not meta["waiting_on"]:
                raise Invalid(f"Milestone {n}: specify who the item was handed off to.")
        if kind == "parked":
            if not reason:
                raise Invalid(f"Milestone {n}: parking requires a reason.")
            if e.get("park_until"):
                meta["park_until"] = _check_date(e["park_until"], "park_until")
        if kind == "dropped" and not reason:
            raise Invalid(f"Milestone {n}: dropping requires a reason.")
        # from_status and reopened/status are filled in by the replay.
        _event(conn, item_id, "status", to_status=kind, detail=reason, meta=meta, at=at)
    _replay(conn, item_id)


def _replay(conn, item_id) -> None:
    """Recompute an item's state from its events in time order (after a past milestone or a
    new came-in date). Raises Invalid if the history doesn't make sense."""
    item = dict(_row(conn, item_id))
    events = conn.execute(
        "SELECT * FROM events WHERE item_id = ? ORDER BY at, id", (item_id,)).fetchall()
    prev, waiting_on, park, reopens = None, "", (None, ""), 0
    first_del = last_del = last_change = None
    for e in events:
        if e["to_status"] is None:
            continue
        to, meta = e["to_status"], json.loads(e["meta"] or "{}")
        day = db.local_date(e["at"]).isoformat()
        if e["type"] != "created":
            if prev is None:
                raise Invalid(f"{day}: this is before the item was received.")
            if to == prev and not (to == "waiting" and meta.get("waiting_on")
                                   and meta["waiting_on"] != waiting_on):
                raise Invalid(f"{day}: the item was already {to} at that point.")
            type_ = "reopened" if prev == "delivered" and to in OPEN else "status"
            reopens += type_ == "reopened"
            if (e["type"], e["from_status"]) != (type_, prev):
                conn.execute("UPDATE events SET type = ?, from_status = ? WHERE id = ?",
                             (type_, prev, e["id"]))
        waiting_on = meta.get("waiting_on", "") if to == "waiting" else ""
        if to == "parked":
            park = (meta.get("park_until"), e["detail"])
        if to == "delivered":
            first_del, last_del = first_del or e["at"], e["at"]
        prev, last_change = to, e["at"]
    if prev == "parked" and not park[0]:
        raise Invalid("The item ends up parked, so a review date is required.")
    upd = {
        "status": prev,
        "waiting_on": waiting_on,
        "park_until": park[0] if prev == "parked" else None,
        "park_reason": park[1] if prev == "parked" else "",
        "first_delivered_at": first_del,
        "delivered_at": last_del,
        "closed_at": last_change if prev in ("delivered", "dropped") else None,
        "reopen_count": reopens,
        "created_at": events[0]["at"] if events and events[0]["type"] == "created" else item["created_at"],
        "touched_at": max([item["touched_at"], *(e["at"] for e in events)]),
        "updated_at": db.now(),
    }
    if prev in RANKED:
        upd["rank"] = item["rank"] if item["rank"] is not None else _bottom_rank(conn)
    else:
        upd["rank"] = None
    conn.execute(f"UPDATE items SET {', '.join(f'{k} = ?' for k in upd)} WHERE id = ?",
                 (*upd.values(), item_id))


NOTEPAD_MAX = 100_000


def set_notepad(conn, item_id, text: str) -> dict:
    """Free-form working notes. Local to this copy (never synced), so allowed on synced items
    too. Saved as the user types: history gets at most one "notepad" entry per item per day."""
    row = _row(conn, item_id)
    text = text if isinstance(text, str) else ""
    if len(text) > NOTEPAD_MAX:
        raise Invalid(f"The notepad is limited to {NOTEPAD_MAX:,} characters.")
    if text == row["notepad"]:
        return {"id": item_id, "notepad": text, "saved_at": row["updated_at"]}
    ts = db.now()
    own = row["origin"] == db.INSTANCE
    conn.execute(f"UPDATE items SET notepad = ?, updated_at = ?{', touched_at = ?' if own else ''} "
                 "WHERE id = ?", (text, ts, *((ts,) if own else ()), item_id))
    last = conn.execute("SELECT at FROM events WHERE item_id = ? AND type = 'notepad' "
                        "ORDER BY id DESC LIMIT 1", (item_id,)).fetchone()
    if not last or db.local_date(last["at"]) != db.today():
        _event(conn, item_id, "notepad", at=ts)
    conn.commit()
    return {"id": item_id, "notepad": text, "saved_at": ts}


def add_note(conn, item_id, text: str) -> dict:
    _own(conn, item_id)
    text = (text or "").strip()
    if not text:
        raise Invalid("The note is empty.")
    ts = db.now()
    _event(conn, item_id, "note", detail=text, at=ts)
    conn.execute("UPDATE items SET touched_at = ?, updated_at = ? WHERE id = ?", (ts, ts, item_id))
    conn.commit()
    return get(conn, item_id)


def ranked(conn, visible: bool = False) -> list[dict]:
    """The ranking. visible=True leaves out hidden synced items (for showing positions)."""
    hide = db.origin_sql(conn) if visible else ""
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM items WHERE status IN {RANKED}{hide} ORDER BY rank, created_at"
    )]


def move(conn, item_id, data: dict) -> dict:
    """Put an item between two neighbours (either may be missing: top or bottom)."""
    item = dict(_row(conn, item_id))
    if item["status"] not in RANKED:
        raise Invalid("Only active or waiting items have a priority.")
    before = data.get("before_id")  # the item that should end up just above this one
    after = data.get("after_id")    # the item that should end up just below
    order = ranked(conn, visible=True)
    ids = [r["id"] for r in order]
    old_pos = ids.index(item_id) + 1
    by_id = {r["id"]: r for r in order}
    lo = by_id[before]["rank"] if before in by_id else None
    hi = by_id[after]["rank"] if after in by_id else None
    if lo is None and hi is None:
        raise Invalid("Provide before_id or after_id.")
    if lo is None:
        new_rank = hi - 1
    elif hi is None:
        new_rank = lo + 1
    else:
        new_rank = (lo + hi) / 2
    ts = db.now()
    conn.execute("UPDATE items SET rank = ?, updated_at = ?, touched_at = ? WHERE id = ?",
                 (new_rank, ts, ts, item_id))
    new_ids = [r["id"] for r in ranked(conn, visible=True)]
    new_pos = new_ids.index(item_id) + 1
    if new_pos != old_pos:
        _event(conn, item_id, "rank", detail=(data.get("reason") or "").strip(), at=ts,
               meta={"from": old_pos, "to": new_pos})
    _renumber_if_tight(conn)
    conn.commit()
    return get(conn, item_id, full=False)


def _renumber_if_tight(conn):
    rows = ranked(conn)
    ranks = [r["rank"] for r in rows]
    if any(b - a < 1e-6 for a, b in zip(ranks, ranks[1:])):
        for i, r in enumerate(rows):
            conn.execute("UPDATE items SET rank = ? WHERE id = ?", (float(i + 1), r["id"]))


def rank_reason(conn, item_id, reason: str) -> None:
    """Attach a reason to the item's latest rank change (asked for after the drop)."""
    row = conn.execute(
        "SELECT id FROM events WHERE item_id = ? AND type = 'rank' ORDER BY id DESC LIMIT 1",
        (item_id,),
    ).fetchone()
    if not row:
        raise Invalid("There is no priority change to annotate.")
    conn.execute("UPDATE events SET detail = ? WHERE id = ?", ((reason or "").strip(), row["id"]))
    conn.commit()


def delete(conn, item_id) -> None:
    _own(conn, item_id)
    conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
    conn.execute("INSERT INTO sync_deleted(item_id, at) VALUES(?, ?)", (item_id, db.now()))
    conn.commit()


# Checklist ---------------------------------------------------------------------------------

def add_check(conn, item_id, text) -> dict:
    _own(conn, item_id)
    text = (text or "").strip()
    if not text:
        raise Invalid("The step is empty.")
    pos = conn.execute(
        "SELECT COALESCE(MAX(position), 0) + 1 AS p FROM checklist WHERE item_id = ?", (item_id,)
    ).fetchone()["p"]
    conn.execute("INSERT INTO checklist(item_id, text, position) VALUES(?, ?, ?)",
                 (item_id, text, pos))
    ts = db.now()
    conn.execute("UPDATE items SET touched_at = ? WHERE id = ?", (ts, item_id))
    conn.commit()
    return get(conn, item_id)


def toggle_check(conn, item_id, check_id, done: bool) -> dict:
    _own(conn, item_id)
    row = conn.execute("SELECT * FROM checklist WHERE id = ? AND item_id = ?",
                       (check_id, item_id)).fetchone()
    if not row:
        raise KeyError(check_id)
    ts = db.now()
    conn.execute("UPDATE checklist SET done = ?, done_at = ? WHERE id = ?",
                 (1 if done else 0, ts if done else None, check_id))
    conn.execute("UPDATE items SET touched_at = ? WHERE id = ?", (ts, item_id))
    if done:
        _event(conn, item_id, "step", detail=row["text"], at=ts)
    conn.commit()
    return get(conn, item_id)


def delete_check(conn, item_id, check_id) -> dict:
    _own(conn, item_id)
    conn.execute("DELETE FROM checklist WHERE id = ? AND item_id = ?", (check_id, item_id))
    conn.commit()
    return get(conn, item_id)


# Lists -------------------------------------------------------------------------------------

def nudge_after(item: dict, position: int | None, nudge: dict) -> int | None:
    if item["nudge_days"]:
        return item["nudge_days"]
    if item["status"] == "inbox":
        return nudge["inbox"]
    if item["status"] == "waiting":
        return nudge["waiting"]
    if item["status"] == "active":
        return nudge["active_top"] if position and position <= 3 else nudge["active"]
    return None


def decorate(conn, rows: list[dict]) -> list[dict]:
    """Add days since last touch, position in the ranking, staleness and latest note."""
    nudge = db.settings(conn)["nudge"]
    positions = {r["id"]: i + 1 for i, r in enumerate(ranked(conn, visible=True))}
    today = db.today()
    out = []
    for r in rows:
        r = dict(r)
        r["position"] = positions.get(r["id"])
        r["idle_days"] = (today - db.local_date(r["touched_at"])).days
        limit = nudge_after(r, r["position"], nudge)
        r["nudge_after"] = limit
        r["stale"] = limit is not None and r["idle_days"] >= limit
        if r["status"] == "waiting":
            ev = conn.execute(
                "SELECT at FROM events WHERE item_id = ? AND to_status = 'waiting' "
                "ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
            r["waiting_days"] = (today - db.local_date(ev["at"])).days if ev else 0
        note = conn.execute(
            "SELECT detail, at FROM events WHERE item_id = ? AND type = 'note' "
            "ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
        r["last_note"] = dict(note) if note else None
        steps = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(done), 0) AS d FROM checklist WHERE item_id = ?",
            (r["id"],)).fetchone()
        r["steps"] = {"total": steps["n"], "done": steps["d"]}
        out.append(r)
    return out


def listing(conn, *, status=None, area=None, q=None, limit=500) -> list[dict]:
    sql, args = "SELECT * FROM items WHERE 1=1" + db.origin_sql(conn), []
    if status:
        statuses = status.split(",")
        sql += f" AND status IN ({','.join('?' * len(statuses))})"
        args += statuses
    if area:
        sql += " AND area = ?"
        args.append(area)
    if q:
        sql += (" AND (title LIKE ? OR description LIKE ? OR requester LIKE ? OR waiting_on LIKE ?"
                " OR notepad LIKE ? OR pertains_to LIKE ?)")
        args += [f"%{q}%"] * 6
    sql += " ORDER BY CASE WHEN rank IS NULL THEN 1 ELSE 0 END, rank, updated_at DESC LIMIT ?"
    args.append(limit)
    return decorate(conn, [dict(r) for r in conn.execute(sql, args)])


def board(conn, area=None) -> dict:
    def pick(status):
        return [r for r in listing(conn, status=status, area=area)]
    today = db.today()
    soon = (today + timedelta(days=7)).isoformat()
    parked_back = [r for r in pick("parked") if r["park_until"] and r["park_until"] <= today.isoformat()]
    return {
        "active": pick("active"),
        "waiting": pick("waiting"),
        "inbox": sorted(pick("inbox"), key=lambda r: r["created_at"]),
        "parked_back": parked_back,
        "due_soon": [r for r in listing(conn, status=",".join(OPEN), area=area)
                     if r["due"] and r["due"] <= soon],
        "today": today.isoformat(),
    }
