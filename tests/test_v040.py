"""0.4.0: edited milestones (and their sync), working days, projects, decision log, parked board."""
from datetime import date, datetime, timedelta

from test_api import client, new  # noqa: F401  (fixture)
from test_handover import _personal
from test_sync import env  # noqa: F401  (fixture)


def ago(n):
    from taskmaster import db
    return (db.today() - timedelta(days=n)).isoformat()


def _status_events(item):
    return [(e["type"], e["from_status"], e["to_status"]) for e in reversed(item["events"]) if e["to_status"]]


def test_edit_and_delete_a_past_milestone(client):
    a = new(client, came_in=ago(20), status="active", history=[
        {"at": ago(15), "status": "waiting", "waiting_on": "Dana"},
        {"at": ago(10), "status": "active"},
        {"at": ago(5), "status": "delivered"},
    ])
    ev = {e["to_status"]: e for e in a["events"] if e["type"] != "created"}
    # Logged the hand-off on the wrong day and to the wrong person.
    r = client.patch(f"/api/items/{a['id']}/events/{ev['waiting']['id']}",
                     json={"at": ago(12), "waiting_on": "Lee", "reason": "needs the data"})
    assert r.status_code == 200, r.text
    a = r.json()
    w = next(e for e in a["events"] if e["to_status"] == "waiting")
    assert w["meta"]["waiting_on"] == "Lee" and w["detail"] == "needs the data" and w["meta"]["edited"]
    m = client.get(f"/api/items/{a['id']}").json()["metrics"]
    assert round(m["waiting_days"]) == 2  # 12 days ago to 10 days ago

    # A delivery dated before the item came in makes no sense: refused, nothing saved.
    bad = client.patch(f"/api/items/{a['id']}/events/{next(e['id'] for e in a['events'] if e['to_status'] == 'delivered')}",
                       json={"at": ago(25)})  # before it was received
    assert bad.status_code == 400
    assert client.get(f"/api/items/{a['id']}").json()["status"] == "delivered"

    # Change the type: it was parked, not delivered.
    d = next(e for e in a["events"] if e["to_status"] == "delivered")
    a = client.patch(f"/api/items/{a['id']}/events/{d['id']}",
                     json={"status": "parked", "reason": "on hold", "park_until": ago(-10)}).json()
    assert a["status"] == "parked" and a["first_delivered_at"] is None and a["park_reason"] == "on hold"

    # Remove the hand-off entirely: the history becomes active -> active, which is refused...
    w = next(e for e in a["events"] if e["to_status"] == "waiting")
    assert client.delete(f"/api/items/{a['id']}/events/{w['id']}").status_code == 400
    # ...but removing the resume as well first works.
    res = next(e for e in a["events"] if e["to_status"] == "active" and e["type"] != "created")
    a = client.delete(f"/api/items/{a['id']}/events/{res['id']}").json()
    assert _status_events(a) == [("created", None, "active"), ("status", "active", "waiting"),
                                 ("status", "waiting", "parked")]
    # The received event and edits can't be changed here.
    created = next(e for e in a["events"] if e["type"] == "created")
    assert client.patch(f"/api/items/{a['id']}/events/{created['id']}", json={"reason": "x"}).status_code == 400


def test_edited_milestones_reach_the_receiving_copy(env):
    items, sync, work = env["items"], env["sync"], env["work"]
    it = work(items.create, {"title": "Report", "area": "Work", "status": "active", "came_in": ago(10),
                             "history": [{"at": ago(8), "status": "waiting", "waiting_on": "Dana"},
                                         {"at": ago(4), "status": "delivered"}]})
    work(sync.push_once)
    got = _personal(env, "GET", f"/api/items/{it['id']}")
    assert _status_events(got)[-1] == ("status", "waiting", "delivered")

    full = work(items.get, it["id"])
    d = next(e for e in full["events"] if e["to_status"] == "delivered")
    work(items.edit_event, it["id"], d["id"], {"status": "active"})  # it was a resume, not a delivery
    work(items.add_milestone, it["id"], {"at": ago(2), "status": "delivered"})
    work(sync.push_once)
    got = _personal(env, "GET", f"/api/items/{it['id']}")
    assert _status_events(got) == [("created", None, "active"), ("status", "active", "waiting"),
                                   ("status", "waiting", "active"), ("status", "active", "delivered")]
    assert got["status"] == "delivered" and got["first_delivered_at"][:10] >= ago(3)

    # A removed milestone disappears there too (even though nothing else changed).
    full = work(items.get, it["id"])
    last = next(e for e in full["events"] if e["to_status"] == "delivered")
    work(items.delete_event, it["id"], last["id"])
    work(sync.push_once)
    got = _personal(env, "GET", f"/api/items/{it['id']}")
    assert got["status"] == "active" and _status_events(got)[-1] == ("status", "waiting", "active")
    assert work(sync.push_once)["events"] == 0  # nothing left to send


