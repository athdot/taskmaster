"""HTTP API and the single-page UI."""

import asyncio
import json
import os
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, Depends, FastAPI, Header, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, assist, db, export_md, handover, items, quarter, review, stats, sync, workdays

STATIC = Path(__file__).parent / "static"
WIDGETS = Path(__file__).parent / "widgets"


@asynccontextmanager
async def lifespan(app):
    conn = db.connect()
    db.init(conn)
    conn.close()
    # Lets scripts/autostart.py stop this process on Windows (macOS and Linux use their service manager).
    pidfile = os.environ.get("TASKMASTER_PIDFILE")
    if pidfile:
        Path(pidfile).parent.mkdir(parents=True, exist_ok=True)
        Path(pidfile).write_text(str(os.getpid()))
    tasks = [asyncio.create_task(_daily_backup())]
    if sync.SYNC_URL:
        tasks.append(asyncio.create_task(_sync_loop()))
    yield
    for t in tasks:
        t.cancel()


def _push():
    conn = db.connect()
    try:
        return sync.push_once(conn)
    except Exception as e:  # receiver unreachable: try again later
        sync.record_error(conn, str(e), update_required=isinstance(e, sync.UpgradeRequired))
        raise
    finally:
        conn.close()


async def _sync_loop():
    await asyncio.sleep(5)
    while True:
        try:
            sent = await asyncio.to_thread(_push)
            if sent["events"] or sent["deleted"]:
                sync.log.warning("sync: sent %s", sent)
        except Exception as e:
            sync.log.warning("sync: %s", e)
        await asyncio.sleep(sync.SYNC_EVERY)


async def _daily_backup():
    while True:
        conn = db.connect()
        try:
            db.backup(conn)
        finally:
            conn.close()
        await asyncio.sleep(3 * 3600)


app = FastAPI(title="Taskmaster", lifespan=lifespan)


def get_conn():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


Conn = Depends(get_conn)


@app.exception_handler(items.Invalid)
async def invalid(_, exc):
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.exception_handler(sync.Unauthorized)
async def unauthorized(_, exc):
    return JSONResponse({"detail": str(exc)}, status_code=401)


@app.exception_handler(sync.UpgradeRequired)
async def upgrade_required(_, exc):
    return JSONResponse({"detail": str(exc)}, status_code=426)


@app.exception_handler(sync.NotConfigured)
async def not_configured(_, exc):
    return JSONResponse({"detail": str(exc)}, status_code=503)


@app.exception_handler(KeyError)
async def missing(_, exc):
    return JSONResponse({"detail": f"not found: {exc}"}, status_code=404)


# Config ------------------------------------------------------------------------------------

@app.get("/api/settings")
def get_settings(conn: sqlite3.Connection = Conn):
    return {**db.settings(conn), "statuses": items.STATUSES, "sources": items.SOURCES,
            "sizes": items.SIZES, "today": db.today().isoformat(),
            "sync_share": sync.share(conn), "sends": bool(sync.SYNC_URL),
            "handover_targets": handover.targets(conn) if sync.receives() else [],
            "area_owner": handover.area_owners(conn) if sync.receives() else {},
            "projects": items.projects(conn), "holiday_presets": workdays.PRESETS}


@app.put("/api/settings")
def put_settings(data: dict = Body(...), conn: sqlite3.Connection = Conn):
    if "areas" in data:
        areas = [a.strip() for a in data["areas"] if a and a.strip()]
        if not areas:
            raise items.Invalid("keep at least one area")
        db.set_meta(conn, "areas", list(dict.fromkeys(areas)))
    if "nudge" in data:
        nudge = {k: int(v) for k, v in data["nudge"].items() if k in db.DEFAULT_NUDGE and int(v) > 0}
        db.set_meta(conn, "nudge", nudge)
    if "workdays" in data:
        db.set_meta(conn, "workdays", workdays.check(data["workdays"], db.settings(conn)["areas"]))
    if isinstance(data.get("project_colors"), dict):
        items.set_project_colors(conn, data["project_colors"])
    if "ref_prefix" in data:
        try:
            db.set_ref_prefix(conn, data["ref_prefix"])
        except ValueError as e:
            raise items.Invalid(str(e))
    if "hide_synced" in data:
        db.set_meta(conn, "hide_synced", bool(data["hide_synced"]))
    if isinstance(data.get("area_owner"), dict) and sync.receives():
        handover.set_area_owners(conn, data["area_owner"])
    if isinstance(data.get("sync_share"), dict):
        sync.set_share(conn, data["sync_share"])
    conn.commit()
    return get_settings(conn)


