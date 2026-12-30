"""Copies on different versions: database upgrades and sync between old and new."""
import re
import sqlite3
from pathlib import Path

import pytest

from test_sync import TOKEN, env  # noqa: F401  (fixture)

HEX = "ab" * 16


def test_version_matches_pyproject():
    from taskmaster import __version__
    text = (Path(__file__).parent.parent / "pyproject.toml").read_text()
    assert re.search(r'^version = "([^"]+)"', text, re.M).group(1) == __version__


def test_old_database_is_upgraded_in_place(tmp_path):
    from taskmaster import db
    path = tmp_path / "old.db"
    conn = db.connect(path)
    db.init(conn)
    # Make it look like a 0.1 database: no remote_id (sync) and no notepad columns.
    conn.execute("DROP INDEX events_remote")
    conn.execute("ALTER TABLE events DROP COLUMN remote_id")
    conn.execute("ALTER TABLE items DROP COLUMN notepad")
    conn.execute("INSERT INTO items(id, title, area, status, created_at, updated_at, touched_at, "
                 "load_at_intake, load_at_intake_area, origin) VALUES(?, 'old', 'Work', 'active', "
                 "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', 0, 0, 'work')",
                 (HEX,))
    conn.commit()
    conn.close()
    conn = db.connect(path)
    db.init(conn)  # what every start does
    db.init(conn)  # and running it twice is harmless
    assert {"remote_id"} <= db._columns(conn, "events")
    row = conn.execute("SELECT title, notepad FROM items WHERE id = ?", (HEX,)).fetchone()
    assert (row["title"], row["notepad"]) == ("old", "")


def _push(c, payload):
    return c.post("/api/sync/push", json=payload, headers={"Authorization": f"Bearer {TOKEN}"})


def test_receiver_accepts_payloads_from_older_and_newer_senders(env):
    c = env["personal"]
    with env["as_copy"]("personal"):
        # An old sender: no protocol or version, optional fields missing.
        old = {"origin": "work", "items": [{"id": HEX, "area": "Work", "status": "active",
                                            "created_at": "2026-12-01T15:00:00Z",
                                            "updated_at": "2026-12-01T15:00:00Z"}],
               "events": [{"id": 1, "item_id": HEX, "at": "2026-12-01T15:00:00Z", "type": "created",
                           "from_status": None, "to_status": "active"}]}
        r = _push(c, old)
        assert r.status_code == 200, r.text
        # A newer sender: extra fields, an event type and a status this version doesn't know.
        newer = {"origin": "work", "protocol": 2, "version": "9.0.0",
                 "items": [{"id": HEX, "area": "Work", "status": "active", "created_at": "2026-12-01T15:00:00Z",
                            "updated_at": "2026-12-02T15:00:00Z", "reopen_count": 0, "load_at_intake": 3,
                            "load_at_intake_area": 1, "future_field": "x"}],
                 "events": [{"id": 2, "item_id": HEX, "at": "2026-12-02T15:00:00Z", "type": "future_kind",
                             "from_status": None, "to_status": None},
                            {"id": 3, "item_id": HEX, "at": "2026-12-02T16:00:00Z", "type": "status",
                             "from_status": "active", "to_status": "blocked"}]}
        r = _push(c, newer)
        assert r.status_code == 200, r.text
        assert r.json()["skipped_events"] == 2 and r.json()["last_event_id"] == 3  # cursor moves on
        it = c.get(f"/api/items/{HEX}").json()
        assert it["status"] == "active" and it["load_at_intake"] == 3
        st = c.get("/api/sync/status?origin=work", headers={"Authorization": f"Bearer {TOKEN}"}).json()
        assert st["protocol"] == env["sync"].PROTOCOL and st["version"]
        assert c.get("/api/outbox").json()["received"][0]["version"] == "9.0.0"


def test_too_old_sender_is_told_to_update(env, monkeypatch):
    monkeypatch.setattr(env["sync"], "MIN_SENDER_PROTOCOL", 2)
    with env["as_copy"]("personal"):
        r = _push(env["personal"], {"origin": "work", "protocol": 1, "items": [], "events": []})
    assert r.status_code == 426 and "Update the sending copy" in r.json()["detail"]


def test_sender_reports_update_needed_and_keeps_changes(env, monkeypatch):
    items, sync, work = env["items"], env["sync"], env["work"]
    work(items.create, {"title": "a", "area": "Work", "status": "active"})
    real_status = sync.status
    # The receiver now requires a newer sender protocol than this copy speaks.
    monkeypatch.setattr(sync, "status", lambda conn, origin: {**real_status(conn, origin), "min_protocol": 99})
    with pytest.raises(sync.UpgradeRequired):
        work(sync.push_once)
    work(lambda conn: sync.record_error(conn, "x", update_required=True))
    ob = work(sync.outbox)
    assert ob["update_required"] and ob["pending_changes"] == 1
    # After updating (here: the requirement goes away) the queued changes go through.
    monkeypatch.setattr(sync, "status", real_status)
    work(sync.push_once)
    ob = work(sync.outbox)
    assert not ob["update_required"] and ob["pending_changes"] == 0 and not ob["receiver_newer"]


def test_sender_works_with_a_receiver_that_predates_versions(env, monkeypatch):
    items, sync, work = env["items"], env["sync"], env["work"]
    work(items.create, {"title": "a", "area": "Work", "status": "active"})
    real_status = sync.status

    def old_status(conn, origin):  # a 0.1 receiver: no version or protocol in its answer
        s = real_status(conn, origin)
        return {k: s[k] for k in ("instance", "origin", "last_event_id", "last_deleted_id", "last_push_at")}
    monkeypatch.setattr(sync, "status", old_status)
    assert work(sync.push_once)["items"] == 1
