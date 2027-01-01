"""Hand-overs: items and milestones entered on the receiving copy for a sending copy.

The receiving copy (e.g. the one on a phone-reachable server) can't reach the sending copy, so
the sending copy collects them on each sync cycle:

    GET  /api/sync/handover?origin=<sender>   -> {"instance", "items": [...], "actions": [...]}
    POST /api/sync/handover/ack               <- {"origin", "items": [{id, ok, error}], "actions": [...]}

- A new item is created here as this copy's own (editable) with `handover = <sender>`. Once
  collected it is read-only (`<sender>:collected`). When the sender's next push includes it, it
  is adopted: it becomes the sender's synced item, and the fields that are never synced
  (pertains to, description, requester, hand-off names, steps, notepad) are erased here.
- A milestone or journal entry for an item synced from the sender is queued in
  `remote_actions` and applied there as a dated milestone (its date is when it was entered).
- Collecting is idempotent: the sender keeps the keys of what it applied (meta
  `handover_done:<receiver>`), so a lost acknowledgement never applies anything twice.
"""

import json

from . import db, items

ITEM_FIELDS = ("id", "title", "project", "pertains_to", "description", "area", "requester", "source", "size",
               "due", "nudge_days", "notepad", "created_at")
# Event types copied with a handed-over item (rank events refer to this copy's ranking).
EVENT_TYPES = ("created", "status", "reopened", "note", "step", "edit")
ACTION_KINDS = tuple(items.MILESTONES)  # active, waiting, delivered, parked, dropped, note
PROTOCOL_NEEDED = 2


# Receiving copy ----------------------------------------------------------------------------

def targets(conn) -> list[dict]:
    """Copies that sync to this one: the only places a hand-over can go."""
    out = []
    for r in conn.execute("SELECT key FROM meta WHERE key LIKE 'sync_in:%' ORDER BY key"):
        st = db.get_meta(conn, r["key"], {})
        origin = r["key"].split(":", 1)[1]
        out.append({"origin": origin, "version": st.get("version"),
                    "can_collect": (st.get("protocol") or 1) >= PROTOCOL_NEEDED,
                    "last_push_at": st.get("last_push_at"),
                    "last_contact_at": st.get("last_contact_at") or st.get("last_push_at"),
                    # Areas that copy's items use, with counts (to suggest area owners).
                    "areas": {a["area"]: a["n"] for a in conn.execute(
                        "SELECT area, COUNT(*) AS n FROM items WHERE origin = ? GROUP BY area ORDER BY n DESC",
                        (origin,))}})
    return out


def area_owners(conn) -> dict:
    """Area -> the copy that owns it. New items in that area go to that copy by default."""
    return db.get_meta(conn, "area_owner", {})


def set_area_owners(conn, owners: dict) -> dict:
    known = {t["origin"] for t in targets(conn)}
    clean = {}
    for area, origin in owners.items():
        if not isinstance(area, str) or not area.strip() or not origin:
            continue
        if origin not in known:
            raise items.Invalid(f"No copy named {origin!r} syncs to this one.")
        clean[area.strip()] = origin
    db.set_meta(conn, "area_owner", clean)
    return clean


def owner_for(conn, area) -> str:
    """The copy a new item in `area` goes to ('' = this copy)."""
    origin = area_owners(conn).get((area or "").strip(), "")
    return origin if origin in {t["origin"] for t in targets(conn)} else ""


def _target(conn, origin) -> dict:
    for t in targets(conn):
        if t["origin"] == origin:
            return t
    raise items.Invalid(f"No copy named {origin!r} syncs to this one.")


def create_for(conn, origin: str, data: dict) -> dict:
    _target(conn, origin)
    item = items.create(conn, {k: v for k, v in data.items() if k != "handover_to"})
    conn.execute("UPDATE items SET handover = ? WHERE id = ?", (origin, item["id"]))
    conn.commit()
    return items.get(conn, item["id"])


def _check_action(data: dict) -> dict:
    kind = data.get("status")
    if kind not in ACTION_KINDS:
        raise items.Invalid(f"The type must be one of: {', '.join(ACTION_KINDS)}.")
    at, timed = items._past_when(data.get("at") or db.now(), "date")
    out = {"status": kind, "at": at, "reason": (data.get("reason") or "").strip()}
    if not timed:
        out["time"] = False  # a date without a time: placed on that day by the other copy
    if kind == "note" and not out["reason"]:
        raise items.Invalid("The journal entry is empty.")
    if kind == "waiting":
        out["waiting_on"] = (data.get("waiting_on") or "").strip()
        if not out["waiting_on"]:
            raise items.Invalid("Specify who the item is waiting on.")
    if kind == "parked":
        if not out["reason"] or not data.get("park_until"):
            raise items.Invalid("Parking requires a reason and a review date.")
        out["park_until"] = items._check_date(data["park_until"], "review date")
    if kind == "dropped" and not out["reason"]:
        raise items.Invalid("Dropping requires a reason.")
    return out


