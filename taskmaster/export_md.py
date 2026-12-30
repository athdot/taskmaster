"""Markdown versions of the sync report and Quarter at a Glance (for sharing, or for an LLM)."""

from datetime import date

from . import db, items

LABEL = {"inbox": "Inbox", "active": "Active", "waiting": "Waiting", "parked": "Parked",
         "delivered": "Delivered", "dropped": "Dropped"}


def _day(iso: str | None) -> str:
    if not iso:
        return ""
    d = date.fromisoformat(iso[:10]) if len(iso) == 10 else db.local_date(iso)
    return d.strftime("%b %-d, %Y")


def _days(x) -> str:
    if x is None:
        return "–"
    return f"{x * 24:.0f}h" if x < 1 else f"{x:.1f}d"


def _pct(x) -> str:
    return "–" if x is None else f"{round(x * 100)}%"


def _clean(text) -> str:
    """One line of text (newlines collapsed)."""
    return " ".join(str(text or "").split())


def _cell(text) -> str:
    """Text for a table cell: one line, pipes escaped."""
    return _clean(text).replace("|", "\\|")


def _who(it) -> str:
    return f" (requested by {_clean(it['requester'])})" if it.get("requester") else ""


def report_md(r: dict) -> str:
    title = r["area"] or "All areas"
    out = [f"# {title}: status update", "",
           f"Period: {_day(r['since'])} to {_day(db.now())}. Prepared {_day(db.now())}.", ""]

    def progress(it):
        return [f"   - {_clean(p['detail'])}" for p in r["progress"].get(it["id"], []) if p["detail"]]

    def section(name, rows, fmt, numbered=False):
        out.append(f"## {name} ({len(rows)})")
        out.append("")
        if not rows:
            out.extend(["None.", ""])
            return
        for i, it in enumerate(rows, 1):
            out.append(f"{f'{i}.' if numbered else '-'} {fmt(it)}")
            out.extend(progress(it))
        out.append("")

    section("Delivered", r["delivered"],
            lambda it: f"{_clean(it['title'])}{_who(it)}, delivered {_day(it['delivered_at'])}")
    section("In progress, in priority order", r["active"],
            lambda it: f"{_clean(it['title'])}{_who(it)}" + (f", due {_day(it['due'])}" if it["due"] else ""),
            numbered=True)
    section("Waiting on others", r["waiting"],
            lambda it: f"{_clean(it['title'])}{_who(it)}: waiting on {_clean(it['waiting_on'])}, "
                       f"{it.get('waiting_days', 0)} days")
    if r["decisions"]:
        out.extend(["## Priority decisions", ""])
        for d in r["decisions"]:
            why = f": {_clean(d['detail'])}" if d["detail"] else ""
            if d["type"] == "rank":
                way = "raised" if (d["meta"].get("to") or 0) < (d["meta"].get("from") or 0) else "lowered"
                out.append(f"- {_clean(d['title'])}: priority {way} (#{d['meta'].get('from')} → #{d['meta'].get('to')}){why}")
            elif d["type"] == "reopened":
                out.append(f"- {_clean(d['title'])}: reopened{why}")
            elif d["to_status"] == "parked":
                out.append(f"- {_clean(d['title'])}: parked until {_day(d['meta'].get('park_until'))}{why}")
            else:
                out.append(f"- {_clean(d['title'])}: dropped{why}")
        out.append("")
    section("New requests", r["new"],
            lambda it: f"{_clean(it['title'])}{_who(it)}, {LABEL[it['status']].lower()}")
    if r["inbox"]:
        section("Not started yet", r["inbox"], lambda it: f"{_clean(it['title'])}{_who(it)}")
    if r["parked"]:
        section("Parked", r["parked"],
                lambda it: f"{_clean(it['title'])}: {_clean(it['park_reason'])}; review {_day(it['park_until'])}")
    return "\n".join(out).rstrip() + "\n"


