"""Markdown versions of the status report and the quarterly review (for sharing, or for an LLM)."""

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


def log_entry(e: dict) -> str:
    """One decision-log entry as text, e.g. "Handed off to Dana: waiting for the data"."""
    k = e["kind"]
    if k == "handed_off":
        text = "Handed off" + (f" to {_clean(e['waiting_on'])}" if e.get("waiting_on") else "")
    elif k == "parked":
        text = "Parked" + (f" until {_day(e['park_until'])}" if e.get("park_until") else "")
    elif k == "priority":
        if e.get("from") and e.get("to"):
            text = f"Priority {'raised' if e['to'] < e['from'] else 'lowered'} (#{e['from']} → #{e['to']})"
        else:
            text = "Priority changed"
    else:
        text = LOG_LABEL[k]
    return text + (f": {_clean(e['reason'])}" if e.get("reason") else "")


LOG_LABEL = {"received": "Received", "started": "Started", "resumed": "Resumed", "delivered": "Delivered",
             "reopened": "Reopened", "dropped": "Dropped", "back_to_inbox": "Moved back to the inbox"}


def _log_md(log: list[dict], heading: str) -> list[str]:
    out = [f"## {heading}", ""]
    if not log:
        return out + ["No milestones in this period.", ""]
    grouped = any(it["project"] for it in log)
    current = None
    for it in log:
        if grouped and it["project"] != current:
            current = it["project"]
            out += [f"### {_clean(current) or 'No project'}", ""]
        out.append(f"- **{_clean(it['title'])}** ({LABEL[it['status']]})")
        out += [f"  - {_day(e['date'])}: {log_entry(e)}" for e in it["entries"]]
    return out + [""]


def _t(it) -> str:
    """An item's key and title, with its project in brackets."""
    return (f"{it['ref']} " if it.get("ref") else "") + _clean(it["title"]) + (f" [{_clean(it['project'])}]" if it.get("project") else "")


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
            lambda it: f"{_t(it)}{_who(it)}, delivered {_day(it['delivered_at'])}")
    section("In progress, in priority order", r["active"],
            lambda it: f"{_t(it)}{_who(it)}" + (f", due {_day(it['due'])}" if it["due"] else ""),
            numbered=True)
    section("Waiting on others", r["waiting"],
            lambda it: f"{_t(it)}{_who(it)}: waiting on {_clean(it['waiting_on'])}, "
                       f"{it.get('waiting_days', 0)} days")
    out.extend(_log_md(r["log"], "Decision log"))
    section("New requests", r["new"],
            lambda it: f"{_t(it)}{_who(it)}, {LABEL[it['status']].lower()}")
    if r["inbox"]:
        section("Not started yet", r["inbox"], lambda it: f"{_t(it)}{_who(it)}")
    if r["parked"]:
        section("Parked", r["parked"],
                lambda it: f"{_t(it)}: {_clean(it['park_reason'])}; review {_day(it['park_until'])}")
    return "\n".join(out).rstrip() + "\n"


def quarter_md(qd: dict) -> str:
    s, p = qd["summary"], qd["previous"]
    scope = qd["area"] or "All areas"
    end = date.fromisoformat(qd["end"])
    last = db.today() if qd["in_progress"] else date.fromordinal(end.toordinal() - 1)
    period = f"{_day(qd['start'])} to {_day(last.isoformat())}"
    out = [f"# Quarterly review, {qd['label']}: {scope}", "",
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
    table("By project", qd.get("by_project") or [], "Project")

    out += ["", f"## Delivered ({len(qd['delivered'])})", ""]
    if qd["delivered"]:
        out += ["| Item | Area | Received | Delivered | Turnaround | Active | Waiting | Reopens |",
                "| --- | --- | --- | --- | ---: | ---: | ---: | ---: |"]
        for d in qd["delivered"]:
            out.append(f"| {_cell(_t(d))} | {_cell(d['area'])} | {_day(d['received'])} | {_day(d['delivered'])} "
                       f"| {_days(d['turnaround_days'])} | {_days(d['active_days'])} | {_days(d['waiting_days'])} | {d['reopens']} |")
    else:
        out.append("None.")
    if qd["longest"]:
        out += ["", "## Longest turnaround", ""]
        out += [f"- {_t(d)}: {_days(d['turnaround_days'])}" for d in qd["longest"]]
    out += [""] + _log_md(qd["log"], "Decision log")
    label = "Open now" if qd["in_progress"] else "Carried into next quarter"
    counts = ", ".join(f"{n} {LABEL[k].lower()}" for k, n in qd["carry_counts"].items())
    out += ["", f"## {label} ({len(qd['carry_over'])}{': ' + counts if counts else ''})", ""]
    if qd["carry_over"]:
        for c in qd["carry_over"]:
            out.append(f"- {_t(c)} ({LABEL[c['status']]}, {_clean(c['area'])}, received {_day(c['received'])}, {c['age_days']} days old)")
    else:
        out.append("None.")
    return "\n".join(out).rstrip() + "\n"
