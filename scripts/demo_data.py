"""Fill a throwaway database with made-up items, for trying the UI.

    TASKMASTER_DB=/tmp/demo.db uv run python scripts/demo_data.py

Never point this at the real database: it backdates events by patching the clock.
"""

import os
import random
import sys
from datetime import UTC, datetime, timedelta

from taskmaster import db, items

if "demo" not in os.environ.get("TASKMASTER_DB", ""):
    sys.exit("Set TASKMASTER_DB to a path containing 'demo' (this writes fake data).")

random.seed(7)
conn = db.connect()
db.init(conn)

clock = [datetime.now(UTC) - timedelta(days=80)]
db.now = lambda: clock[0].strftime("%Y-%m-%dT%H:%M:%SZ")


def advance(hours):
    clock[0] += timedelta(hours=hours)


people = ["Dana", "Marcus", "Priya", "Finance team", "Legal"]
work = ["Monthly sales report", "Customer churn analysis", "Dashboard refresh",
        "Ad-hoc pull: orders by region", "Fix duplicate rows in invoices view", "Q4 KPI deck numbers",
        "Data dictionary for the warehouse", "Automate weekly status email", "Audit sample extract",
        "Survey response cleanup", "Pricing lookup table", "Hiring pipeline tracker", "Vendor spend summary",
        "Migrate report to new schema", "Support ticket trends", "Ops capacity model"]
# Project tags for some of the work items (groups and colors in the UI).
project = {"Monthly sales report": "Sales reporting", "Q4 KPI deck numbers": "Sales reporting",
           "Ad-hoc pull: orders by region": "Sales reporting", "Customer churn analysis": "Retention",
           "Survey response cleanup": "Retention", "Data dictionary for the warehouse": "Warehouse",
           "Migrate report to new schema": "Warehouse", "Fix duplicate rows in invoices view": "Warehouse"}

for i, title in enumerate(work * 2):
    advance(random.uniform(10, 60))
    it = items.create(conn, {"title": title if i < len(work) else title + " (v2)", "area": "Work",
                             "requester": random.choice(people), "source": random.choice(items.SOURCES[:5]),
                             "size": random.choice(items.SIZES[:3]), "project": project.get(title, "")})
    if clock[0] > datetime.now(UTC) - timedelta(days=3):
        break
    advance(random.uniform(1, 30))
    items.set_status(conn, it["id"], {"status": "active"})
    if random.random() < 0.6:
        advance(random.uniform(4, 40))
        items.add_note(conn, it["id"], "first pass done, checking numbers")
        items.set_status(conn, it["id"], {"status": "waiting", "waiting_on": random.choice(people)})
        advance(random.uniform(10, 90))
        items.set_status(conn, it["id"], {"status": "active"})
    if random.random() < 0.8 and clock[0] < datetime.now(UTC) - timedelta(days=10):
        advance(random.uniform(4, 50))
        items.set_status(conn, it["id"], {"status": "delivered"})
        if random.random() < 0.15:
            advance(random.uniform(20, 60))
            items.set_status(conn, it["id"], {"status": "active", "reason": "numbers off for one region"})
            advance(10)
            items.set_status(conn, it["id"], {"status": "delivered"})

clock[0] = datetime.now(UTC) - timedelta(days=2)
for t, a, extra in [("Statistics problem set 1", "Study", {"project": "Statistics course", "due": (db.today() + timedelta(days=4)).isoformat()}),
                    ("Read chapters 1-2", "Study", {"project": "Statistics course"}),
                    ("Finish the garden shed", "Projects", {"size": "L"}),
                    ("File quarterly taxes", "Home", {"due": (db.today() + timedelta(days=10)).isoformat()}),
                    ("Dinner party", "Personal", {"checklist": ["Pick a date", "Invite list", "Menu", "Send invites"]}),
                    ("Tidy up old scripts", "Projects", {})]:
    advance(3)
    it = items.create(conn, {"title": t, "area": a, "requester": "", "source": "self", **extra})
    if a in ("Study", "Projects"):
        items.set_status(conn, it["id"], {"status": "active"})
db.now = lambda: datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
it = items.create(conn, {"title": "Old idea: ticket-tagging model", "area": "Work", "requester": "me"})
items.set_status(conn, it["id"], {"status": "parked", "reason": "after the busy season",
                                  "park_until": (db.today() + timedelta(days=21)).isoformat()})
print("demo data written to", db.DB_PATH)