def queue_action(conn, item_id: str, data: dict) -> dict:
    row = items._row(conn, item_id)
    if row["origin"] == db.INSTANCE:
        raise items.Invalid("This item belongs to this copy; change it directly.")
    _target(conn, row["origin"])
    payload = _check_action(data)
    conn.execute("INSERT INTO remote_actions(item_id, origin, kind, payload, created_at) "
                 "VALUES(?, ?, ?, ?, ?)",
                 (item_id, row["origin"], payload["status"], json.dumps(payload), db.now()))
    conn.commit()
    return items.get(conn, item_id)


def cancel_action(conn, action_id: int) -> None:
    """Withdraw a pending action, or dismiss one that failed."""
    row = conn.execute("SELECT state FROM remote_actions WHERE id = ?", (action_id,)).fetchone()
    if not row:
        raise KeyError(action_id)
    if row["state"] == "applied":
        raise items.Invalid("This change was already applied in the other copy.")
    conn.execute("DELETE FROM remote_actions WHERE id = ?", (action_id,))
    conn.commit()


def actions_for(conn, item_id: str) -> list[dict]:
    return [{**dict(r), "payload": json.loads(r["payload"])} for r in conn.execute(
        "SELECT * FROM remote_actions WHERE item_id = ? ORDER BY id", (item_id,))]


def pending(conn, origin: str) -> dict:
    """What the sending copy `origin` should collect."""
    out_items = []
    for r in conn.execute("SELECT * FROM items WHERE handover = ? ORDER BY created_at", (origin,)):
        it = {k: r[k] for k in ITEM_FIELDS}
        it["events"] = [
            {k: e[k] for k in ("id", "at", "type", "from_status", "to_status", "detail")}
            | {"meta": json.loads(e["meta"] or "{}")}
            for e in conn.execute(
                f"SELECT * FROM events WHERE item_id = ? AND type IN {EVENT_TYPES} ORDER BY at, id",
                (r["id"],))]
        it["checklist"] = [dict(c) for c in conn.execute(
            "SELECT text, done, position, done_at FROM checklist WHERE item_id = ? ORDER BY position",
            (r["id"],))]
        out_items.append(it)
    out_actions = [{"id": r["id"], "item_id": r["item_id"], "created_at": r["created_at"],
                    **json.loads(r["payload"])}
                   for r in conn.execute("SELECT * FROM remote_actions WHERE origin = ? AND state = 'pending' "
                                         "ORDER BY id", (origin,))]
    return {"instance": db.INSTANCE, "items": out_items, "actions": out_actions}


def acknowledge(conn, origin: str, data: dict) -> dict:
    done = {"items": 0, "actions": 0}
    for r in data.get("items") or []:
        if not isinstance(r, dict) or not isinstance(r.get("id"), str):
            continue
        if r.get("ok"):
            cur = conn.execute("UPDATE items SET handover = ?, handover_error = '' "
                               "WHERE id = ? AND handover = ?", (f"{origin}:collected", r["id"], origin))
        else:
            cur = conn.execute("UPDATE items SET handover_error = ? WHERE id = ? AND handover = ?",
                               (str(r.get("error") or "Not accepted.")[:500], r["id"], origin))
        done["items"] += cur.rowcount
    for r in data.get("actions") or []:
        if not isinstance(r, dict) or not isinstance(r.get("id"), int):
            continue
        cur = conn.execute(
            "UPDATE remote_actions SET state = ?, result = ?, done_at = ? "
            "WHERE id = ? AND origin = ? AND state = 'pending'",
            ("applied" if r.get("ok") else "failed",
             "" if r.get("ok") else str(r.get("error") or "Not accepted.")[:500], db.now(),
             r["id"], origin))
        done["actions"] += cur.rowcount
    conn.commit()
    return done


def adopt(conn, item_id: str, origin: str) -> bool:
    """Called by sync.receive when `origin` pushes an item handed over to it. Returns False if
    the item isn't one of ours waiting for that copy."""
    row = conn.execute("SELECT handover FROM items WHERE id = ?", (item_id,)).fetchone()
    if not row or row["handover"] not in (origin, f"{origin}:collected"):
        return False
    # The sender's events replace ours; the never-synced fields now live only in that copy.
    conn.execute("DELETE FROM events WHERE item_id = ? AND remote_id IS NULL", (item_id,))
    conn.execute("DELETE FROM checklist WHERE item_id = ?", (item_id,))
    # Its key becomes the other copy's (sent with this push); its number here is retired.
    conn.execute("UPDATE items SET origin = ?, handover = '', handover_error = '', pertains_to = '', seq = NULL, ref = '', "
                 "description = '', requester = '', waiting_on = '', park_reason = '', notepad = '' "
                 "WHERE id = ?", (origin, item_id))
    return True


# Sending copy ------------------------------------------------------------------------------

def _done_key(receiver: str) -> str:
    return f"handover_done:{receiver}"