def test_edits_wait_for_an_old_receiver_to_update(env, monkeypatch):
    items, sync, work = env["items"], env["sync"], env["work"]
    it = work(items.create, {"title": "a", "area": "Work", "status": "active", "came_in": ago(5),
                             "history": [{"at": ago(3), "status": "delivered"}]})
    work(sync.push_once)
    real_status = sync.status

    def v030(conn, origin):  # a 0.3 receiver: protocol 2, no deleted-events cursor
        s = real_status(conn, origin)
        s.pop("last_deleted_event_id")
        return {**s, "protocol": 2, "version": "0.3.3"}
    monkeypatch.setattr(sync, "status", v030)
    d = next(e for e in work(items.get, it["id"])["events"] if e["to_status"] == "delivered")
    work(items.edit_event, it["id"], d["id"], {"at": ago(2)})
    try:
        work(sync.push_once)
        raise AssertionError("expected UpgradeRequired")
    except sync.UpgradeRequired as e:
        assert "receiving copy" in str(e)
    monkeypatch.setattr(sync, "status", real_status)
    work(sync.push_once)
    got = _personal(env, "GET", f"/api/items/{it['id']}")
    assert len([e for e in got["events"] if e["to_status"] == "delivered"]) == 1


def test_working_days_skip_weekends_and_holidays():
    from taskmaster import db
    from taskmaster.workdays import Calendar, us_federal
    cal = Calendar({"areas": ["Work"], "holidays": "us", "extra": []})
    tz = db.TZ
    fri = datetime(2026, 12, 4, 12, tzinfo=tz)     # Friday noon
    mon = datetime(2026, 12, 7, 12, tzinfo=tz)     # Monday noon
    assert cal.seconds(fri, mon, "Work") / 86400 == 1.0
    assert cal.seconds(fri, mon, "Home") / 86400 == 3.0
    assert cal.days_between(date(2026, 12, 4), date(2026, 12, 7), "Work") == 1
    assert date(2026, 11, 26) in us_federal(2026) and date(2026, 12, 25) in us_federal(2026)
    assert date(2026, 7, 3) in us_federal(2026)  # July 4 2026 is a Saturday
    wed, fri2 = datetime(2026, 11, 25, 12, tzinfo=tz), datetime(2026, 11, 27, 12, tzinfo=tz)
    assert cal.seconds(wed, fri2, "Work") / 86400 == 1.0  # Thanksgiving skipped
    extra = Calendar({"areas": ["Work"], "holidays": "", "extra": ["2026-11-27"]})
    assert extra.seconds(wed, fri2, "Work") / 86400 == 1.5


def test_working_days_setting_changes_the_stats(client):
    a = new(client, came_in=ago(14), status="active", history=[{"at": ago(0), "status": "delivered"}])
    cal_days = client.get(f"/api/items/{a['id']}").json()["metrics"]["turnaround_days"]
    r = client.put("/api/settings", json={"workdays": {"areas": ["Work", "Nope"], "holidays": "us"}})
    assert r.status_code == 200 and r.json()["workdays"]["areas"] == ["Work"]
    work_days = client.get(f"/api/items/{a['id']}").json()["metrics"]["turnaround_days"]
    assert work_days < cal_days - 3  # two weekends left out
    assert client.put("/api/settings", json={"workdays": {"holidays": "mars"}}).status_code == 400


