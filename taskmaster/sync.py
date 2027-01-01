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

from . import __version__, db, handover, items

log = logging.getLogger("taskmaster.sync")

TOKEN = os.environ.get("TASKMASTER_SYNC_TOKEN", "")
SYNC_URL = os.environ.get("TASKMASTER_SYNC_URL", "").rstrip("/")
SYNC_HOST = os.environ.get("TASKMASTER_SYNC_HOST", "")  # Host header, when calling by IP
SYNC_EVERY = int(os.environ.get("TASKMASTER_SYNC_EVERY", "300"))
BATCH = 500

# Compatibility between copies running different versions (e.g. a work laptop that is
# updated rarely). Rules, so either side can lag behind:
# - The receiver accepts any payload from a sender with protocol >= MIN_SENDER_PROTOCOL.
#   It ignores fields and event types it doesn't know, and fills in missing optional fields.
# - The sender refuses to push to a receiver with protocol < MIN_RECEIVER_PROTOCOL.
# - Bump PROTOCOL only for a change the other side must understand; raise a MIN_ only when
#   an old peer would otherwise store wrong data. Both appear in Settings as "update needed".
PROTOCOL = 3  # 2 (0.3.0): optional titles/details ("share"), hand-over of items and actions
#               3 (0.4.0): "deleted_events" (edited or removed milestones), optional "project"
# A 0.4.0+ sender with edited milestones waits for the receiver to reach protocol 3 (shown as
# "Update needed"): an older receiver would keep the old event next to its replacement.
EVENTS_EDIT_PROTOCOL = 3
MIN_SENDER_PROTOCOL = 1
MIN_RECEIVER_PROTOCOL = 1

# What the sending copy shares on top of the bare outline (its Settings, meta "sync_share").
# Never shared, whatever this says: pertains_to, description, requester, waiting_on, notes'
# names, steps and the notepad.
SHARE_DEFAULT = {"titles": False, "details": False}


def share(conn) -> dict:
    return {**SHARE_DEFAULT, **{k: bool(v) for k, v in db.get_meta(conn, "sync_share", {}).items()
                                if k in SHARE_DEFAULT}}


def set_share(conn, new: dict) -> dict:
    old = share(conn)
    cur = {**old, **{k: bool(v) for k, v in new.items() if k in SHARE_DEFAULT}}
    if cur != old:
        db.set_meta(conn, "sync_share", cur)
        db.set_meta(conn, "sync_resend", True)  # next push re-sends everything under the new rules
        conn.commit()
    return cur


def placeholder(area: str, item_id: str) -> str:
    return f"{area} item #{item_id[:4]}"


# The only item fields that ever leave the work copy (plus "title" and event "detail" when shared).
BARE_ITEM = ("id", "area", "status", "size", "due", "park_until", "reopen_count",
             "load_at_intake", "load_at_intake_area", "created_at", "updated_at",
             "first_delivered_at", "delivered_at", "closed_at", "ref")
BARE_EVENT = ("id", "item_id", "at", "type", "from_status", "to_status")
# Event types that are synced. Local-only ones (e.g. "notepad") are never sent.
EVENT_TYPES = {"created", "status", "reopened", "note", "edit", "rank", "step"}
# Event text sent when details are shared: journal entries and the reasons given for status and
# priority changes. Never step texts (they may hold specifics) or edit records.
DETAIL_TYPES = {"note", "status", "reopened", "rank"}

TS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
DAY = re.compile(r"\d{4}-\d\d-\d\d")
HEX = re.compile(r"[0-9a-f]{32}")


class Unauthorized(Exception):
    pass


class NotConfigured(Exception):
    pass


class UpgradeRequired(Exception):
    pass


def version_tuple(v) -> tuple:
    try:
        return tuple(int(x) for x in str(v).split(".")[:3])
    except ValueError:
        return (0,)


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
        "last_deleted_event_id": st.get("last_deleted_event_id", 0),
        "last_push_at": st.get("last_push_at"),
        "version": __version__,
        "protocol": PROTOCOL,
        "min_protocol": MIN_SENDER_PROTOCOL,
    }