def apply_item(conn, it: dict) -> None:
    """Create a handed-over item here with its full history (raises Invalid)."""
    if conn.execute("SELECT 1 FROM items WHERE id = ?", (it.get("id"),)).fetchone():
        return  # already collected (the acknowledgement was lost)
    fields = items._clean({k: it.get(k) for k in items.EDITABLE if k in it})
    if not fields.get("title") or not fields.get("area"):
        raise items.Invalid("A title and an area are required.")
    if not isinstance(it.get("id"), str) or len(it["id"]) != 32:
        raise items.Invalid("Invalid item id.")
    events = [e for e in it.get("events") or [] if isinstance(e, dict) and e.get("type") in EVENT_TYPES]
    created = next((e for e in events if e["type"] == "created"), None)
    if not created or created.get("to_status") not in ("inbox", "active"):
        raise items.Invalid("The item has no valid creation record.")
    created_at = created["at"]
    db.parse_ts(created_at)
    ts = db.now()
    seq, ref = db.next_ref(conn)
    row = {"id": it["id"], "seq": seq, "ref": ref, "description": "", "pertains_to": "", "requester": "", "source": "",
           "size": "", "due": None, "nudge_days": None, **fields,
           "notepad": str(it.get("notepad") or "")[:items.NOTEPAD_MAX],
           "status": created["to_status"], "rank": None,
           "load_at_intake": items.load_at(conn, created_at),
           "load_at_intake_area": items.load_at(conn, created_at, fields["area"]),
           "origin": db.INSTANCE, "created_at": created_at, "updated_at": ts, "touched_at": created_at}
    conn.execute(f"INSERT INTO items({', '.join(row)}) VALUES({', '.join('?' * len(row))})",
                 tuple(row.values()))
    for e in events:
        db.parse_ts(e["at"])
        for k in ("from_status", "to_status"):
            if e.get(k) is not None and e[k] not in items.STATUSES:
                raise items.Invalid("Unknown status in the item's history.")
        meta = e.get("meta") if isinstance(e.get("meta"), dict) else {}
        if e["type"] == "created":
            meta = {**meta, "load": row["load_at_intake"], "load_area": row["load_at_intake_area"],
                    "handed_over": True}
        items._event(conn, it["id"], e["type"], from_status=e.get("from_status"),
                     to_status=e.get("to_status"), detail=str(e.get("detail") or "")[:4000],
                     meta=meta, at=e["at"])
    for i, c in enumerate(it.get("checklist") or []):
        if isinstance(c, dict) and str(c.get("text") or "").strip():
            conn.execute("INSERT INTO checklist(item_id, text, done, position, done_at) VALUES(?, ?, ?, ?, ?)",
                         (it["id"], str(c["text"]).strip()[:1000], 1 if c.get("done") else 0,
                          float(c.get("position") or i + 1), c.get("done_at")))
    items._replay(conn, it["id"])


def apply_action(conn, a: dict) -> None:
    try:
        items._own(conn, a.get("item_id"))
    except KeyError:
        raise items.Invalid("The item no longer exists in this copy.")
    entry = {k: a.get(k) for k in ("status", "reason", "waiting_on", "park_until")}
    # Dated when it was entered on the other copy (a UTC timestamp; clocks may differ a little).
    at = a.get("at")
    if not isinstance(at, str):
        raise items.Invalid("The change has no date.")
    db.parse_ts(at)
    entry["at"] = min(at, db.now())
    if a.get("time") is False:
        entry["time"] = False
    items._add_history(conn, a["item_id"], [entry])
    items._replay(conn, a["item_id"])
    conn.execute("UPDATE items SET touched_at = MAX(touched_at, ?) WHERE id = ?", (entry["at"], a["item_id"]))


def collect(conn, fetch, send_ack) -> dict:
    """Collect and apply hand-overs. `fetch()` returns the receiver's pending list; `send_ack(body)`
    acknowledges. Each item or action is applied in its own transaction."""
    data = fetch()
    receiver = str(data.get("instance") or "receiver")
    done_list = db.get_meta(conn, _done_key(receiver), [])
    done = set(done_list)
    ack = {"origin": db.INSTANCE, "items": [], "actions": []}
    counts = {"items": 0, "actions": 0, "failed": 0}
    for it in data.get("items") or []:
        try:
            apply_item(conn, it)
            conn.commit()
            ack["items"].append({"id": it.get("id"), "ok": True})
            counts["items"] += 1
        except (items.Invalid, ValueError, TypeError, KeyError) as e:
            conn.rollback()
            ack["items"].append({"id": it.get("id"), "ok": False, "error": str(e) or type(e).__name__})
            counts["failed"] += 1
    for a in data.get("actions") or []:
        key = f"{receiver}:{a.get('id')}"
        if key in done:
            ack["actions"].append({"id": a.get("id"), "ok": True})
            continue
        try:
            apply_action(conn, a)
            done_list = [*done_list, key][-2000:]
            db.set_meta(conn, _done_key(receiver), done_list)
            conn.commit()
            done.add(key)
            ack["actions"].append({"id": a.get("id"), "ok": True})
            counts["actions"] += 1
        except (items.Invalid, ValueError, TypeError) as e:
            conn.rollback()
            ack["actions"].append({"id": a.get("id"), "ok": False, "error": str(e) or type(e).__name__})
            counts["failed"] += 1
    if ack["items"] or ack["actions"]:
        send_ack(ack)
    return counts
