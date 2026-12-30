"""Past work: backdated came-in dates and milestones."""
from datetime import timedelta

from test_api import client, new  # noqa: F401  (fixture)


def ago(n):
    from taskmaster import db
    return (db.today() - timedelta(days=n)).isoformat()


def test_log_finished_work_counts_in_stats(client):
    a = new(client, came_in=ago(30), status="active", history=[
        {"at": ago(25), "status": "waiting", "waiting_on": "Dana"},
        {"at": ago(20), "status": "active"},
        {"at": ago(18), "status": "delivered"},
        {"at": ago(10), "status": "active", "reason": "numbers off"},
        {"at": ago(9), "status": "delivered"},
        {"at": ago(9), "status": "note", "reason": "fixed the join"},
    ])
    assert a["status"] == "delivered" and a["rank"] is None
    assert a["reopen_count"] == 1
    assert a["created_at"] < a["first_delivered_at"] < a["delivered_at"] == a["closed_at"]
    types = [e["type"] for e in reversed(a["events"])]
    assert types == ["created", "status", "status", "status", "reopened", "status", "note"]
    full = client.get(f"/api/items/{a['id']}").json()
    m = full["metrics"]
    assert round(m["turnaround_days"]) == 12 and round(m["waiting_days"]) == 5 and round(m["on_me_days"]) == 7
    s = client.get("/api/stats?days=90").json()
    assert s["summary"]["n"] == 1 and s["summary"]["reopened"] == 1
    assert client.get("/api/stats?days=7").json()["summary"]["n"] == 0  # delivered 18 days ago


def test_load_at_intake_is_counted_as_it_was_then(client):
    new(client, title="old one", came_in=ago(60), history=[{"at": ago(50), "status": "dropped", "reason": "no"}])
    new(client, title="open since 40 days", came_in=ago(40))
    b = new(client, title="past", came_in=ago(45))
    assert b["load_at_intake"] == 0  # "old one" was dropped 50 days ago
    d = new(client, title="mid", came_in=ago(55))
    assert d["load_at_intake"] == 1  # "old one" was open 55 days ago
    c = new(client, title="later", came_in=ago(30))
    assert c["load_at_intake"] == 3  # mid, past, open since 40


def test_bad_history_is_refused_and_nothing_saved(client):
    before = len(client.get("/api/items").json())
    for history, msg in [
        ([{"at": ago(5), "status": "active"}], "already"),          # starts active
        ([{"at": ago(40), "status": "delivered"}], "before"),       # before it came in
        ([{"at": ago(-3), "status": "delivered"}], "future"),
        ([{"at": ago(5), "status": "waiting"}], "specify who"),
        ([{"at": ago(5), "status": "parked", "reason": "later"}], "review date"),
        ([{"at": ago(5), "status": "bogus"}], "one of"),
    ]:
        r = client.post("/api/items", json={"title": "x", "area": "Work", "status": "active",
                                            "came_in": ago(30), "history": history})
        assert r.status_code == 400 and msg in r.json()["detail"], (history, r.text)
    assert len(client.get("/api/items").json()) == before


def test_past_milestone_on_existing_item_and_moving_came_in(client):
    a = new(client, status="active")
    r = client.post(f"/api/items/{a['id']}/milestones", json={"at": ago(3), "status": "delivered"})
    assert r.status_code == 400  # before it came in (today)
    a = client.patch(f"/api/items/{a['id']}", json={"came_in": ago(10)}).json()
    assert a["created_at"].startswith(ago(10)[:4]) and a["events"][-1]["type"] == "created"
    assert a["events"][-1]["at"] == a["created_at"]
    a = client.post(f"/api/items/{a['id']}/milestones",
                    json={"at": ago(4), "status": "waiting", "waiting_on": "Lee"}).json()
    # Its latest milestone is still "came in active", so... the hand-off 4 days ago is now current.
    assert a["status"] == "waiting" and a["waiting_on"] == "Lee" and a["rank"] is not None
    a = client.post(f"/api/items/{a['id']}/milestones", json={"at": ago(2), "status": "delivered"}).json()
    assert a["status"] == "delivered" and a["first_delivered_at"]
    # Moving came-in after a milestone is refused.
    r = client.patch(f"/api/items/{a['id']}", json={"came_in": ago(3)})
    assert r.status_code == 400
    # Live changes still work afterwards: reopen it now.
    a = client.post(f"/api/items/{a['id']}/status", json={"status": "active"}).json()
    assert a["reopen_count"] == 1 and a["events"][0]["type"] == "reopened"


def test_no_due_date_is_fine(client):
    a = new(client)
    assert a["due"] is None
    assert client.get("/api/board").json()["due_soon"] == []
