import importlib
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKMASTER_DB", str(tmp_path / "t.db"))
    from taskmaster import db
    importlib.reload(db)
    from taskmaster import app as app_mod, items, review, stats
    for m in (items, review, stats, app_mod):
        importlib.reload(m)
    with TestClient(app_mod.app) as c:
        yield c


def new(c, **kw):
    r = c.post("/api/items", json={"title": "Pull Q4 sales report", "area": "Work", **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_life_cycle_and_reopen(client):
    a = new(client, requester="Dana", source="verbal", size="M", note="asked at standup")
    assert a["status"] == "inbox" and a["load_at_intake"] == 0
    b = new(client, title="Second")
    assert b["load_at_intake"] == 1  # a was open when b came in

    r = client.post(f"/api/items/{a['id']}/status", json={"status": "waiting"})
    assert r.status_code == 400  # needs who
    a = client.post(f"/api/items/{a['id']}/status", json={"status": "active"}).json()
    assert a["rank"] is not None
    a = client.post(f"/api/items/{a['id']}/status", json={"status": "waiting", "waiting_on": "Dana"}).json()
    assert a["waiting_on"] == "Dana"
    a = client.post(f"/api/items/{a['id']}/status", json={"status": "delivered"}).json()
    assert a["first_delivered_at"] and a["rank"] is None
    a = client.post(f"/api/items/{a['id']}/status", json={"status": "active", "reason": "Dana found a bug"}).json()
    assert a["reopen_count"] == 1 and a["closed_at"] is None
    types = [e["type"] for e in a["events"]]
    assert types[0] == "reopened" and "note" in types and types[-1] == "created"


def test_parking_needs_reason_and_future_date(client):
    from taskmaster import db
    a = new(client)
    bad = client.post(f"/api/items/{a['id']}/status", json={"status": "parked", "reason": "x"})
    assert bad.status_code == 400
    past = client.post(f"/api/items/{a['id']}/status",
                       json={"status": "parked", "reason": "x", "park_until": db.today().isoformat()})
    assert past.status_code == 400
    later = (db.today() + timedelta(days=14)).isoformat()
    ok = client.post(f"/api/items/{a['id']}/status",
                     json={"status": "parked", "reason": "month-end close first", "park_until": later})
    assert ok.json()["park_until"] == later
    assert client.get("/api/review").json()["parked_later"][0]["id"] == a["id"]


def test_ranking_moves_and_records_reason(client):
    ids = []
    for t in "ABC":
        x = new(client, title=t, status="active")
        ids.append(x["id"])
    # Move C to the top.
    client.post(f"/api/items/{ids[2]}/move", json={"after_id": ids[0]})
    client.post(f"/api/items/{ids[2]}/rank-reason", json={"reason": "boss asked"})
    order = [r["title"] for r in client.get("/api/board").json()["active"]]
    assert order == ["C", "A", "B"]
    ev = client.get(f"/api/items/{ids[2]}").json()["events"][0]
    assert ev["type"] == "rank" and ev["detail"] == "boss asked" and ev["meta"] == {"from": 3, "to": 1}
    # Between A and B.
    client.post(f"/api/items/{ids[2]}/move", json={"before_id": ids[0], "after_id": ids[1]})
    assert [r["title"] for r in client.get("/api/board").json()["active"]] == ["A", "C", "B"]
    rep = client.get("/api/report?area=Work").json()
    assert len([d for d in rep["decisions"] if d["type"] == "rank"]) == 2


def test_stats_split_on_me_and_waiting(client, monkeypatch):
    from taskmaster import db
    clock = iter([
        "2026-12-01T15:00:00Z",  # created
        "2026-12-02T15:00:00Z",  # active
        "2026-12-03T15:00:00Z",  # waiting
        "2026-12-06T15:00:00Z",  # active again
        "2026-12-07T15:00:00Z",  # delivered
    ])
    monkeypatch.setattr(db, "now", lambda: next(clock))
    a = new(client, size="S")
    for s in ({"status": "active"}, {"status": "waiting", "waiting_on": "IT"},
              {"status": "active"}, {"status": "delivered"}):
        client.post(f"/api/items/{a['id']}/status", json=s)
    monkeypatch.setattr(db, "today", lambda: __import__("datetime").date(2026, 12, 20))
    s = client.get("/api/stats?area=Work").json()
    assert s["summary"]["n"] == 1
    assert s["summary"]["median_turnaround"] == 6.0
    assert s["summary"]["median_on_me"] == 3.0
    assert s["summary"]["median_waiting"] == 3.0
    assert s["share_waiting"] == 0.5
    assert s["by_load"][0]["n"] == 1


def test_checklist_and_notes_touch(client):
    a = new(client, checklist=["Invite list", "Menu"])
    a = client.get(f"/api/items/{a['id']}").json()
    assert [c["text"] for c in a["checklist"]] == ["Invite list", "Menu"]
    a = client.patch(f"/api/items/{a['id']}/checklist/{a['checklist'][0]['id']}", json={"done": True}).json()
    assert a["checklist"][0]["done"] == 1
    a = client.post(f"/api/items/{a['id']}/notes", json={"text": "committed part 1"}).json()
    assert a["events"][0]["detail"] == "committed part 1"


def test_settings_and_export(client):
    s = client.put("/api/settings", json={"areas": ["Work", "Study", "Dinner"]}).json()
    assert s["areas"] == ["Work", "Study", "Dinner"]
    new(client)
    assert len(client.get("/api/export").json()["items"]) == 1
