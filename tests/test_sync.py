"""Work copy -> personal copy, both in this process: the db module's globals are switched
between the two around each call."""

import importlib
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

TOKEN = "s3cret-token"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKMASTER_DB", str(tmp_path / "personal.db"))
    monkeypatch.setenv("TASKMASTER_SYNC_TOKEN", TOKEN)
    monkeypatch.delenv("TASKMASTER_SYNC_URL", raising=False)
    from taskmaster import db
    importlib.reload(db)
    from taskmaster import handover, items, review, stats, sync
    for m in (items, handover, review, stats, sync):
        importlib.reload(m)
    from taskmaster import app as app_mod
    importlib.reload(app_mod)

    paths = {"personal": tmp_path / "personal.db", "work": tmp_path / "work.db"}

    @contextmanager
    def as_copy(name):
        old = (db.DB_PATH, db.INSTANCE)
        db.DB_PATH, db.INSTANCE = paths[name], name
        try:
            yield
        finally:
            db.DB_PATH, db.INSTANCE = old

    with as_copy("work"):
        conn = db.connect()
        db.init(conn)
        conn.close()

    with TestClient(app_mod.app) as personal:
        def call(method, path, body=None):
            with as_copy("personal"), monkeypatch.context() as m:
                m.setattr(sync, "SYNC_URL", "")  # the receiving copy has no sync URL
                r = personal.request(method, "/api/sync" + path, json=body,
                                     headers={"Authorization": f"Bearer {TOKEN}"})
            if r.status_code >= 400:
                raise RuntimeError(f"{r.status_code}: {r.text}")
            return r.json()

        monkeypatch.setattr(sync, "_call", call)

        def work(fn, *a, **kw):
            with as_copy("work"), monkeypatch.context() as m:
                m.setattr(sync, "SYNC_URL", "http://relay.test/tm")
                conn = db.connect()
                try:
                    return fn(conn, *a, **kw)
                finally:
                    conn.close()

        yield {"personal": personal, "work": work, "items": items, "sync": sync, "as_copy": as_copy}


