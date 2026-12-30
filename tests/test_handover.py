"""Sharing titles/details, and hand-overs from the receiving copy to the sending copy."""
from test_sync import TOKEN, env  # noqa: F401  (fixture)


def _first_push(env):
    """The work copy must have synced once before the personal copy can hand anything over."""
    env["work"](env["items"].create, {"title": "Seed", "area": "Work"})
    env["work"](env["sync"].push_once)


def _personal(env, method, path, body=None):
    with env["as_copy"]("personal"):
        r = env["personal"].request(method, path, json=body)
    assert r.status_code < 400, r.text
    return r.json() if r.content else None


def test_titles_and_details_are_shared_only_when_switched_on(env):
    items, sync, work = env["items"], env["sync"], env["work"]
    it = work(items.create, {"title": "Q3 dashboard refresh", "area": "Work", "status": "active",
                             "pertains_to": "TICKET-123 Project Falcon", "description": "secret",
                             "requester": "Dana"})
    work(items.set_status, it["id"], {"status": "waiting", "waiting_on": "Lee", "reason": "needs data"})
    work(items.add_note, it["id"], "Sent the draft")
    work(items.add_check, it["id"], "Ask about Falcon numbers")
    work(sync.push_once)
    got = _personal(env, "GET", f"/api/items/{it['id']}")
    assert got["title"] == f"Work item #{it['id'][:4]}"
    assert all(e["detail"] == "" for e in got["events"])

    work(sync.set_share, {"titles": True, "details": True})
    work(sync.push_once)  # re-sends everything under the new rules
    got = _personal(env, "GET", f"/api/items/{it['id']}")
    assert got["title"] == "Q3 dashboard refresh"
    details = {e["type"]: e["detail"] for e in got["events"] if e["detail"]}
    assert details == {"status": "needs data", "note": "Sent the draft"}
    # Never shared, whatever the switches say:
    assert (got["pertains_to"], got["description"], got["requester"], got["waiting_on"]) == ("", "", "", "")
    assert got["checklist"] == []
    blob = str(got)
    assert "Falcon" not in blob and "Dana" not in blob and "Lee" not in blob

    work(sync.set_share, {"titles": False, "details": False})
    work(sync.push_once)
    got = _personal(env, "GET", f"/api/items/{it['id']}")
    assert got["title"].startswith("Work item #") and all(e["detail"] == "" for e in got["events"])


def test_item_created_on_personal_copy_moves_to_work_copy(env):
    items, sync, work = env["items"], env["sync"], env["work"]
    _first_push(env)
    s = _personal(env, "GET", "/api/settings")
    assert [t["origin"] for t in s["handover_targets"]] == ["work"] and s["handover_targets"][0]["can_collect"]
    new = _personal(env, "POST", "/api/items", {
        "handover_to": "work", "title": "Weekend idea: automate the export", "area": "Work",
        "pertains_to": "Product X", "description": "details", "requester": "Boss", "size": "M",
        "status": "active", "note": "Thought of it Saturday", "checklist": ["Draft spec"]})
    assert new["handover"] == "work" and new["origin"] == "personal"
    # Still editable here until the work copy collects it.
    _personal(env, "PATCH", f"/api/items/{new['id']}", {"due": "2027-01-15"})
    _personal(env, "PUT", f"/api/items/{new['id']}/notepad", {"text": "meeting notes"})

    sent = work(sync.push_once)
    assert sent["collected"]["items"] == 1
    mine = work(items.get, new["id"])
    assert (mine["origin"], mine["title"], mine["pertains_to"], mine["requester"]) == \
        ("work", "Weekend idea: automate the export", "Product X", "Boss")
    assert (mine["due"], mine["size"], mine["status"], mine["notepad"]) == ("2027-01-15", "M", "active", "meeting notes")
    assert [c["text"] for c in mine["checklist"]] == ["Draft spec"]
    assert any(e["type"] == "note" and e["detail"] == "Thought of it Saturday" for e in mine["events"])
    assert mine["created_at"] == new["created_at"]
    # Same cycle: the work copy pushed it back, so the personal copy now holds the synced outline only.
    got = _personal(env, "GET", f"/api/items/{new['id']}")
    assert (got["origin"], got["handover"], got["pertains_to"], got["description"], got["notepad"]) == \
        ("work", "", "", "", "")
    assert got["title"].startswith("Work item #") and got["checklist"] == []
    assert len([e for e in got["events"] if e["type"] == "created"]) == 1
    # And nothing is collected twice.
    assert "collected" not in work(sync.push_once)


def test_collected_item_is_read_only_until_adopted(env, monkeypatch):
    items, sync, work = env["items"], env["sync"], env["work"]
    _first_push(env)
    new = _personal(env, "POST", "/api/items", {"handover_to": "work", "title": "T", "area": "Work"})
    real = sync._call

    def fail_push(method, path, body=None):  # the push after collecting fails (e.g. lost connection)
        if path == "/push":
            raise RuntimeError("Cannot reach the receiver")
        return real(method, path, body)
    monkeypatch.setattr(sync, "_call", fail_push)
    try:
        work(sync.push_once)
    except RuntimeError:
        pass
    with env["as_copy"]("personal"):
        r = env["personal"].patch(f"/api/items/{new['id']}", json={"title": "changed"})
    assert r.status_code == 400 and "handed over" in r.json()["detail"]
    monkeypatch.setattr(sync, "_call", real)
    work(sync.push_once)
    assert work(items.get, new["id"])["title"] == "T"
    assert _personal(env, "GET", f"/api/items/{new['id']}")["origin"] == "work"