# Items -------------------------------------------------------------------------------------

@app.get("/api/board")
def board(area: str | None = None, conn: sqlite3.Connection = Conn):
    return items.board(conn, area)


@app.get("/api/today")
def today(limit: int = Query(12, ge=1, le=40), conn: sqlite3.Connection = Conn):
    """What matters most today (for widgets): see items.today_list."""
    return items.today_list(conn, limit)


@app.get("/widget/today.js")
def widget_today(request: Request):
    """The Scriptable Home Screen widget, with this copy's address filled in. Served from the
    app so the copy pasted on a phone always matches this version."""
    code = (WIDGETS / "taskmaster-today.js").read_text(encoding="utf-8")
    base = str(request.base_url).rstrip("/")
    code = code.replace('const DEFAULT_URL = "http://127.0.0.1:8000";',
                        f"const DEFAULT_URL = {json.dumps(base)};", 1)
    return PlainTextResponse(code, headers={"Cache-Control": "no-cache"})


@app.get("/api/items")
def list_items(status: str | None = None, area: str | None = None, q: str | None = None,
               project: str | None = None, conn: sqlite3.Connection = Conn):
    return items.listing(conn, status=status, area=area, q=q, project=project)


@app.post("/api/items", status_code=201)
def create_item(data: dict = Body(...), conn: sqlite3.Connection = Conn):
    # Without an explicit choice (handover_to: "" = this copy), the area's owner decides.
    target = data.get("handover_to")
    if target is None and sync.receives():
        target = handover.owner_for(conn, data.get("area"))
    if target:
        return handover.create_for(conn, str(target), data)
    return items.create(conn, data)


@app.post("/api/items/{item_id}/remote_actions", status_code=201)
def queue_remote_action(item_id: str, data: dict = Body(...), conn: sqlite3.Connection = Conn):
    """A milestone or journal entry for an item synced from another copy, applied there."""
    return handover.queue_action(conn, item_id, data)


@app.delete("/api/remote_actions/{action_id}", status_code=204)
def cancel_remote_action(action_id: int, conn: sqlite3.Connection = Conn):
    handover.cancel_action(conn, action_id)


@app.get("/api/items/{item_id}")
def get_item(item_id: str, conn: sqlite3.Connection = Conn):
    item_id = items.resolve(conn, item_id)  # an id or a key (TM-12)
    item = items.get(conn, item_id)
    row = items.decorate(conn, [items.get(conn, item_id, full=False)])[0]
    return {**item, **{k: row[k] for k in ("position", "idle_days", "stale", "nudge_after", "workdays")},
            "metrics": stats.item_metrics(item, sorted(item["events"], key=lambda e: (e["at"], e["id"])),
                                          workdays.Calendar.load(conn))}


@app.patch("/api/items/{item_id}")
def patch_item(item_id: str, data: dict = Body(...), conn: sqlite3.Connection = Conn):
    return items.update(conn, item_id, data)


@app.delete("/api/items/{item_id}", status_code=204)
def delete_item(item_id: str, conn: sqlite3.Connection = Conn):
    items.delete(conn, item_id)


@app.post("/api/items/{item_id}/status")
def status(item_id: str, data: dict = Body(...), conn: sqlite3.Connection = Conn):
    return items.set_status(conn, item_id, data)


@app.post("/api/items/{item_id}/notes")
def note(item_id: str, data: dict = Body(...), conn: sqlite3.Connection = Conn):
    return items.add_note(conn, item_id, data.get("text", ""))


