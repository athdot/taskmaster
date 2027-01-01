"""Notepad, quarterly review, and the Markdown downloads."""
from datetime import timedelta

from test_api import client, new  # noqa: F401  (fixture)


def ago(n):
    from taskmaster import db
    return (db.today() - timedelta(days=n)).isoformat()


def test_notepad_saves_searches_and_logs_once_a_day(client):
    a = new(client, status="active")
    r = client.put(f"/api/items/{a['id']}/notepad", json={"text": "Meeting:\n- add region filter\n- rename tab"})
    assert r.status_code == 200
    client.put(f"/api/items/{a['id']}/notepad", json={"text": "Meeting:\n- add region filter\n- rename tab\n- check totals"})
    it = client.get(f"/api/items/{a['id']}").json()
    assert it["notepad"].endswith("check totals")
    assert [e["type"] for e in it["events"]].count("notepad") == 1
    assert client.get("/api/items?q=region filter").json()[0]["id"] == a["id"]
    assert client.put(f"/api/items/{a['id']}/notepad", json={"text": "x" * 100_001}).status_code == 400


def test_quarter_compares_with_previous_and_lists_carry_over(client):
    from taskmaster import db, quarter
    y, q = quarter.current()
    start, _ = quarter.bounds(y, q)
    days_in = (db.today() - start).days  # days since the quarter started
    # Delivered this quarter, if the quarter has a few days behind it.
    if days_in >= 3:
        new(client, title="this q", came_in=ago(days_in - 1), status="active",
            history=[{"at": ago(max(days_in - 3, 0)), "status": "delivered"}])
    # Delivered last quarter.
    new(client, title="last q", came_in=ago(days_in + 40), status="active",
        history=[{"at": ago(days_in + 30), "status": "delivered"},
                 {"at": ago(days_in + 20), "status": "note", "reason": "follow-up"}])
    open_item = new(client, title="still open", status="active")
    d = client.get("/api/quarter").json()
    assert d["label"] == f"Q{q} {y}" and d["in_progress"]
    assert d["previous"]["delivered"] == 1
    assert d["summary"]["delivered"] == (1 if days_in >= 3 else 0)
    assert any(c["id"] == open_item["id"] for c in d["carry_over"])
    py, pq = quarter.previous(y, q)
    p = client.get(f"/api/quarter?year={py}&q={pq}").json()
    assert not p["in_progress"] and p["summary"]["delivered"] == 1
    assert all(c["title"] != "still open" for c in p["carry_over"])  # created after that quarter
    assert client.get("/api/quarter?year=2026&q=5").status_code == 400


def test_markdown_downloads(client):
    a = new(client, title="Pipe | in title", requester="Dana", status="active")
    client.post(f"/api/items/{a['id']}/notes", json={"text": "sent draft"})
    r = client.get("/api/report.md?area=Work")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/markdown")
    assert 'filename="status-update-work-' in r.headers["content-disposition"]
    assert "# Work: status update" in r.text and "1. TM-1 Pipe | in title (requested by Dana)" in r.text
    assert "   - sent draft" in r.text
    m = client.get("/api/quarter.md")
    assert m.status_code == 200 and "Quarterly review, Q" in m.text and ": All areas" in m.text
    assert "- TM-1 Pipe | in title (Active" in m.text  # lists stay as written
    new(client, title="b", requester="Ops | Finance")
    assert "| Ops \\| Finance |" in client.get("/api/quarter.md").text  # escaped in table cells
    assert 'filename="quarter-' in m.headers["content-disposition"]
