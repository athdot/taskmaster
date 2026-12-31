"""Stats from the event log: turnaround, time with the ball vs waiting, load at intake."""

import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from . import db
from .workdays import Calendar

DAY = 86400.0


def _timeline(events: list[dict], end: datetime, cal: Calendar | None = None, area=None) -> dict:
    """Seconds spent in each status, from the item's status-changing events (working time
    only, for areas that count working days)."""
    span = (lambda a, b: cal.seconds(a, b, area)) if cal else (lambda a, b: (b - a).total_seconds())
    spent = defaultdict(float)
    cur, since = None, None
    for e in events:
        if e["to_status"] is None:
            continue
        t = db.parse_ts(e["at"])
        if cur is not None:
            spent[cur] += span(since, t)
        cur, since = e["to_status"], t
    if cur is not None and cur not in ("delivered", "dropped"):
        spent[cur] += span(since, end)
    return spent


def _until_first_delivery(events: list[dict]) -> list[dict]:
    out = []
    for e in events:
        out.append(e)
        if e["to_status"] == "delivered":
            break
    return out


def item_metrics(item: dict, events: list[dict], cal: Calendar | None = None) -> dict:
    """Turnaround = created to first delivery. On me = inbox + active time in that span.
    In areas that count working days, weekends and holidays are left out."""
    first = item["first_delivered_at"]
    end = db.parse_ts(first) if first else datetime.now(db.TZ)
    spent = _timeline(_until_first_delivery(events), end, cal, item["area"])
    start = db.parse_ts(item["created_at"])
    total = cal.seconds(start, end, item["area"]) if cal else (end - start).total_seconds()
    return {
        "turnaround_days": total / DAY if first else None,
        "on_me_days": (spent["inbox"] + spent["active"]) / DAY,
        "waiting_days": spent["waiting"] / DAY,
        "parked_days": spent["parked"] / DAY,
    }


def _median(xs):
    return round(statistics.median(xs), 1) if xs else None


def _summary(rows: list[dict]) -> dict:
    t = [r["m"]["turnaround_days"] for r in rows]
    me = [r["m"]["on_me_days"] for r in rows]
    w = [r["m"]["waiting_days"] for r in rows]
    return {
        "n": len(rows),
        "median_turnaround": _median(t),
        "median_on_me": _median(me),
        "median_waiting": _median(w),
        "reopened": sum(1 for r in rows if r["reopen_count"]),
    }


def _load_buckets(rows: list[dict]) -> list[dict]:
    """Split delivered items by how many open items there were when each came in."""
    if not rows:
        return []
    loads = sorted(r["load_at_intake"] for r in rows)
    if len(rows) >= 6:
        q = statistics.quantiles(loads, n=3, method="inclusive")
        edges = [q[0], q[1]]
    else:
        edges = [5, 10]
    names = ["Light", "Medium", "Heavy"]
    groups = defaultdict(list)
    for r in rows:
        i = 0 if r["load_at_intake"] <= edges[0] else 1 if r["load_at_intake"] <= edges[1] else 2
        groups[i].append(r)
    out = []
    for i, name in enumerate(names):
        g = groups.get(i, [])
        ls = [r["load_at_intake"] for r in g]
        out.append({
            "bucket": name,
            "range": f"{min(ls)}–{max(ls)} open" if ls else "",
            **_summary(g),
        })
    return out


def _by(rows, key, top=8):
    groups = defaultdict(list)
    for r in rows:
        groups[r[key] or "Not specified"].append(r)
    out = [{"key": k, **_summary(g)} for k, g in groups.items()]
    out.sort(key=lambda x: -x["n"])
    return out[:top]


def _week_start(d):
    return d - timedelta(days=d.weekday())


def compute(conn, *, area=None, days=90) -> dict:
    today = db.today()
    since = today - timedelta(days=days)
    where, args = "", []
    if area:
        where, args = " AND area = ?", [area]
    where += db.origin_sql(conn)
    items = [dict(r) for r in conn.execute(f"SELECT * FROM items WHERE 1=1{where}", args)]
    ev_by_item = defaultdict(list)
    for e in conn.execute("SELECT item_id, at, type, from_status, to_status FROM events ORDER BY at, id"):
        ev_by_item[e["item_id"]].append(dict(e))

    cal = Calendar.load(conn)
    delivered = []
    for it in items:
        it["m"] = item_metrics(it, ev_by_item[it["id"]], cal)
        if it["first_delivered_at"] and db.local_date(it["first_delivered_at"]) >= since:
            delivered.append(it)

    # Weekly in (created) and out (first delivered), last 12 weeks.
    start = _week_start(today) - timedelta(weeks=11)
    weeks = [start + timedelta(weeks=i) for i in range(12)]
    created = Counter(_week_start(db.local_date(i["created_at"])) for i in items)
    out = Counter(_week_start(db.local_date(i["first_delivered_at"]))
                  for i in items if i["first_delivered_at"])
    weekly = [{"week": w.isoformat(), "in": created.get(w, 0), "out": out.get(w, 0)} for w in weeks]

    open_items = [i for i in items if i["status"] in ("inbox", "active", "waiting")]
    oldest = min(open_items, key=lambda i: i["created_at"], default=None)
    parked = [i for i in items if i["status"] == "parked"]
    total_me = sum(i["m"]["on_me_days"] for i in delivered)
    total_wait = sum(i["m"]["waiting_days"] for i in delivered)

    return {
        "area": area,
        "days": days,
        "workday_areas": sorted(cal.areas),
        "since": since.isoformat(),
        "summary": _summary(delivered),
        "share_waiting": round(total_wait / (total_me + total_wait), 3) if (total_me + total_wait) else None,
        "by_load": _load_buckets(delivered),
        "by_size": _by(delivered, "size"),
        "by_area": _by(delivered, "area"),
        "by_requester": _by(delivered, "requester"),
        "by_source": _by(delivered, "source"),
        "weekly": weekly,
        "now": {
            "open": len(open_items),
            "on_me": sum(1 for i in open_items if i["status"] in ("inbox", "active")),
            "waiting": sum(1 for i in open_items if i["status"] == "waiting"),
            "parked": len(parked),
            "oldest_open": {"id": oldest["id"], "title": oldest["title"],
                            "days": cal.days_between(db.local_date(oldest["created_at"]), today,
                                                     oldest["area"])} if oldest else None,
        },
        "delivered": [
            {"id": i["id"], "title": i["title"], "area": i["area"], "size": i["size"],
             "requester": i["requester"], "load": i["load_at_intake"],
             "reopens": i["reopen_count"], "delivered": db.local_date(i["first_delivered_at"]).isoformat(),
             **{k: round(v, 2) if v is not None else None for k, v in i["m"].items()}}
            for i in sorted(delivered, key=lambda i: i["first_delivered_at"], reverse=True)
        ],
    }