def quarter_md(qd: dict) -> str:
    s, p = qd["summary"], qd["previous"]
    scope = qd["area"] or "All areas"
    end = date.fromisoformat(qd["end"])
    last = db.today() if qd["in_progress"] else date.fromordinal(end.toordinal() - 1)
    period = f"{_day(qd['start'])} to {_day(last.isoformat())}"
    out = [f"# {qd['label']} at a Glance: {scope}", "",
           f"Period: {period}" + (" (quarter in progress, figures to date)" if qd["in_progress"] else "")
           + f". Compared with {qd['previous_label']}.", "",
           "## Summary", "",
           f"| Measure | {qd['label']} | {qd['previous_label']} |", "| --- | ---: | ---: |"]
    for name, k, f in [("Items received", "received", str), ("Items delivered", "delivered", str),
                       ("Median turnaround", "median_turnaround", _days),
                       ("Median active time", "median_active", _days),
                       ("Median time waiting on others", "median_waiting", _days),
                       ("Share of time waiting on others", "share_waiting", _pct),
                       ("Reopened", "reopened", str), ("Priority changes", "reprioritized", str),
                       ("Parked", "parked", str), ("Dropped", "dropped", str)]:
        out.append(f"| {name} | {f(s[k])} | {f(p[k])} |")
    out += ["", "## By month", "", "| Month | Received | Delivered |", "| --- | ---: | ---: |"]
    for m in qd["months"]:
        out.append(f"| {m['month']} | {'–' if m['future'] else m['received']} | {'–' if m['future'] else m['delivered']} |")

    def table(title, rows, label):
        if not rows:
            return
        out.extend(["", f"## {title}", "", f"| {label} | Received | Delivered | Median turnaround |",
                    "| --- | ---: | ---: | ---: |"])
        for r in rows:
            out.append(f"| {_cell(r['key'])} | {r['received']} | {r['delivered']} | {_days(r['median_turnaround'])} |")

    table("By area", qd["by_area"], "Area")
    table("By requester", qd["by_requester"], "Requester")
    table("By size", qd["by_size"], "Size")

    out += ["", f"## Delivered ({len(qd['delivered'])})", ""]
    if qd["delivered"]:
        out += ["| Item | Area | Received | Delivered | Turnaround | Active | Waiting | Reopens |",
                "| --- | --- | --- | --- | ---: | ---: | ---: | ---: |"]
        for d in qd["delivered"]:
            out.append(f"| {_cell(d['title'])} | {_cell(d['area'])} | {_day(d['received'])} | {_day(d['delivered'])} "
                       f"| {_days(d['turnaround_days'])} | {_days(d['active_days'])} | {_days(d['waiting_days'])} | {d['reopens']} |")
    else:
        out.append("None.")
    if qd["longest"]:
        out += ["", "## Longest turnaround", ""]
        out += [f"- {_clean(d['title'])}: {_days(d['turnaround_days'])}" for d in qd["longest"]]
    out += ["", "## Decisions", ""]
    if qd["decisions"]:
        for d in qd["decisions"]:
            extra = f" (review {_day(d['park_until'])})" if d["kind"] == "parked" and d["park_until"] else ""
            why = f": {_clean(d['reason'])}" if d["reason"] else ""
            out.append(f"- {_day(d['date'])}, {_clean(d['title'])}: {d['kind']}{extra}{why}")
    else:
        out.append("No items were parked, dropped or reopened.")
    label = "Open now" if qd["in_progress"] else "Carried into next quarter"
    counts = ", ".join(f"{n} {LABEL[k].lower()}" for k, n in qd["carry_counts"].items())
    out += ["", f"## {label} ({len(qd['carry_over'])}{': ' + counts if counts else ''})", ""]
    if qd["carry_over"]:
        for c in qd["carry_over"]:
            out.append(f"- {_clean(c['title'])} ({LABEL[c['status']]}, {_clean(c['area'])}, received {_day(c['received'])}, {c['age_days']} days old)")
    else:
        out.append("None.")
    return "\n".join(out).rstrip() + "\n"