def contact(conn, origin: str, protocol: int | None = None) -> None:
    """Note that a sending copy got in touch (every sync cycle starts with GET /status, and
    0.3.0+ senders then ask for hand-overs). A copy with no items yet still pushes nothing,
    so this is what makes it known here: listed in Settings, and a target for new items."""
    if origin == db.INSTANCE:
        return
    st = db.get_meta(conn, _state_key(origin), {})
    st["last_contact_at"] = db.now()
    if protocol and protocol > (st.get("protocol") or 1):
        st["protocol"] = protocol
    db.set_meta(conn, _state_key(origin), st)
    conn.commit()


def _bad(msg):
    raise items.Invalid(msg)


# Fields an older or newer sender may leave out, and what they mean when missing.
ITEM_DEFAULTS = {"size": "", "due": None, "park_until": None, "reopen_count": 0,
                 "load_at_intake": 0, "load_at_intake_area": 0, "first_delivered_at": None,
                 "delivered_at": None, "closed_at": None, "ref": ""}
REF = re.compile(r"[A-Z][A-Z0-9]{0,5}-\d{1,9}")


def _check_item(it: dict) -> dict:
    if not isinstance(it, dict):
        _bad("each item must be an object")
    # Anything else in the payload is ignored; missing optional fields get their defaults.
    out = {k: it.get(k, ITEM_DEFAULTS.get(k)) for k in BARE_ITEM}
    title = it.get("title")
    out["title"] = title.strip()[:300] if isinstance(title, str) and title.strip() else None
    project = it.get("project")
    out["project"] = " ".join(project.split())[:60] if isinstance(project, str) else ""
    if not isinstance(out["id"], str) or not HEX.fullmatch(out["id"]):
        _bad("item id must be 32 hex characters")
    if out["status"] not in items.STATUSES:
        _bad(f"invalid status {out['status']!r}")
    if not isinstance(out["area"], str) or not out["area"].strip() or len(out["area"]) > 60:
        _bad("invalid area")
    if out["size"] not in ("", None, *items.SIZES):
        _bad("invalid size")
    out["size"] = out["size"] or ""
    # The sender's item key (0.5.0); anything else is dropped rather than refused.
    out["ref"] = out["ref"] if isinstance(out["ref"], str) and REF.fullmatch(out["ref"]) else ""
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


def _check_event(e: dict) -> dict | None:
    """The event, validated; None for an event this version doesn't know (skipped)."""
    if not isinstance(e, dict):
        _bad("each event must be an object")
    out = {k: e.get(k) for k in BARE_EVENT}
    if not isinstance(out["id"], int) or out["id"] < 1:
        _bad("event id must be a positive integer")
    if not isinstance(out["item_id"], str) or not HEX.fullmatch(out["item_id"]):
        _bad("invalid event item_id")
    if not isinstance(out["at"], str) or not TS.fullmatch(out["at"]):
        _bad("invalid event time")
    if not isinstance(out["type"], str) or not re.fullmatch(r"[a-z_]{1,32}", out["type"]):
        _bad("invalid event type")
    if out["type"] not in EVENT_TYPES:
        return None  # from a newer sender: not used by this version's stats
    for k in ("from_status", "to_status"):
        if out[k] is not None and out[k] not in items.STATUSES:
            return None
    detail = e.get("detail")
    out["detail"] = detail[:4000] if isinstance(detail, str) else ""
    return out


