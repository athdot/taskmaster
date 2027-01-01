"""0.5.0: item keys (TM-12) and assistant changes (/api/assist/*, scripts/mcp_server.py)."""
import importlib.util
import io
import json
import sqlite3
from datetime import timedelta
from pathlib import Path

from test_api import client, new  # noqa: F401  (fixture)
from test_handover import _first_push, _personal
from test_sync import env  # noqa: F401  (fixture)


def ago(n):
    from taskmaster import db
    return (db.today() - timedelta(days=n)).isoformat()


def preview(c, changes):
    r = c.post("/api/assist/preview", json={"changes": changes})
    assert r.status_code == 200, r.text
    return r.json()


def apply(c, changes):
    r = c.post("/api/assist/apply", json={"changes": changes})
    assert r.status_code == 200, r.text
    return r.json()


def test_keys_are_assigned_once_and_resolve(client):
    a, b = new(client), new(client, title="Second")
    assert (a["ref"], b["ref"]) == ("TM-1", "TM-2")
    assert client.get("/api/items/tm-2").json()["id"] == b["id"]
    assert client.get("/api/items/2").json()["id"] == b["id"]
    assert [r["id"] for r in client.get("/api/items", params={"q": "TM-1"}).json()] == [a["id"]]
    client.delete(f"/api/items/{b['id']}")
    assert new(client, title="Third")["ref"] == "TM-3"  # numbers are never reused
    s = client.put("/api/settings", json={"ref_prefix": "wk"}).json()
    assert s["ref_prefix"] == "WK" and client.get(f"/api/items/{a['id']}").json()["ref"] == "WK-1"
    assert client.put("/api/settings", json={"ref_prefix": "1x"}).status_code == 400


def test_old_database_gets_keys_in_received_order(tmp_path, monkeypatch):
    from taskmaster import db
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(db.SCHEMA)
    for i, day in ((1, "2026-03-05"), (2, "2026-01-10")):
        conn.execute("INSERT INTO items(id, title, area, status, origin, created_at, updated_at, touched_at) "
                     "VALUES(?, 'x', 'Work', 'inbox', ?, ?, ?, ?)",
                     (f"{i:032x}", db.INSTANCE, f"{day}T12:00:00Z", f"{day}T12:00:00Z", f"{day}T12:00:00Z"))
    conn.commit()
    db.init(conn)
    db.init(conn)  # idempotent
    refs = dict(conn.execute("SELECT id, ref FROM items").fetchall())
    assert refs == {f"{2:032x}": "TM-1", f"{1:032x}": "TM-2"}


def test_preview_saves_nothing_and_apply_matches_it(client):
    a = new(client, title="Loss reserve model refresh", pertains_to="ACME deal", requester="Dana")
    changes = [
        {"action": "create", "title": "Reserve model refresh for ACME", "area": "work",
         "received": ago(20), "source": "email", "source_ref": "msg-1",
         "milestones": [{"type": "active", "date": ago(19)},
                        {"type": "waiting", "date": ago(15), "waiting_on": "Legal"}]},
        {"action": "milestone", "item": a["ref"], "type": "note", "note": "Met with Dana: add Q3",
         "source_ref": "mtg-9"},
        {"action": "update", "item": a["ref"], "fields": {"project": "Reserves"}},
        {"action": "step", "item": a["ref"], "text": "Add Q3 data"},
        {"action": "milestone", "item": "TM-99", "type": "note", "note": "x"},
        {"action": "create", "title": "Party", "area": "Nowhere"},
    ]
    p = preview(client, changes)
    assert p["applied"] is False and p["counts"] == {"ok": 4, "skipped": 0, "error": 2}
    made = p["results"][0]
    assert made["key"] == "TM-2" and made["possible_duplicates"][0]["key"] == "TM-1"
    assert "Areas:" in p["results"][5]["message"]
    assert len(client.get("/api/items").json()) == 1  # nothing saved
    assert client.get(f"/api/items/{a['id']}").json()["checklist"] == []

    done = apply(client, changes)
    assert done["counts"] == p["counts"] and [r.get("key") for r in done["results"]] == \
        [r.get("key") for r in p["results"]]
    b = client.get("/api/items/TM-2").json()
    assert (b["status"], b["waiting_on"], b["source"]) == ("waiting", "Legal", "email")
    assert b["created_at"].startswith(ago(20)[:7]) and all(e["meta"].get("via") == "assistant" for e in b["events"])
    full = client.get("/api/assist/item/TM-2").json()
    assert [h["type"] for h in full["history"]] == ["received", "active", "waiting"]
    assert full["imported_from"] == ["msg-1"] and all(h["imported"] for h in full["history"])

    again = apply(client, changes)  # the same week imported twice adds nothing
    assert again["counts"] == {"ok": 0, "skipped": 4, "error": 2}
    assert "Already imported" in again["results"][0]["message"]
    a = client.get(f"/api/items/{a['id']}").json()
    assert a["project"] == "Reserves" and [c["text"] for c in a["checklist"]] == ["Add Q3 data"]
    assert len([e for e in a["events"] if e["type"] == "note"]) == 1