@app.post("/api/items/{item_id}/milestones")
def milestone(item_id: str, data: dict = Body(...), conn: sqlite3.Connection = Conn):
    return items.add_milestone(conn, item_id, data)


@app.patch("/api/items/{item_id}/events/{event_id}")
def edit_event(item_id: str, event_id: int, data: dict = Body(...), conn: sqlite3.Connection = Conn):
    return items.edit_event(conn, item_id, event_id, data)


@app.delete("/api/items/{item_id}/events/{event_id}")
def delete_event(item_id: str, event_id: int, conn: sqlite3.Connection = Conn):
    return items.delete_event(conn, item_id, event_id)


@app.put("/api/items/{item_id}/notepad")
def notepad(item_id: str, data: dict = Body(...), conn: sqlite3.Connection = Conn):
    return items.set_notepad(conn, item_id, data.get("text", ""))


@app.post("/api/items/{item_id}/move")
def move(item_id: str, data: dict = Body(...), conn: sqlite3.Connection = Conn):
    return items.move(conn, item_id, data)


@app.post("/api/items/{item_id}/rank-reason")
def rank_reason(item_id: str, data: dict = Body(...), conn: sqlite3.Connection = Conn):
    items.rank_reason(conn, item_id, data.get("reason", ""))
    return {"ok": True}


@app.post("/api/items/{item_id}/checklist")
def add_check(item_id: str, data: dict = Body(...), conn: sqlite3.Connection = Conn):
    return items.add_check(conn, item_id, data.get("text", ""))


@app.patch("/api/items/{item_id}/checklist/{check_id}")
def toggle_check(item_id: str, check_id: int, data: dict = Body(...), conn: sqlite3.Connection = Conn):
    return items.toggle_check(conn, item_id, check_id, bool(data.get("done")))


@app.delete("/api/items/{item_id}/checklist/{check_id}")
def delete_check(item_id: str, check_id: int, conn: sqlite3.Connection = Conn):
    return items.delete_check(conn, item_id, check_id)


# Assistant (MCP server) -----------------------------------------------------------------------

@app.get("/api/assist/context")
def assist_context(conn: sqlite3.Connection = Conn):
    return assist.context(conn)


@app.get("/api/assist/find")
def assist_find(q: str = "", status: str | None = None, area: str | None = None,
                project: str | None = None, limit: int = 25, conn: sqlite3.Connection = Conn):
    return assist.find(conn, q, status, area, project, limit)


@app.get("/api/assist/item/{key}")
def assist_item(key: str, conn: sqlite3.Connection = Conn):
    return assist.item(conn, key)


@app.post("/api/assist/preview")
def assist_preview(data: dict = Body(...), conn: sqlite3.Connection = Conn):
    return assist.run(conn, data.get("changes"), apply=False)


@app.post("/api/assist/apply")
def assist_apply(data: dict = Body(...), conn: sqlite3.Connection = Conn):
    return assist.run(conn, data.get("changes"), apply=True)


# Review, report, stats ---------------------------------------------------------------------

@app.get("/api/review")
def get_review(area: str | None = None, conn: sqlite3.Connection = Conn):
    return review.review(conn, area)


@app.post("/api/review/done")
def review_done(conn: sqlite3.Connection = Conn):
    return {"last_review_at": review.mark_reviewed(conn)}


@app.get("/api/report")
def get_report(area: str | None = None, since: str | None = None, conn: sqlite3.Connection = Conn):
    return review.report(conn, area=area, since=since)


@app.get("/api/report.md")
def get_report_md(area: str | None = None, since: str | None = None, conn: sqlite3.Connection = Conn):
    r = review.report(conn, area=area, since=since)
    return _markdown(export_md.report_md(r), f"status-update-{_slug(area)}-{db.today().isoformat()}.md")


@app.get("/api/quarter")
def get_quarter(area: str | None = None, year: int | None = Query(None), q: int | None = Query(None),
                conn: sqlite3.Connection = Conn):
    return quarter.quarter(conn, area=area, year=year, q=q)


