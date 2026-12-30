"""One-way sync between copies: a sending copy (say, on a work laptop) pushes *bare* items
to a receiving copy (say, at home).

Bare = no titles, descriptions, notes, names or steps: only area, status, size and dates,
plus the status events the stats are computed from. The receiving copy stores what it
gets as read-only items (origin = the sender's instance name).

Receiving side: POST /api/sync/push and GET /api/sync/status, both with
`Authorization: Bearer <TASKMASTER_SYNC_TOKEN>`. Pushes are idempotent: events carry the
sender's event id, stored as "<origin>:<id>", and a repeat is ignored.

Sending side: set TASKMASTER_SYNC_URL (the receiver's /api/sync, directly or through a proxy)
and the same token. Every TASKMASTER_SYNC_EVERY seconds it asks the receiver where it got to
and sends the rest. When the receiver can't be reached it simply tries again later.
"""

import hmac
import json
import logging
import os
import re
import urllib.error
import urllib.request

from . import db, items

log = logging.getLogger("taskmaster.sync")

TOKEN = os.environ.get("TASKMASTER_SYNC_TOKEN", "")
SYNC_URL = os.environ.get("TASKMASTER_SYNC_URL", "").rstrip("/")
SYNC_HOST = os.environ.get("TASKMASTER_SYNC_HOST", "")  # Host header, when calling by IP
SYNC_EVERY = int(os.environ.get("TASKMASTER_SYNC_EVERY", "300"))
BATCH = 500

# The only item fields that ever leave the work copy.
BARE_ITEM = ("id", "area", "status", "size", "due", "park_until", "reopen_count",
             "load_at_intake", "load_at_intake_area", "created_at", "updated_at",
             "first_delivered_at", "delivered_at", "closed_at")
BARE_EVENT = ("id", "item_id", "at", "type", "from_status", "to_status")
# Event types that are synced. Local-only ones (e.g. "notepad") are never sent.
EVENT_TYPES = {"created", "status", "reopened", "note", "edit", "rank", "step"}

TS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
DAY = re.compile(r"\d{4}-\d\d-\d\d")
HEX = re.compile(r"[0-9a-f]{32}")


class Unauthorized(Exception):
    pass


class NotConfigured(Exception):
    pass


def receives() -> bool:
    """A copy either sends (TASKMASTER_SYNC_URL set) or receives, never both: one-way only."""
    return bool(TOKEN) and not SYNC_URL