def test_projects_colors_and_grouping(client):
    new(client, title="a", project="  Falcon   launch ")
    new(client, title="b", project="Falcon launch")
    new(client, title="c", project="Budget")
    s = client.get("/api/settings").json()
    p = {x["name"]: x for x in s["projects"]}
    assert set(p) == {"Falcon launch", "Budget"} and p["Falcon launch"]["items"] == 2
    # Order of first use, starting with colors no area uses (5 default areas: slots 0-4).
    assert p["Falcon launch"]["color"] == 5 and p["Budget"]["color"] == 6
    client.put("/api/settings", json={"project_colors": {"Budget": 5}})
    assert {x["name"]: x["color"] for x in client.get("/api/settings").json()["projects"]}["Budget"] == 5
    assert len(client.get("/api/items?q=Falcon").json()) == 2


def test_project_syncs_only_with_titles(env):
    items, sync, work = env["items"], env["sync"], env["work"]
    it = work(items.create, {"title": "x", "area": "Work", "project": "Falcon"})
    work(sync.push_once)
    assert _personal(env, "GET", f"/api/items/{it['id']}")["project"] == ""
    work(sync.set_share, {"titles": True, "details": False})
    work(sync.push_once)
    assert _personal(env, "GET", f"/api/items/{it['id']}")["project"] == "Falcon"


def test_decision_log_lists_every_milestone(client):
    a = new(client, title="DTS", came_in=ago(40), status="active", project="Chat", history=[
        {"at": ago(30), "status": "waiting", "waiting_on": "Dana"},
        {"at": ago(25), "status": "active"},
        {"at": ago(20), "status": "waiting", "waiting_on": "Lee"},
        {"at": ago(10), "status": "active"},
        {"at": ago(5), "status": "parked", "reason": "on hold", "park_until": ago(-30)},
    ])
    r = client.get(f"/api/report?since={ago(35)}").json()
    log = {x["id"]: x for x in r["log"]}[a["id"]]
    assert [e["kind"] for e in log["entries"]] == ["handed_off", "resumed", "handed_off", "resumed", "parked"]
    assert log["entries"][2]["waiting_on"] == "Lee" and log["project"] == "Chat"
    md = client.get(f"/api/report.md?since={ago(35)}").text
    assert "## Decision log" in md and "### Chat" in md and "Handed off to Lee" in md


def test_parked_items_are_on_the_board(client):
    new(client, title="p", status="active", came_in=ago(3),
        history=[{"at": ago(1), "status": "parked", "reason": "later", "park_until": ago(-5)}])
    b = client.get("/api/board").json()
    assert [x["title"] for x in b["parked"]] == ["p"]


def test_now_page_carries_the_weekly_review(client):
    from taskmaster import db
    a = new(client, title="untriaged")
    b = new(client, title="due soon", status="active", due=ago(-3))
    c = new(client, title="fine", status="active")
    d = new(client, title="back", status="active", came_in=ago(3),
            history=[{"at": ago(2), "status": "parked", "reason": "later", "park_until": ago(0)}])
    e = new(client, title="done", status="active", came_in=ago(3), history=[{"at": ago(1), "status": "delivered"}])
    bd = client.get("/api/board").json()
    why = {i["title"]: i["attention"] for k in ("active", "waiting", "inbox", "parked") for i in bd[k]}
    assert why == {"untriaged": ["triage"], "due soon": ["due"], "fine": [], "back": ["review_date"]}
    assert bd["needs_decision"] == 3 and [i["title"] for i in bd["delivered_since_review"]] == ["done"]
    client.post("/api/review/done")
    bd = client.get("/api/board").json()
    assert bd["last_review_at"] and bd["delivered_since_review"] == []


def test_card_note_skips_entries_without_text(env):
    items, sync, work = env["items"], env["sync"], env["work"]
    it = work(items.create, {"title": "x", "area": "Work", "note": "private detail"})
    work(sync.push_once)  # journal text not shared: the note arrives empty
    rows = _personal(env, "GET", "/api/items")
    assert next(r for r in rows if r["id"] == it["id"])["last_note"] is None
