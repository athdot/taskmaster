"""Quarterly review: one calendar quarter, compared with the one before.

All figures come from the event log, like the rest of the stats: delivered = first delivered
in the quarter, received = created in the quarter, decisions = events dated in the quarter.
"""

import json
import statistics
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time

from . import db, items, review, stats
from .workdays import Calendar

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _ts(d: date) -> str:
    """Local midnight at the start of a day, as a UTC timestamp string."""
    return datetime.combine(d, time(0), db.TZ).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def bounds(year: int, q: int) -> tuple[date, date]:
    start = date(year, 3 * q - 2, 1)
    end = date(year + 1, 1, 1) if q == 4 else date(year, 3 * q + 1, 1)
    return start, end


def previous(year: int, q: int) -> tuple[int, int]:
    return (year - 1, 4) if q == 1 else (year, q - 1)


def current() -> tuple[int, int]:
    t = db.today()
    return t.year, (t.month - 1) // 3 + 1


def _median(xs):
    return round(statistics.median(xs), 1) if xs else None


def _summary(rows: list[dict], received: int, ev_in: list[dict]) -> dict:
    t = [r["m"]["turnaround_days"] for r in rows]
    me = sum(r["m"]["on_me_days"] for r in rows)
    wait = sum(r["m"]["waiting_days"] for r in rows)
    return {
        "delivered": len(rows),
        "received": received,
        "median_turnaround": _median(t),
        "median_active": _median([r["m"]["on_me_days"] for r in rows]),
        "median_waiting": _median([r["m"]["waiting_days"] for r in rows]),
        "share_waiting": round(wait / (me + wait), 3) if (me + wait) else None,
        "reopened": sum(1 for e in ev_in if e["type"] == "reopened"),
        "parked": sum(1 for e in ev_in if e["to_status"] == "parked"),
        "dropped": sum(1 for e in ev_in if e["to_status"] == "dropped"),
        "reprioritized": sum(1 for e in ev_in if e["type"] == "rank"),
    }


def _status_at(events: list[dict], ts: str) -> str | None:
    status = None
    for e in events:
        if e["at"] >= ts:
            break
        if e["to_status"] is not None:
            status = e["to_status"]
    return status


