"""0.5.2: the Today list (/api/today) for widgets."""
from datetime import date, timedelta

import pytest

from test_api import client, new  # noqa: F401  (fixture)


@pytest.fixture
def on(monkeypatch):
    """Pretend today is a given date."""
    from taskmaster import db

    def set_day(d):
        monkeypatch.setattr(db, "today", lambda: d)
    return set_day


def titles(client):
    return [i["title"] for i in client.get("/api/today").json()["items"]]


def test_order_overdue_due_follow_up_top_then_inbox(client, on):
    on(date(2027, 3, 3))  # a Wednesday
    new(client, title="Triage me")
    top2 = new(client, title="Second in ranking", status="active")
    top1 = new(client, title="First in ranking", status="active")
    client.post(f"/api/items/{top1['id']}/move", json={"after_id": top2["id"]})
    new(client, title="Due today", status="active", due="2027-03-03")
    new(client, title="Overdue", status="active", due="2027-03-01")
    new(client, title="Due later", status="active", due="2027-03-20")
    r = client.get("/api/today").json()
    whys = [i["why"] for i in r["items"]]
    assert titles(client)[:2] == ["Overdue", "Due today"]
    assert whys[:2] == ["overdue", "due_today"] and whys[-1] == "triage"
    tops = [i["title"] for i in r["items"] if i["why"] == "top"]
    assert tops.index("First in ranking") < tops.index("Second in ranking")
    assert r["items"][0]["ref"].startswith("TM-") and r["items"][0]["path"].startswith("#/item/")
    assert r["off_areas"] == [] and r["total"] == 6
    assert len(client.get("/api/today?limit=2").json()["items"]) == 2


def test_work_areas_drop_out_on_weekends_holidays_and_days_off(client, on):
    client.put("/api/settings", json={"workdays": {"areas": ["Work"], "holidays": "us",
                                                   "extra": ["2027-03-12"]}})
    new(client, title="Work thing", status="active")
    new(client, title="Home thing", area="Home", status="active")
    for day, off in [
        (date(2027, 3, 10), False),  # Wednesday
        (date(2027, 3, 13), True),   # Saturday
        (date(2027, 7, 5), True),    # Independence Day, observed (the 4th is a Sunday)
        (date(2027, 11, 25), True),  # Thanksgiving
        (date(2027, 3, 12), True),   # an extra day off from Settings
    ]:
        on(day)
        r = client.get("/api/today").json()
        assert (r["off_areas"] == ["Work"]) is off, day
        assert ("Work thing" in titles(client)) is not off, day
        assert "Home thing" in titles(client)


def test_areas_without_working_days_always_show(client, on):
    on(date(2027, 3, 13))  # Saturday, but no area counts working days
    new(client, title="Work thing", status="active")
    assert titles(client) == ["Work thing"]


def test_parked_shows_on_its_review_date(client, on):
    on(date(2027, 3, 3))
    p = new(client, title="Parked", status="active")
    client.post(f"/api/items/{p['id']}/status",
                json={"status": "parked", "reason": "later", "park_until": "2027-03-05"})
    assert "Parked" not in titles(client)
    on(date(2027, 3, 5))
    assert client.get("/api/today").json()["items"][-1]["why"] == "review_date"


def test_widget_script_is_served_with_this_copys_address(client):
    r = client.get("/widget/today.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert 'const DEFAULT_URL = "http://testserver";' in r.text and "127.0.0.1:8000" not in r.text
    assert "/api/today" in r.text