def check_token(header: str | None) -> None:
    if not receives():
        raise NotConfigured("This copy is not configured to receive syncs.")
    given = (header or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(given.encode(), TOKEN.encode()):
        raise Unauthorized("Invalid or missing token.")


# Receiving ---------------------------------------------------------------------------------

def _state_key(origin):
    return f"sync_in:{origin}"


def status(conn, origin: str) -> dict:
    st = db.get_meta(conn, _state_key(origin), {})
    return {
        "instance": db.INSTANCE,
        "origin": origin,
        "last_event_id": st.get("last_event_id", 0),
        "last_deleted_id": st.get("last_deleted_id", 0),
        "last_push_at": st.get("last_push_at"),
    }


def _bad(msg):
    raise items.Invalid(msg)


def _check_item(it: dict) -> dict:
    out = {k: it.get(k) for k in BARE_ITEM}  # anything else in the payload is ignored
    if not isinstance(out["id"], str) or not HEX.fullmatch(out["id"]):
        _bad("item id must be 32 hex characters")
    if out["status"] not in items.STATUSES:
        _bad(f"invalid status {out['status']!r}")
    if not isinstance(out["area"], str) or not out["area"].strip() or len(out["area"]) > 60:
        _bad("invalid area")
    if out["size"] not in ("", None, *items.SIZES):
        _bad("invalid size")
    out["size"] = out["size"] or ""
    for k in ("created_at", "updated_at"):
        if not isinstance(out[k], str) or not TS.fullmatch(out[k]):
            _bad(f"invalid {k}")
    for k in ("first_delivered_at", "delivered_at", "closed_at"):
        if out[k] is not None and (not isinstance(out[k], str) or not TS.fullmatch(out[k])):
            _bad(f"invalid {k}")
    for k in ("due", "park_until"):
        if out[k] is not None and (not isinstance(out[k], str) or not DAY.fullmatch(out[k])):
            _bad(f"invalid {k}")
    for k in ("reopen_count", "load_at_intake", "load_at_intake_area"):
        if not isinstance(out[k], int) or out[k] < 0:
            _bad(f"invalid {k}")
    return out


def _check_event(e: dict) -> dict:
    out = {k: e.get(k) for k in BARE_EVENT}
    if not isinstance(out["id"], int) or out["id"] < 1:
        _bad("event id must be a positive integer")
    if not isinstance(out["item_id"], str) or not HEX.fullmatch(out["item_id"]):
        _bad("invalid event item_id")
    if not isinstance(out["at"], str) or not TS.fullmatch(out["at"]):
        _bad("invalid event time")
    if out["type"] not in EVENT_TYPES:
        _bad(f"invalid event type {out['type']!r}")
    for k in ("from_status", "to_status"):
        if out[k] is not None and out[k] not in items.STATUSES:
            _bad(f"invalid {k}")
    return out


def receive(conn, payload: dict, sender_ip: str = "") -> dict:
    origin = payload.get("origin")
    if not isinstance(origin, str) or not re.fullmatch(r"[a-z0-9_-]{1,32}", origin):
        _bad("origin must be the sender's instance name")
    if origin == db.INSTANCE:
        _bad("A copy cannot sync to itself.")
    raw_items = payload.get("items") or []
    raw_events = payload.get("events") or []
    raw_deleted = payload.get("deleted") or []
    if len(raw_items) > 2 * BATCH or len(raw_events) > 2 * BATCH or len(raw_deleted) > 2 * BATCH:
        _bad("Too many records in one push; send them in batches.")
    new_items = [_check_item(i) for i in raw_items]
    new_events = [_check_event(e) for e in raw_events]
    deleted = []
    for d in raw_deleted:
        if not isinstance(d.get("id"), int) or not HEX.fullmatch(str(d.get("item_id", ""))):
            _bad("invalid deleted entry")
        deleted.append(d)

    st = status(conn, origin)
    counts = {"items": 0, "events": 0, "duplicate_events": 0, "skipped_events": 0, "deleted": 0}
    for it in new_items:
        row = conn.execute("SELECT origin, rank, status FROM items WHERE id = ?", (it["id"],)).fetchone()
        if row and row["origin"] != origin:
            _bad(f"item {it['id']} belongs to {row['origin']}, not {origin}")
        ranked = it["status"] in items.RANKED
        if row:
            rank = row["rank"] if ranked and row["rank"] is not None else (items._bottom_rank(conn) if ranked else None)
            sets = {k: v for k, v in it.items() if k != "id"}
            sets.update(rank=rank, touched_at=it["updated_at"],
                        title=f"{it['area']} item #{it['id'][:4]}")
            conn.execute(f"UPDATE items SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                         (*sets.values(), it["id"]))
            # The came-in date can be moved on the sender; keep the created event with it.
            conn.execute("UPDATE events SET at = ? WHERE item_id = ? AND type = 'created'",
                         (it["created_at"], it["id"]))
        else:
            row = {**it, "title": f"{it['area']} item #{it['id'][:4]}", "origin": origin,
                   "touched_at": it["updated_at"],
                   "rank": items._bottom_rank(conn) if ranked else None}
            conn.execute(f"INSERT INTO items({', '.join(row)}) VALUES({', '.join('?' * len(row))})",
                         tuple(row.values()))
        counts["items"] += 1

    last_ev = st["last_event_id"]
    for e in sorted(new_events, key=lambda e: e["id"]):
        known = conn.execute("SELECT origin FROM items WHERE id = ?", (e["item_id"],)).fetchone()
        if not known or known["origin"] != origin:
            counts["skipped_events"] += 1  # item deleted on the sender since; its tombstone follows
        else:
            cur = conn.execute(
                "INSERT OR IGNORE INTO events(item_id, at, type, from_status, to_status, remote_id) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                (e["item_id"], e["at"], e["type"], e["from_status"], e["to_status"], f"{origin}:{e['id']}"),
            )
            counts["events" if cur.rowcount else "duplicate_events"] += 1
        last_ev = max(last_ev, e["id"])

    last_del = st["last_deleted_id"]
    for d in deleted:
        cur = conn.execute("DELETE FROM items WHERE id = ? AND origin = ?", (d["item_id"], origin))
        counts["deleted"] += cur.rowcount
        last_del = max(last_del, d["id"])

    db.set_meta(conn, _state_key(origin), {
        "last_event_id": last_ev, "last_deleted_id": last_del,
        "last_push_at": db.now(), "from": sender_ip,
    })
    conn.commit()
    return {**counts, "last_event_id": last_ev, "last_deleted_id": last_del}


# Sending -----------------------------------------------------------------------------------

def _call(method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        SYNC_URL + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json",
                 "Accept": "application/json"},
    )
    if SYNC_HOST:
        req.add_header("Host", SYNC_HOST)
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            return json.loads(res.read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        raise RuntimeError(f"{e.code} from {SYNC_URL}{path}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"Cannot reach {SYNC_URL}: {getattr(e, 'reason', e)}") from None


def outgoing(conn, after_event: int, after_deleted: int) -> dict:
    """The next batch to send: bare events after the cursor, the items they touch, tombstones.

    Events of items deleted since are still sent: the receiver skips them and moves on."""
    events = [dict(r) for r in conn.execute(
        f"SELECT {', '.join(BARE_EVENT)} FROM events WHERE id > ? AND remote_id IS NULL "
        f"AND type IN ({', '.join(repr(t) for t in sorted(EVENT_TYPES))}) "
        "ORDER BY id LIMIT ?", (after_event, BATCH))]
    ids = sorted({e["item_id"] for e in events})
    found = [dict(r) for r in conn.execute(
        f"SELECT {', '.join(BARE_ITEM)} FROM items WHERE origin = ? AND id IN ({','.join('?' * len(ids))})",
        (db.INSTANCE, *ids))] if ids else []
    deleted = [dict(r) for r in conn.execute(
        "SELECT id, item_id FROM sync_deleted WHERE id > ? ORDER BY id LIMIT ?", (after_deleted, BATCH))]
    return {"origin": db.INSTANCE, "items": found, "events": events, "deleted": deleted}


def push_once(conn) -> dict:
    if not SYNC_URL or not TOKEN:
        raise NotConfigured("set TASKMASTER_SYNC_URL and TASKMASTER_SYNC_TOKEN to sync")
    sent = {"events": 0, "items": 0, "deleted": 0}
    st = _call("GET", f"/status?origin={db.INSTANCE}")
    cur_ev, cur_del = st["last_event_id"], st["last_deleted_id"]
    while True:
        batch = outgoing(conn, cur_ev, cur_del)
        if not batch["events"] and not batch["deleted"]:
            break
        res = _call("POST", "/push", batch)
        for k in sent:
            sent[k] += len(batch[k])
        if (res["last_event_id"], res["last_deleted_id"]) == (cur_ev, cur_del):
            raise RuntimeError("the receiver accepted the push but its cursor did not move")
        cur_ev, cur_del = res["last_event_id"], res["last_deleted_id"]
    db.set_meta(conn, "sync_out", {
        **db.get_meta(conn, "sync_out", {}),
        "last_ok_at": db.now(), "last_error": None, "cursor": cur_ev, "last_sent": sent,
    })
    conn.commit()
    return sent


def record_error(conn, message: str) -> None:
    db.set_meta(conn, "sync_out", {
        **db.get_meta(conn, "sync_out", {}), "last_error": message, "last_error_at": db.now(),
    })
    conn.commit()


def outbox(conn) -> dict:
    st = db.get_meta(conn, "sync_out", {})
    cursor = st.get("cursor", 0)
    pending = conn.execute(
        "SELECT COUNT(*) AS n FROM events WHERE id > ? AND remote_id IS NULL "
        f"AND type IN ({', '.join(repr(t) for t in sorted(EVENT_TYPES))})", (cursor,)
    ).fetchone()["n"]
    return {
        "configured": bool(SYNC_URL and TOKEN),
        "url": SYNC_URL,
        "every_seconds": SYNC_EVERY,
        "receives": receives(),
        "pending_changes": pending if SYNC_URL else None,
        **{k: st.get(k) for k in ("last_ok_at", "last_error", "last_error_at", "last_sent")},
        "received": [
            {**db.get_meta(conn, r["key"]), "origin": r["key"].split(":", 1)[1]}
            for r in conn.execute("SELECT key FROM meta WHERE key LIKE 'sync_in:%'")
        ],
    }