def test_milestones_queued_for_synced_items(env):
    items, sync, work = env["items"], env["sync"], env["work"]
    it = work(items.create, {"title": "Report", "area": "Work", "status": "active"})
    work(sync.push_once)
    _personal(env, "POST", f"/api/items/{it['id']}/remote_actions",
              {"status": "waiting", "waiting_on": "Finance", "reason": "asked for numbers"})
    _personal(env, "POST", f"/api/items/{it['id']}/remote_actions", {"status": "note", "reason": "Remembered: add Q4"})
    bad = _personal(env, "POST", f"/api/items/{it['id']}/remote_actions", {"status": "waiting", "waiting_on": "Finance"})
    cancel_me = bad["remote_actions"][-1]["id"]
    _personal(env, "DELETE", f"/api/remote_actions/{cancel_me}")
    with env["as_copy"]("personal"):
        r = env["personal"].post(f"/api/items/{it['id']}/remote_actions", json={"status": "parked"})
    assert r.status_code == 400  # checked before it is queued

    sent = work(sync.push_once)
    assert sent["collected"] == {"items": 0, "actions": 2, "failed": 0}
    mine = work(items.get, it["id"])
    assert (mine["status"], mine["waiting_on"]) == ("waiting", "Finance")
    assert any(e["type"] == "note" and e["detail"] == "Remembered: add Q4" for e in mine["events"])
    got = _personal(env, "GET", f"/api/items/{it['id']}")
    assert got["status"] == "waiting" and [a["state"] for a in got["remote_actions"]] == ["applied", "applied"]
    # Applied once only, even if the acknowledgement had been lost.
    with env["as_copy"]("personal"):
        conn = env["items"].db.connect()
        conn.execute("UPDATE remote_actions SET state = 'pending'")
        conn.commit()
        conn.close()
    work(sync.push_once)
    assert len([e for e in work(items.get, it["id"])["events"] if e["type"] == "note"]) == 1


def test_a_change_the_work_copy_cannot_apply_is_reported(env):
    items, sync, work = env["items"], env["sync"], env["work"]
    it = work(items.create, {"title": "Report", "area": "Work", "status": "active"})
    work(sync.push_once)
    _personal(env, "POST", f"/api/items/{it['id']}/remote_actions", {"status": "delivered"})
    work(items.set_status, it["id"], {"status": "delivered"})  # meanwhile, delivered at work
    assert work(sync.push_once)["collected"]["failed"] == 1
    got = _personal(env, "GET", f"/api/items/{it['id']}")
    assert got["remote_actions"][0]["state"] == "failed" and "already delivered" in got["remote_actions"][0]["result"]


def test_old_work_copy_ignores_hand_overs_and_old_receiver_ignores_titles(env, monkeypatch):
    items, sync, work = env["items"], env["sync"], env["work"]
    work(sync.set_share, {"titles": True})
    it = work(items.create, {"title": "Visible", "area": "Work"})
    # A receiver before 0.3.0: protocol 1, no hand-over routes. The sender must not call them.
    real_status = sync.status
    monkeypatch.setattr(sync, "status", lambda conn, origin: {**real_status(conn, origin), "protocol": 1})
    work(sync.push_once)
    # A sender before 0.3.0 sends no "share": titles stay hidden even if a title is present.
    with env["as_copy"]("personal"):
        r = env["personal"].post("/api/sync/push", headers={"Authorization": f"Bearer {TOKEN}"}, json={
            "origin": "work", "protocol": 1,
            "items": [{"id": it["id"], "area": "Work", "status": "inbox", "created_at": it["created_at"],
                       "updated_at": it["updated_at"], "title": "Leaked?"}], "events": []})
    assert r.status_code == 200
    assert _personal(env, "GET", f"/api/items/{it['id']}")["title"].startswith("Work item #")


def test_area_owner_routes_new_items_by_default(env):
    items, sync, work = env["items"], env["sync"], env["work"]
    _first_push(env)
    s = _personal(env, "GET", "/api/settings")
    assert s["handover_targets"][0]["areas"] == {"Work": 1}
    with env["as_copy"]("personal"):
        bad = env["personal"].put("/api/settings", json={"area_owner": {"Work": "nobody"}})
    assert bad.status_code == 400
    assert _personal(env, "PUT", "/api/settings", {"area_owner": {"Work": "work"}})["area_owner"] == {"Work": "work"}
    auto = _personal(env, "POST", "/api/items", {"title": "Goes to work", "area": "Work"})
    assert auto["handover"] == "work"
    kept = _personal(env, "POST", "/api/items", {"title": "Chosen: stays here", "area": "Work", "handover_to": ""})
    other = _personal(env, "POST", "/api/items", {"title": "Groceries", "area": "Home"})
    assert kept["handover"] == "" and other["handover"] == ""
    work(sync.push_once)
    assert work(items.get, auto["id"])["title"] == "Goes to work"
    titles = {i["title"] for i in _personal(env, "GET", "/api/items")}
    assert {"Chosen: stays here", "Groceries"} <= titles  # the fusion: both copies' items in one list


def test_a_copy_with_no_items_is_known_after_its_first_sync(env):
    sync, work = env["sync"], env["work"]
    assert _personal(env, "GET", "/api/settings")["handover_targets"] == []
    assert work(sync.push_once) == {"events": 0, "items": 0, "deleted": 0}  # nothing to send
    t = _personal(env, "GET", "/api/settings")["handover_targets"]
    assert [x["origin"] for x in t] == ["work"] and t[0]["can_collect"] and t[0]["last_contact_at"]
    _personal(env, "PUT", "/api/settings", {"area_owner": {"Work": "work"}})
    new = _personal(env, "POST", "/api/items", {"title": "First item, from the phone", "area": "Work"})
    assert new["handover"] == "work"
    assert work(sync.push_once)["collected"]["items"] == 1
    assert _personal(env, "GET", f"/api/items/{new['id']}")["origin"] == "work"