@app.get("/api/quarter.md")
def get_quarter_md(area: str | None = None, year: int | None = Query(None), q: int | None = Query(None),
                   conn: sqlite3.Connection = Conn):
    qd = quarter.quarter(conn, area=area, year=year, q=q)
    return _markdown(export_md.quarter_md(qd), f"quarter-{qd['year']}-q{qd['quarter']}-{_slug(area)}.md")


def _slug(area):
    return "".join(c if c.isalnum() else "-" for c in (area or "all").lower()).strip("-") or "all"


def _markdown(text, filename):
    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.post("/api/report/done")
def report_done(area: str | None = None, conn: sqlite3.Connection = Conn):
    return {"last_report_at": review.mark_reported(conn, area)}


@app.get("/api/stats")
def get_stats(area: str | None = None, days: int = Query(90, ge=7, le=3650),
              conn: sqlite3.Connection = Conn):
    return stats.compute(conn, area=area, days=days)


# Sync -------------------------------------------------------------------------------------
# /api/sync/* is the receiving end (directly or behind a proxy): token required, bare data only.

@app.get("/api/sync/status")
def sync_status(origin: str = Query(..., pattern=r"^[a-z0-9_-]{1,32}$"),
                authorization: str | None = Header(None), conn: sqlite3.Connection = Conn):
    sync.check_token(authorization)
    sync.contact(conn, origin)
    return sync.status(conn, origin)


@app.post("/api/sync/push")
def sync_push(request: Request, data: dict = Body(...), authorization: str | None = Header(None),
              x_forwarded_for: str | None = Header(None), conn: sqlite3.Connection = Conn):
    sync.check_token(authorization)
    ip = (x_forwarded_for or "").split(",")[0].strip() or (request.client.host if request.client else "")
    return sync.receive(conn, data, sender_ip=ip)


@app.get("/api/sync/handover")
def sync_handover(origin: str = Query(..., pattern=r"^[a-z0-9_-]{1,32}$"),
                  authorization: str | None = Header(None), conn: sqlite3.Connection = Conn):
    """Items and changes entered here for the sending copy `origin`, for it to collect."""
    sync.check_token(authorization)
    sync.contact(conn, origin, protocol=handover.PROTOCOL_NEEDED)  # only 0.3.0+ senders ask
    return handover.pending(conn, origin)


@app.post("/api/sync/handover/ack")
def sync_handover_ack(data: dict = Body(...), authorization: str | None = Header(None),
                      conn: sqlite3.Connection = Conn):
    sync.check_token(authorization)
    origin = data.get("origin")
    if not isinstance(origin, str) or not origin:
        raise items.Invalid("origin is required")
    return handover.acknowledge(conn, origin, data)


# This copy's own sync state, for the Settings page (a proxy in front of /api/sync should not expose it).
@app.get("/api/outbox")
def outbox(conn: sqlite3.Connection = Conn):
    return sync.outbox(conn)


@app.post("/api/outbox/run")
async def outbox_run():
    try:
        return {"sent": await asyncio.to_thread(_push)}
    except (sync.NotConfigured, items.Invalid):
        raise
    except Exception as e:
        return JSONResponse({"detail": str(e)}, status_code=502)


@app.get("/api/export")
def export(conn: sqlite3.Connection = Conn):
    """Everything, as JSON: a backup you can read."""
    return {
        "instance": db.INSTANCE,
        "exported_at": db.now(),
        "items": [dict(r) for r in conn.execute("SELECT * FROM items")],
        "events": [dict(r) for r in conn.execute("SELECT * FROM events")],
        "checklist": [dict(r) for r in conn.execute("SELECT * FROM checklist")],
        "meta": [dict(r) for r in conn.execute("SELECT * FROM meta")],
    }


@app.get("/api/health")
def health(conn: sqlite3.Connection = Conn):
    conn.execute("SELECT 1")
    return {"ok": True, "instance": db.INSTANCE, "version": __version__}


# UI ----------------------------------------------------------------------------------------

@app.middleware("http")
async def revalidate_static(request: Request, call_next):
    """Browsers must check for a new app.js/style.css after an update (a 304 when unchanged)."""
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