def receive(conn, payload: dict, sender_ip: str = "") -> dict:
    origin = payload.get("origin")
    if not isinstance(origin, str) or not re.fullmatch(r"[a-z0-9_-]{1,32}", origin):
        _bad("origin must be the sender's instance name")
    if origin == db.INSTANCE:
        _bad("A copy cannot sync to itself.")
    protocol = payload.get("protocol", 1)  # senders before 0.2.0 didn't send it
    if not isinstance(protocol, int) or protocol < MIN_SENDER_PROTOCOL:
        raise UpgradeRequired(
            f"The sending copy is too old for this copy (version {__version__}). "
            "Update the sending copy: git pull, uv sync, then restart it.")
    raw_items = payload.get("items") or []
    raw_events = payload.get("events") or []
    raw_deleted = payload.get("deleted") or []
    raw_deleted_ev = payload.get("deleted_events") or []  # protocol 3 senders
    if (len(raw_items) > 2 * BATCH or len(raw_events) > 2 * BATCH or len(raw_deleted) > 2 * BATCH
            or len(raw_deleted_ev) > 2 * BATCH):
        _bad("Too many records in one push; send them in batches.")
    new_items = [_check_item(i) for i in raw_items]
    new_events = []
    for e in raw_events:
        checked = _check_event(e)
        new_events.append(checked or {"id": e["id"], "skip": True})
    deleted = []
    for d in raw_deleted:
        if not isinstance(d.get("id"), int) or not HEX.fullmatch(str(d.get("item_id", ""))):
            _bad("invalid deleted entry")
        deleted.append(d)
    deleted_ev = []
    for d in raw_deleted_ev if isinstance(raw_deleted_ev, list) else []:
        if not isinstance(d, dict) or not isinstance(d.get("id"), int) or not isinstance(d.get("event_id"), int):
            _bad("invalid deleted_events entry")
        deleted_ev.append(d)

    raw_share = payload.get("share") if isinstance(payload.get("share"), dict) else {}
    shared = {k: raw_share.get(k) is True for k in SHARE_DEFAULT}  # older senders share nothing
    st = status(conn, origin)
    counts = {"items": 0, "events": 0, "duplicate_events": 0, "skipped_events": 0, "deleted": 0,
              "deleted_events": 0}
    for it in new_items:
        row = conn.execute("SELECT origin, rank, status FROM items WHERE id = ?", (it["id"],)).fetchone()
        if row and row["origin"] != origin and not handover.adopt(conn, it["id"], origin):
            _bad(f"item {it['id']} belongs to {row['origin']}, not {origin}")
        ranked = it["status"] in items.RANKED
        title = it.pop("title")
        title = title if shared["titles"] and title else placeholder(it["area"], it["id"])
        it["project"] = it["project"] if shared["titles"] else ""
        if row:
            rank = row["rank"] if ranked and row["rank"] is not None else (items._bottom_rank(conn) if ranked else None)
            sets = {k: v for k, v in it.items() if k != "id"}
            sets.update(rank=rank, touched_at=it["updated_at"], title=title)
            conn.execute(f"UPDATE items SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                         (*sets.values(), it["id"]))
            # The came-in date can be moved on the sender; keep the created event with it.
            conn.execute("UPDATE events SET at = ? WHERE item_id = ? AND type = 'created'",
                         (it["created_at"], it["id"]))
        else:
            row = {**it, "title": title, "origin": origin,
                   "touched_at": it["updated_at"],
                   "rank": items._bottom_rank(conn) if ranked else None}
            conn.execute(f"INSERT INTO items({', '.join(row)}) VALUES({', '.join('?' * len(row))})",
                         tuple(row.values()))
        counts["items"] += 1

    last_ev = st["last_event_id"]
    for e in sorted(new_events, key=lambda e: e["id"]):
        if e.get("skip"):
            counts["skipped_events"] += 1
            last_ev = max(last_ev, e["id"])
            continue
        known = conn.execute("SELECT origin FROM items WHERE id = ?", (e["item_id"],)).fetchone()
        if not known or known["origin"] != origin:
            counts["skipped_events"] += 1  # item deleted on the sender since; its tombstone follows
        else:
            rid = f"{origin}:{e['id']}"
            detail = e["detail"] if shared["details"] else ""
            if conn.execute("SELECT 1 FROM events WHERE remote_id = ?", (rid,)).fetchone():
                conn.execute("UPDATE events SET detail = ? WHERE remote_id = ?", (detail, rid))
                counts["duplicate_events"] += 1
            else:
                conn.execute(
                    "INSERT INTO events(item_id, at, type, from_status, to_status, detail, remote_id) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?)",
                    (e["item_id"], e["at"], e["type"], e["from_status"], e["to_status"], detail, rid))
                counts["events"] += 1
        last_ev = max(last_ev, e["id"])

    last_del_ev = st.get("last_deleted_event_id", 0)
    for d in sorted(deleted_ev, key=lambda d: d["id"]):
        cur = conn.execute("DELETE FROM events WHERE remote_id = ?", (f"{origin}:{d['event_id']}",))
        counts["deleted_events"] += cur.rowcount
        last_del_ev = max(last_del_ev, d["id"])

    last_del = st["last_deleted_id"]
    for d in deleted:
        cur = conn.execute("DELETE FROM items WHERE id = ? AND origin = ?", (d["item_id"], origin))
        counts["deleted"] += cur.rowcount
        last_del = max(last_del, d["id"])

    # Apply the sender's current sharing rules to everything already received from it.
    if not shared["titles"]:
        conn.execute("UPDATE items SET title = area || ' item #' || substr(id, 1, 4), project = '' "
                     "WHERE origin = ? AND handover = ''", (origin,))
    if not shared["details"]:
        conn.execute("UPDATE events SET detail = '' WHERE remote_id LIKE ? AND detail != ''",
                     (f"{origin}:%",))

    db.set_meta(conn, _state_key(origin), {
        **db.get_meta(conn, _state_key(origin), {}),
        "share": shared,
        "last_event_id": last_ev, "last_deleted_id": last_del, "last_deleted_event_id": last_del_ev,
        "last_push_at": db.now(), "from": sender_ip,
        "version": str(payload.get("version") or "")[:20] or None, "protocol": protocol,
    })
    conn.commit()
    return {**counts, "last_event_id": last_ev, "last_deleted_id": last_del,
            "last_deleted_event_id": last_del_ev}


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


def outgoing(conn, after_event: int, after_deleted: int, after_deleted_ev: int | None = None) -> dict:
    """The next batch to send: bare events after the cursor, the items they touch, tombstones.

    Events of items deleted since are still sent: the receiver skips them and moves on."""
    sh = share(conn)
    events = []
    for r in conn.execute(
            f"SELECT {', '.join(BARE_EVENT)}, detail FROM events WHERE id > ? AND remote_id IS NULL "
            f"AND type IN ({', '.join(repr(t) for t in sorted(EVENT_TYPES))}) "
            "ORDER BY id LIMIT ?", (after_event, BATCH)):
        e = dict(r)
        detail = e.pop("detail")
        if sh["details"] and e["type"] in DETAIL_TYPES and detail:
            e["detail"] = detail
        events.append(e)
    deleted_ev = [] if after_deleted_ev is None else [dict(r) for r in conn.execute(
        "SELECT id, event_id, item_id FROM sync_deleted_events WHERE id > ? ORDER BY id LIMIT ?",
        (after_deleted_ev, BATCH))]
    ids = sorted({e["item_id"] for e in events} | {d["item_id"] for d in deleted_ev})
    found = []
    if ids:
        for r in conn.execute(
                f"SELECT {', '.join(BARE_ITEM)}, title, project FROM items WHERE origin = ? "
                f"AND id IN ({','.join('?' * len(ids))})", (db.INSTANCE, *ids)):
            it = dict(r)
            title, project = it.pop("title"), it.pop("project")
            if sh["titles"]:
                it["title"] = title
                if project:
                    it["project"] = project
            found.append(it)
    deleted = [dict(r) for r in conn.execute(
        "SELECT id, item_id FROM sync_deleted WHERE id > ? ORDER BY id LIMIT ?", (after_deleted, BATCH))]
    out = {"origin": db.INSTANCE, "protocol": PROTOCOL, "version": __version__, "share": sh,
           "items": found, "events": events, "deleted": deleted}
    if after_deleted_ev is not None:
        out["deleted_events"] = [{"id": d["id"], "event_id": d["event_id"]} for d in deleted_ev]
    return out


def push_once(conn) -> dict:
    if not SYNC_URL or not TOKEN:
        raise NotConfigured("set TASKMASTER_SYNC_URL and TASKMASTER_SYNC_TOKEN to sync")
    sent = {"events": 0, "items": 0, "deleted": 0}
    st = _call("GET", f"/status?origin={db.INSTANCE}")
    their_version = st.get("version")  # receivers before 0.2.0 don't say
    their_protocol = st.get("protocol", 1)
    db.set_meta(conn, "sync_out", {**db.get_meta(conn, "sync_out", {}),
                                   "receiver_version": their_version})
    if their_protocol < MIN_RECEIVER_PROTOCOL:
        raise UpgradeRequired(
            f"The receiving copy (version {their_version or 'before 0.2.0'}) is too old for this "
            "copy. Update the receiving copy.")
    if st.get("min_protocol", 1) > PROTOCOL:
        raise UpgradeRequired(
            f"The receiving copy (version {their_version}) needs a newer version of this copy. "
            "Update this copy: git pull, uv sync, then restart it.")
    conn.commit()
    if their_protocol >= 2:  # receivers before 0.3.0 have no hand-overs
        got = handover.collect(
            conn, lambda: _call("GET", f"/handover?origin={db.INSTANCE}"),
            lambda body: _call("POST", "/handover/ack", body))
        if any(got.values()):
            sent["collected"] = got
    cur_ev, cur_del = st["last_event_id"], st["last_deleted_id"]
    # Receivers before 0.4.0 can't drop a replaced event; hold everything until they update.
    cur_del_ev = st.get("last_deleted_event_id") if their_protocol >= EVENTS_EDIT_PROTOCOL else None
    if cur_del_ev is None and conn.execute("SELECT 1 FROM sync_deleted_events LIMIT 1").fetchone():
        raise UpgradeRequired(
            f"Milestones were edited here, and the receiving copy (version {their_version}) is too "
            "old to apply that. Update the receiving copy: git pull, then restart it.")
    # After the sharing settings change, everything is sent again under the new rules
    # (the receiver updates what it has; its cursor stays where it was until we pass it).
    resend = bool(db.get_meta(conn, "sync_resend", False)) and their_protocol >= 2
    pos = 0 if resend else cur_ev
    while True:
        batch = outgoing(conn, pos, cur_del, cur_del_ev)
        if not batch["events"] and not batch["deleted"] and not batch.get("deleted_events"):
            break
        res = _call("POST", "/push", batch)
        for k in ("events", "items", "deleted"):
            sent[k] += len(batch[k])
        new_pos = max([res["last_event_id"], *(e["id"] for e in batch["events"])])
        new_del_ev = res.get("last_deleted_event_id") if cur_del_ev is not None else None
        if (new_pos, res["last_deleted_id"], new_del_ev) == (pos, cur_del, cur_del_ev):
            raise RuntimeError("the receiver accepted the push but its cursor did not move")
        pos, cur_del, cur_del_ev = new_pos, res["last_deleted_id"], new_del_ev
        cur_ev = res["last_event_id"]
    if resend:
        db.set_meta(conn, "sync_resend", False)
    db.set_meta(conn, "sync_out", {
        **db.get_meta(conn, "sync_out", {}),
        "last_ok_at": db.now(), "last_error": None, "cursor": cur_ev, "last_sent": sent,
        "update_required": False,
    })
    conn.commit()
    return sent


def record_error(conn, message: str, update_required: bool = False) -> None:
    db.set_meta(conn, "sync_out", {
        **db.get_meta(conn, "sync_out", {}), "last_error": message, "last_error_at": db.now(),
        # 426 = the receiver refused this copy's version.
        "update_required": update_required or message.startswith("426 "),
    })
    conn.commit()


def outbox(conn) -> dict:
    st = db.get_meta(conn, "sync_out", {})
    cursor = st.get("cursor", 0)
    pending = conn.execute(
        "SELECT COUNT(*) AS n FROM events WHERE id > ? AND remote_id IS NULL "
        f"AND type IN ({', '.join(repr(t) for t in sorted(EVENT_TYPES))})", (cursor,)
    ).fetchone()["n"]
    rv = st.get("receiver_version")
    return {
        "version": __version__,
        "protocol": PROTOCOL,
        "receiver_version": rv,
        "receiver_newer": bool(rv) and version_tuple(rv) > version_tuple(__version__),
        "update_required": bool(st.get("update_required")),
        "configured": bool(SYNC_URL and TOKEN),
        "url": SYNC_URL,
        "every_seconds": SYNC_EVERY,
        "receives": receives(),
        "pending_changes": pending if SYNC_URL else None,
        **{k: st.get(k) for k in ("last_ok_at", "last_error", "last_error_at", "last_sent")},
        "received": [_received(conn, r["key"])
                     for r in conn.execute("SELECT key FROM meta WHERE key LIKE 'sync_in:%'")],
    }


def _received(conn, key) -> dict:
    st = db.get_meta(conn, key)
    v = st.get("version")
    return {**st, "origin": key.split(":", 1)[1],
            # A copy that hasn't pushed yet hasn't reported its version.
            "sender_older": (version_tuple(v) < version_tuple(__version__)) if v else bool(st.get("last_push_at"))}