def quarter(conn, *, area=None, year=None, q=None) -> dict:
    if year is None or q is None:
        year, q = current()
    if not (2000 <= year <= 2100 and 1 <= q <= 4):
        raise items.Invalid("The quarter must be 1 to 4 and the year between 2000 and 2100.")
    start, end = bounds(year, q)
    py, pq = previous(year, q)
    pstart, pend = bounds(py, pq)
    s_ts, e_ts, ps_ts = _ts(start), _ts(end), _ts(pstart)
    today = db.today()
    in_progress = start <= today < end

    where, args = "", []
    if area:
        where, args = " AND area = ?", [area]
    where += db.origin_sql(conn)
    rows = [dict(r) for r in conn.execute(f"SELECT * FROM items WHERE 1=1{where}", args)]
    by_id = {r["id"]: r for r in rows}
    ev_by_item = defaultdict(list)
    for e in conn.execute("SELECT * FROM events ORDER BY at, id"):
        if e["item_id"] in by_id:
            e = dict(e)
            e["meta"] = json.loads(e["meta"] or "{}")
            ev_by_item[e["item_id"]].append(e)
    cal = Calendar.load(conn)
    for r in rows:
        r["m"] = stats.item_metrics(r, ev_by_item[r["id"]], cal)

    def delivered_in(a, b):
        return [r for r in rows if r["first_delivered_at"] and a <= r["first_delivered_at"] < b]

    def received_in(a, b):
        return [r for r in rows if a <= r["created_at"] < b]

    def events_in(a, b):
        return [e for evs in ev_by_item.values() for e in evs if a <= e["at"] < b]

    delivered = delivered_in(s_ts, e_ts)
    received = received_in(s_ts, e_ts)
    ev_q = events_in(s_ts, e_ts)
    this = _summary(delivered, len(received), ev_q)
    prev = _summary(delivered_in(ps_ts, s_ts), len(received_in(ps_ts, s_ts)), events_in(ps_ts, s_ts))

    # Month by month.
    months = []
    for i in range(3):
        m0 = date(year, 3 * q - 2 + i, 1)
        m1 = date(year + (m0.month == 12), m0.month % 12 + 1, 1)
        a, b = _ts(m0), _ts(m1)
        months.append({"month": f"{MONTHS[m0.month - 1]} {year}", "start": m0.isoformat(),
                       "received": len(received_in(a, b)), "delivered": len(delivered_in(a, b)),
                       "future": m0 > today})

    def grouped(key):
        groups = defaultdict(list)
        for r in delivered:
            groups[r[key] or "Not specified"].append(r)
        rec = Counter((r[key] or "Not specified") for r in received)
        out = [{"key": k, "delivered": len(g), "received": rec.get(k, 0),
                "median_turnaround": _median([r["m"]["turnaround_days"] for r in g])}
               for k, g in groups.items()]
        out += [{"key": k, "delivered": 0, "received": n, "median_turnaround": None}
                for k, n in rec.items() if k not in groups]
        return sorted(out, key=lambda x: (-x["delivered"], -x["received"], x["key"]))

    def brief(r):
        return {"id": r["id"], "title": r["title"], "area": r["area"], "requester": r["requester"],
                "size": r["size"], "origin": r["origin"], "project": r["project"], "ref": r["ref"]}

    delivered_list = [
        {**brief(r), "delivered": db.local_date(r["first_delivered_at"]).isoformat(),
         "received": db.local_date(r["created_at"]).isoformat(),
         "turnaround_days": round(r["m"]["turnaround_days"], 1),
         "active_days": round(r["m"]["on_me_days"], 1),
         "waiting_days": round(r["m"]["waiting_days"], 1), "reopens": r["reopen_count"]}
        for r in sorted(delivered, key=lambda r: r["first_delivered_at"])
    ]

    decisions = []
    for e in ev_q:
        if e["type"] == "reopened" or e["to_status"] in ("parked", "dropped"):
            kind = "reopened" if e["type"] == "reopened" else e["to_status"]
            decisions.append({**brief(by_id[e["item_id"]]), "kind": kind, "reason": e["detail"],
                              "date": db.local_date(e["at"]).isoformat(),
                              "park_until": e["meta"].get("park_until")})
    decisions.sort(key=lambda d: d["date"])

    # What is still open at the end of the quarter (or now, for the current one).
    cut = db.now() if in_progress else e_ts
    carry = []
    for r in rows:
        st = r["status"] if in_progress else _status_at(ev_by_item[r["id"]], cut)
        if st in items.OPEN or st == "parked":
            carry.append({**brief(r), "status": st, "rank": r["rank"] if in_progress else None,
                          "received": db.local_date(r["created_at"]).isoformat(),
                          "age_days": cal.days_between(db.local_date(r["created_at"]),
                                                       end if not in_progress else today, r["area"])})
    order = {"active": 0, "waiting": 1, "inbox": 2, "parked": 3}
    carry.sort(key=lambda c: (order[c["status"]], c["rank"] if c["rank"] is not None else 1e9, c["received"]))

    longest = sorted(delivered_list, key=lambda d: -d["turnaround_days"])[:5]

    return {
        "year": year, "quarter": q, "label": f"Q{q} {year}", "area": area,
        "start": start.isoformat(), "end": end.isoformat(), "in_progress": in_progress,
        "previous_label": f"Q{pq} {py}",
        "summary": this, "previous": prev,
        "months": months,
        "by_area": [] if area else grouped("area"),
        "by_requester": grouped("requester")[:8],
        "by_size": grouped("size"),
        "by_project": [{**g, "key": "No project" if g["key"] == "Not specified" else g["key"]}
                       for g in grouped("project")] if any(r["project"] for r in rows) else [],
        "delivered": delivered_list,
        "longest": longest,
        "decisions": decisions,
        "log": review.decision_log(conn, s_ts, e_ts, area),
        "carry_over": carry,
        "carry_counts": dict(Counter(c["status"] for c in carry)),
    }
