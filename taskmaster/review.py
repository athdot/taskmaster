"""Weekly review (what needs a decision; shown on the Now page) and the status report (what
to show in a team sync)."""

import json
from datetime import UTC, date, datetime, time, timedelta

from . import db, items


def review(conn, area=None) -> dict:
    last = db.get_meta(conn, "last_review_at")
    open_rows = items.listing(conn, status="inbox,active,waiting", area=area)
    today = db.today()
    soon = (today + timedelta(days=7)).isoformat()
    since = last or (today - timedelta(days=7)).isoformat() + "T00:00:00Z"
    delivered = [r for r in items.listing(conn, status="delivered", area=area)
                 if r["delivered_at"] and r["delivered_at"] >= since]
    parked = items.listing(conn, status="parked", area=area)
    return {
        "last_review_at": last,
        "inbox": [r for r in open_rows if r["status"] == "inbox"],
        "stale": [r for r in open_rows if r["stale"] and r["status"] == "active"],
        "follow_up": [r for r in open_rows if r["stale"] and r["status"] == "waiting"],
        "parked_back": [r for r in parked if r["park_until"] <= today.isoformat()],
        "parked_later": [r for r in parked if r["park_until"] > today.isoformat()],
        "due_soon": sorted([r for r in open_rows if r["due"] and r["due"] <= soon],
                           key=lambda r: r["due"]),
        "delivered": delivered,
        "since": since,
    }


def mark_reviewed(conn) -> str:
    ts = db.now()
    db.set_meta(conn, "last_review_at", ts)
    conn.commit()
    return ts


def report(conn, *, area=None, since=None) -> dict:
    key = f"last_report_at:{area or '*'}"
    last = db.get_meta(conn, key)
    if since:
        # A date means local midnight at the start of that day.
        since_ts = _local_midnight(date.fromisoformat(since)) if len(since) == 10 else since
    else:
        since_ts = last or _local_midnight(db.today() - timedelta(days=7))

    where, args = "", []
    if area:
        where, args = " AND i.area = ?", [area]
    where += db.origin_sql(conn, "i")

    delivered = items.decorate(conn, [dict(r) for r in conn.execute(
        f"SELECT * FROM items i WHERE status = 'delivered' AND delivered_at >= ?{where} "
        "ORDER BY delivered_at DESC", [since_ts, *args])])
    new = items.decorate(conn, [dict(r) for r in conn.execute(
        f"SELECT * FROM items i WHERE created_at >= ?{where} ORDER BY created_at DESC",
        [since_ts, *args])])
    active = items.listing(conn, status="active", area=area)
    waiting = items.listing(conn, status="waiting", area=area)
    inbox = items.listing(conn, status="inbox", area=area)
    parked = items.listing(conn, status="parked", area=area)

    # Decisions: re-ranks, parks, drops and reopens since the last report.
    decisions = []
    for e in conn.execute(
        f"SELECT e.*, i.title, i.area FROM events e JOIN items i ON i.id = e.item_id "
        f"WHERE e.at >= ?{where} AND (e.type IN ('rank', 'reopened') "
        "OR e.to_status IN ('parked', 'dropped')) ORDER BY e.at DESC",
        [since_ts, *args],
    ):
        e = dict(e)
        e["meta"] = json.loads(e["meta"])
        decisions.append(e)

    # Notes written since, for the active and waiting items (what moved).
    progress = {}
    for e in conn.execute(
        f"SELECT e.item_id, e.detail, e.at FROM events e JOIN items i ON i.id = e.item_id "
        f"WHERE e.type IN ('note', 'step') AND e.at >= ?{where} ORDER BY e.at", [since_ts, *args]
    ):
        progress.setdefault(e["item_id"], []).append({"detail": e["detail"], "at": e["at"]})

    return {
        "area": area,
        "since": since_ts,
        "last_report_at": last,
        "delivered": delivered,
        "new": new,
        "active": active,
        "waiting": waiting,
        "inbox": inbox,
        "parked": parked,
        "decisions": decisions,
        "log": decision_log(conn, since_ts, None, area),
        "progress": progress,
    }


# Every milestone in a period, item by item: what the reports call the decision log.
LOG_KINDS = ("received", "started", "handed_off", "resumed", "delivered", "reopened", "parked",
             "dropped", "priority", "back_to_inbox")


def _log_kind(e) -> str | None:
    if e["type"] == "created":
        return "received"
    if e["type"] == "rank":
        return "priority"
    if e["type"] == "reopened":
        return "reopened"
    if e["type"] != "status" or not e["to_status"]:
        return None
    to, fr = e["to_status"], e["from_status"]
    if to == "waiting":
        return "handed_off"
    if to == "active":
        return "resumed" if fr in ("waiting", "parked") else "started"
    if to == "inbox":
        return "back_to_inbox"
    return to  # delivered, parked, dropped


def decision_log(conn, since_ts: str, until_ts: str | None = None, area: str | None = None) -> list[dict]:
    where, args = "", [since_ts]
    if until_ts:
        where += " AND e.at < ?"
        args.append(until_ts)
    if area:
        where += " AND i.area = ?"
        args.append(area)
    where += db.origin_sql(conn, "i")
    by_item: dict[str, dict] = {}
    for e in conn.execute(
        "SELECT e.*, i.title, i.area, i.project, i.status AS item_status, i.origin FROM events e "
        f"JOIN items i ON i.id = e.item_id WHERE e.at >= ?{where} "
        "AND e.type IN ('created', 'status', 'reopened', 'rank') ORDER BY e.at, e.id", args):
        kind = _log_kind(e)
        if not kind:
            continue
        meta = json.loads(e["meta"] or "{}")
        entry = {"kind": kind, "at": e["at"], "date": db.local_date(e["at"]).isoformat(),
                 "reason": e["detail"], "waiting_on": meta.get("waiting_on", ""),
                 "park_until": meta.get("park_until")}
        if kind == "priority":
            entry.update({"from": meta.get("from"), "to": meta.get("to")})
        it = by_item.setdefault(e["item_id"], {
            "id": e["item_id"], "title": e["title"], "area": e["area"], "project": e["project"],
            "status": e["item_status"], "origin": e["origin"], "entries": []})
        it["entries"].append(entry)
    return sorted(by_item.values(), key=lambda it: (it["project"].lower() or "\uffff", it["entries"][0]["at"]))


def _local_midnight(d: date) -> str:
    return datetime.combine(d, time(0), db.TZ).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def mark_reported(conn, area=None) -> str:
    ts = db.now()
    db.set_meta(conn, f"last_report_at:{area or '*'}", ts)
    conn.commit()
    return ts
