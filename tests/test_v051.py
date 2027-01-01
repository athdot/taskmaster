"""0.5.1: optional times on past dates (a date alone = 9:00 am local), exact durations."""
from datetime import timedelta

from test_api import client, new  # noqa: F401  (fixture)


def day(n):
    from taskmaster import db
    return (db.today() - timedelta(days=n)).isoformat()


def local(ts):
    from taskmaster import db
    return db.parse_ts(ts).astimezone(db.TZ).strftime("%H:%M")


def test_date_alone_is_9am_and_times_are_exact(client):
    a = new(client, came_in=f"{day(10)}T17:00", status="active",
            history=[{"at": f"{day(9)}T09:00", "status": "delivered"}])
    m = client.get(f"/api/items/{a['id']}").json()["metrics"]
    assert round(m["turnaround_days"] * 24) == 16  # 5 pm to 9 am: 16 hours, not a day
    created = next(e for e in a["events"] if e["type"] == "created")
    assert local(created["at"]) == "17:00" and created["meta"]["time"] is True

    b = new(client, came_in=day(10), status="active", history=[{"at": day(8), "status": "delivered"}])
    ev = sorted(b["events"], key=lambda e: e["id"])
    assert [local(e["at"]) for e in ev] == ["09:00", "09:00"] and ev[1]["meta"]["time"] is False
    assert client.get(f"/api/items/{b['id']}").json()["metrics"]["turnaround_days"] == 2


def test_entry_without_time_never_lands_before_earlier_entries_that_day(client):
    a = new(client, came_in=day(5), history=[
        {"at": f"{day(3)}T15:00", "status": "active"},
        {"at": day(3), "status": "delivered"},  # no time: after the 3 pm start, not at 9 am
    ])
    assert a["status"] == "delivered"
    d = next(e for e in a["events"] if e["to_status"] == "delivered")
    assert local(d["at"]) == "15:00"
    # Correcting it to another day without a time puts it at 9 am there.
    r = client.patch(f"/api/items/{a['id']}/events/{d['id']}", json={"at": day(2)}).json()
    d = next(e for e in r["events"] if e["to_status"] == "delivered")
    assert local(d["at"]) == "09:00" and d["meta"]["time"] is False


def test_assistant_history_shows_time_only_when_known(client):
    a = new(client, came_in=day(4), history=[{"at": f"{day(2)}T14:30", "status": "active"}])
    h = client.get(f"/api/assist/item/{a['ref']}").json()["history"]
    assert [x["date"] for x in h] == [day(4), f"{day(2)} 14:30"]