def test_milestones_live_and_dated(client):
    a = new(client, came_in=ago(10))
    r = apply(client, [
        {"action": "milestone", "item": a["ref"], "type": "waiting", "date": ago(20), "waiting_on": "X"},
        {"action": "milestone", "item": a["ref"], "type": "waiting", "date": ago(8), "waiting_on": "Lee"},
        {"action": "milestone", "item": a["ref"], "type": "active", "date": ago(6)},
        {"action": "milestone", "item": a["ref"], "type": "delivered", "date": ago(2)},
        {"action": "milestone", "item": a["ref"], "type": "active", "note": "came back with changes"},
        {"action": "milestone", "item": a["ref"], "type": "waiting"},
    ])
    res = r["results"]
    assert [x["result"] for x in res] == ["error", "ok", "ok", "ok", "ok", "error"]
    assert res[0]["message"].startswith("The milestone is dated before")
    assert "waiting on" in res[5]["message"]
    it = client.get(f"/api/items/{a['id']}").json()
    assert (it["status"], it["reopen_count"]) == ("active", 1)


def test_find_ranks_matches_and_context_lists_open_items(client):
    new(client, title="Quarterly claims dashboard", pertains_to="Falcon")
    b = new(client, title="Dinner party", area="Life" if False else "Work", requester="Sam")
    client.post(f"/api/items/{b['id']}/status", json={"status": "active"})
    found = client.get("/api/assist/find", params={"q": "falcon dashboard"}).json()
    assert found[0]["title"] == "Quarterly claims dashboard" and set(found[0]["matched"]) == {"title", "pertains_to"}
    assert client.get("/api/assist/find", params={"q": "TM-2"}).json()[0]["key"] == "TM-2"
    assert client.get("/api/assist/find", params={"q": "zzz"}).json() == []
    ctx = client.get("/api/assist/context").json()
    assert ctx["key_prefix"] == "TM" and "Sam" in ctx["people"]
    assert [i["key"] for i in ctx["open_items"]] == ["TM-1", "TM-2"]  # inbox, then active


def test_keys_sync_and_assistant_on_the_receiving_copy(env):
    items, sync, work = env["items"], env["sync"], env["work"]
    work(lambda c: (env["items"].db.set_ref_prefix(c, "W"), c.commit()))
    it = work(items.create, {"title": "Report", "area": "Work", "status": "active"})
    assert it["ref"] == "W-1"
    work(sync.push_once)
    got = _personal(env, "GET", "/api/items/W-1")
    assert got["id"] == it["id"] and got["origin"] == "work"
    # A milestone proposed on the personal copy for a work item is queued for the work copy.
    with env["as_copy"]("personal"):
        r = env["personal"].post("/api/assist/apply", json={"changes": [
            {"action": "milestone", "item": "W-1", "type": "note", "note": "From a Teams chat", "source_ref": "t1"}]})
    assert r.json()["results"][0]["result"] == "ok", r.text
    work(sync.push_once)
    assert any(e["detail"] == "From a Teams chat" for e in work(items.get, it["id"])["events"])


def test_handed_over_item_takes_the_senders_key(env):
    items, sync, work = env["items"], env["sync"], env["work"]
    _first_push(env)
    new_ = _personal(env, "POST", "/api/items", {"handover_to": "work", "title": "Weekend idea", "area": "Work"})
    assert new_["ref"] == "TM-1"  # a personal key while it waits here
    work(sync.push_once)
    mine = work(items.get, new_["id"])
    got = _personal(env, "GET", f"/api/items/{new_['id']}")
    assert mine["ref"].startswith("TM-") and got["ref"] == mine["ref"] and got["origin"] == "work"
    assert _personal(env, "POST", "/api/items", {"handover_to": "", "title": "Mine", "area": "Home"})["ref"] == "TM-2"


def _mcp():
    spec = importlib.util.spec_from_file_location("mcp_server", Path(__file__).parent.parent / "scripts" / "mcp_server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_mcp_server_protocol(client, monkeypatch):
    mcp = _mcp()

    def fake_api(method, path, body=None, query=None):  # the HTTP hop, served by the test app
        r = client.request(method, path, json=body, params=query and {k: v for k, v in query.items() if v})
        if r.status_code >= 400:
            raise mcp.ApiError(f"Taskmaster answered {r.status_code}: {r.json()['detail']}")
        return r.json()
    monkeypatch.setattr(mcp, "api", fake_api)
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "apply_changes", "arguments": {
            "changes": [{"action": "create", "title": "Board deck numbers", "area": "Work", "source_ref": "e1"}]}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_item", "arguments": {"key": "TM-9"}}},
        {"jsonrpc": "2.0", "id": 5, "method": "prompts/get", "params": {"name": "catch_up", "arguments": {"since": "2026-12-01"}}},
        {"jsonrpc": "2.0", "id": 6, "method": "nope"},
    ]
    out = io.StringIO()
    mcp.serve(io.StringIO("\n".join(json.dumps(m) for m in msgs) + "\n"), out)
    replies = {r["id"]: r for r in map(json.loads, out.getvalue().splitlines())}
    assert sorted(replies) == [1, 2, 3, 4, 5, 6]  # no reply to the notification
    assert replies[1]["result"]["protocolVersion"] == "2025-06-18" and "source_ref" in replies[1]["result"]["instructions"]
    names = [t["name"] for t in replies[2]["result"]["tools"]]
    assert names == ["taskmaster_context", "find_items", "get_item", "preview_changes", "apply_changes"]
    done = json.loads(replies[3]["result"]["content"][0]["text"])
    assert done["results"][0]["key"] == "TM-1"
    assert replies[4]["result"]["isError"] and "404" in replies[4]["result"]["content"][0]["text"]
    assert "2026-12-01" in replies[5]["result"]["messages"][0]["content"]["text"]
    assert replies[6]["error"]["code"] == -32601