def test_token_is_required(env, monkeypatch):
    c = env["personal"]
    assert c.get("/api/sync/status?origin=work").status_code == 401
    bad = c.get("/api/sync/status?origin=work", headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401
    ok = c.get("/api/sync/status?origin=work", headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.json()["last_event_id"] == 0
    monkeypatch.setattr(env["sync"], "TOKEN", "")
    assert c.get("/api/sync/status?origin=work").status_code == 503
    monkeypatch.setattr(env["sync"], "TOKEN", TOKEN)
    monkeypatch.setattr(env["sync"], "SYNC_URL", "http://relay.test/tm")  # a sender never receives
    assert c.get("/api/sync/status?origin=work", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 503
    assert c.get("/api/health").status_code == 200  # the relay's health check needs no token


def test_bare_items_arrive_and_pushes_are_idempotent(env):
    items, work, c = env["items"], env["work"], env["personal"]
    a = work(items.create, {"title": "Confidential deal X recon", "area": "Work", "requester": "Dana",
                            "size": "M", "note": "client name inside", "checklist": ["secret step"]})
    work(items.set_status, a["id"], {"status": "active"})
    work(items.set_status, a["id"], {"status": "waiting", "waiting_on": "Dana", "reason": "needs sign-off"})

    sent = work(env["sync"].push_once)
    assert sent == {"events": 4, "items": 1, "deleted": 0}

    got = c.get(f"/api/items/{a['id']}").json()
    assert got["origin"] == "work" and got["status"] == "waiting" and got["size"] == "M"
    assert "Confidential" not in got["title"] and got["title"].startswith("Work item #")
    assert got["requester"] == "" and got["waiting_on"] == "" and got["checklist"] == []
    assert all(e["detail"] == "" for e in got["events"])  # notes and reasons never leave work
    assert len(got["events"]) == 4

    # Nothing new: nothing sent. Replaying the same batch by hand: no duplicates.
    assert work(env["sync"].push_once) == {"events": 0, "items": 0, "deleted": 0}
    batch = work(env["sync"].outgoing, 0, 0)
    res = env["sync"]._call("POST", "/push", batch)
    assert res["duplicate_events"] == 4 and res["events"] == 0
    assert len(c.get(f"/api/items/{a['id']}").json()["events"]) == 4

    # Later changes and a delete follow.
    work(items.set_status, a["id"], {"status": "delivered"})
    b = work(items.create, {"title": "Temp", "area": "Work"})
    work(env["sync"].push_once)
    assert c.get(f"/api/items/{a['id']}").json()["first_delivered_at"]
    assert c.get(f"/api/items/{b['id']}").status_code == 200
    work(items.delete, b["id"])
    assert work(env["sync"].push_once)["deleted"] == 1
    assert c.get(f"/api/items/{b['id']}").status_code == 404

    # Delivered work items count in the personal stats.
    assert c.get("/api/stats").json()["summary"]["n"] == 1


def test_synced_items_are_read_only_but_rankable(env):
    items, work, c = env["items"], env["work"], env["personal"]
    w = work(items.create, {"title": "w", "area": "Work", "status": "active"})
    work(env["sync"].push_once)
    with env["as_copy"]("personal"):
        mine = c.post("/api/items", json={"title": "Paint the fence", "area": "Home", "status": "active"}).json()
        assert c.patch(f"/api/items/{w['id']}", json={"title": "x"}).status_code == 400
        assert c.post(f"/api/items/{w['id']}/status", json={"status": "delivered"}).status_code == 400
        assert c.post(f"/api/items/{w['id']}/notes", json={"text": "x"}).status_code == 400
        assert c.delete(f"/api/items/{w['id']}").status_code == 400
        assert c.post(f"/api/items/{mine['id']}/move", json={"after_id": w["id"]}).status_code == 200
        assert [i["id"] for i in c.get("/api/board").json()["active"]] == [mine["id"], w["id"]]

        # Hide synced items: gone from lists, report and stats; shown again when switched off.
        c.put("/api/settings", json={"hide_synced": True})
        board = c.get("/api/board").json()
        assert [i["id"] for i in board["active"]] == [mine["id"]] and board["active"][0]["position"] == 1
        assert all(i["origin"] == "personal" for i in c.get("/api/report").json()["new"])
        c.put("/api/settings", json={"hide_synced": False})
        assert len(c.get("/api/board").json()["active"]) == 2


def test_receiver_refuses_bad_pushes(env):
    sync = env["sync"]
    with pytest.raises(RuntimeError, match="400"):
        sync._call("POST", "/push", {"origin": "personal", "items": []})  # itself
    with pytest.raises(RuntimeError, match="400"):
        sync._call("POST", "/push", {"origin": "work", "items": [{"id": "../etc", "status": "active"}]})
    # A local item can't be overwritten by a push that claims it.
    with env["as_copy"]("personal"):
        mine = env["personal"].post("/api/items", json={"title": "mine", "area": "Personal"}).json()
    fake = {"id": mine["id"], "area": "Work", "status": "delivered", "size": "", "due": None,
            "park_until": None, "reopen_count": 0, "load_at_intake": 0, "load_at_intake_area": 0,
            "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T00:00:00Z",
            "first_delivered_at": None, "delivered_at": None, "closed_at": None}
    with pytest.raises(RuntimeError, match="belongs to personal"):
        sync._call("POST", "/push", {"origin": "work", "items": [fake]})


def test_past_work_syncs_with_its_dates(env):
    from datetime import timedelta
    from taskmaster import db
    items, sync, work = env["items"], env["sync"], env["work"]
    ago = lambda n: (db.today() - timedelta(days=n)).isoformat()  # noqa: E731
    a = work(items.create, {"title": "Q3 audit pack", "area": "Work", "status": "active",
                            "came_in": ago(20), "history": [{"at": ago(12), "status": "delivered"}]})
    work(sync.push_once)
    with env["as_copy"]("personal"):
        got = env["personal"].get(f"/api/items/{a['id']}").json()
    assert got["created_at"] == a["created_at"] and got["status"] == "delivered"
    assert round(got["metrics"]["turnaround_days"]) == 8
    # Move came-in earlier on the work copy: the personal copy follows, created event included.
    a = work(items.update, a["id"], {"came_in": ago(22)})
    work(sync.push_once)
    with env["as_copy"]("personal"):
        got = env["personal"].get(f"/api/items/{a['id']}").json()
    assert got["created_at"] == a["created_at"]
    assert [e["at"] for e in got["events"] if e["type"] == "created"] == [a["created_at"]]
    assert round(got["metrics"]["turnaround_days"]) == 10


def test_notepad_never_syncs(env):
    items, sync, work = env["items"], env["sync"], env["work"]
    a = work(items.create, {"title": "Board pack", "area": "Work", "status": "active"})
    work(sync.push_once)
    work(items.set_notepad, a["id"], "confidential meeting notes")
    assert work(sync.outbox)["pending_changes"] == 0  # the notepad event is local only
    work(sync.push_once)
    with env["as_copy"]("personal"):
        got = env["personal"].get(f"/api/items/{a['id']}").json()
        assert got["notepad"] == "" and "notepad" not in [e["type"] for e in got["events"]]
        # The personal copy can keep its own notes on the synced outline.
        r = env["personal"].put(f"/api/items/{a['id']}/notepad", json={"text": "plan Tuesday"})
        assert r.status_code == 200
