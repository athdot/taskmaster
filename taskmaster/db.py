"""SQLite storage. Every change to an item is also written to `events`, which is where the
stats come from: the item row is the current state, the events are its history."""

import json
import os
import re
import sqlite3
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DB_PATH = Path(os.environ.get("TASKMASTER_DB", "data/taskmaster.db"))
INSTANCE = os.environ.get("TASKMASTER_INSTANCE", "personal")
if not re.fullmatch(r"[a-z0-9_-]{1,32}", INSTANCE):
    raise SystemExit("TASKMASTER_INSTANCE: lowercase letters, digits, - and _ only")
# "Today" is in this zone: TZ if set (e.g. America/New_York), else the machine's own.
TZ = ZoneInfo(os.environ["TZ"]) if os.environ.get("TZ") else datetime.now().astimezone().tzinfo

DEFAULT_AREAS = ["Work", "Study", "Projects", "Home", "Personal"]  # editable in Settings
# Day counts in these areas skip weekends and holidays (Settings). holidays: "" or "us".
DEFAULT_WORKDAYS = {"areas": [], "holidays": "", "extra": []}
DEFAULT_REF_PREFIX = "TM"  # item keys: TM-1, TM-2, ... (Settings can change the prefix)
REF_PREFIX_RE = re.compile(r"[A-Z][A-Z0-9]{0,5}")
DEFAULT_NUDGE = {"inbox": 2, "active": 7, "active_top": 3, "waiting": 5}

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    area TEXT NOT NULL,
    requester TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    size TEXT NOT NULL DEFAULT '',
    due TEXT,
    status TEXT NOT NULL,
    waiting_on TEXT NOT NULL DEFAULT '',
    rank REAL,
    park_until TEXT,
    park_reason TEXT NOT NULL DEFAULT '',
    nudge_days INTEGER,
    load_at_intake INTEGER NOT NULL DEFAULT 0,
    load_at_intake_area INTEGER NOT NULL DEFAULT 0,
    reopen_count INTEGER NOT NULL DEFAULT 0,
    origin TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    touched_at TEXT NOT NULL,
    first_delivered_at TEXT,
    delivered_at TEXT,
    closed_at TEXT
);
CREATE INDEX IF NOT EXISTS items_status ON items(status);
CREATE INDEX IF NOT EXISTS items_area ON items(area);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    type TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT,
    detail TEXT NOT NULL DEFAULT '',
    meta TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS events_item ON events(item_id, at);
CREATE INDEX IF NOT EXISTS events_at ON events(at);

CREATE TABLE IF NOT EXISTS checklist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    position REAL NOT NULL,
    done_at TEXT
);

-- Sending copy: items deleted here, so the receiving copy can delete them too.
CREATE TABLE IF NOT EXISTS sync_deleted (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL,
    at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def today() -> date:
    return datetime.now(TZ).date()


def local_date(ts: str) -> date:
    return parse_ts(ts).astimezone(TZ).date()


def new_id() -> str:
    return uuid.uuid4().hex


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate(conn)
    assign_refs(conn)
    conn.commit()


# Item keys -----------------------------------------------------------------------------------
# Each copy numbers its own items once (seq, never reused) and shows them as "<prefix>-<seq>".
# Items synced from another copy keep that copy's key (ref, sent with the bare item).

def ref_prefix(conn) -> str:
    return get_meta(conn, "ref_prefix", DEFAULT_REF_PREFIX)


def next_ref(conn) -> tuple[int, str]:
    row = conn.execute("SELECT MAX(seq) AS n FROM items").fetchone()
    n = max(row["n"] or 0, get_meta(conn, "ref_last", 0)) + 1
    set_meta(conn, "ref_last", n)
    return n, f"{ref_prefix(conn)}-{n}"


def assign_refs(conn) -> None:
    """Give a key to this copy's items that have none (items from before 0.5.0), oldest first."""
    rows = conn.execute("SELECT id FROM items WHERE seq IS NULL AND origin = ? "
                        "ORDER BY created_at, rowid", (INSTANCE,)).fetchall()
    for r in rows:
        n, ref = next_ref(conn)
        conn.execute("UPDATE items SET seq = ?, ref = ? WHERE id = ?", (n, ref, r["id"]))
    if rows:
        set_meta(conn, "sync_resend", True)  # a sending copy re-sends its items, now with keys


def set_ref_prefix(conn, prefix: str) -> None:
    prefix = (prefix or "").strip().upper()
    if not REF_PREFIX_RE.fullmatch(prefix):
        raise ValueError("The key prefix must be 1-6 letters or digits, starting with a letter.")
    if prefix == ref_prefix(conn):
        return
    set_meta(conn, "ref_prefix", prefix)
    conn.execute("UPDATE items SET ref = ? || '-' || seq WHERE seq IS NOT NULL AND origin = ?",
                 (prefix, INSTANCE))
    set_meta(conn, "sync_resend", True)  # the receiving copy gets the new keys


def _columns(conn, table) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def _migrate(conn) -> None:
    # 2026-12-29 sync: events received from another copy keep "<origin>:<their id>" so a
    # repeated push is ignored.
    if "remote_id" not in _columns(conn, "events"):
        conn.execute("ALTER TABLE events ADD COLUMN remote_id TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS events_remote ON events(remote_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS items_origin ON items(origin)")
    # 2026-12-30 notepad: free-form working notes per item, local to this copy (never synced).
    if "notepad" not in _columns(conn, "items"):
        conn.execute("ALTER TABLE items ADD COLUMN notepad TEXT NOT NULL DEFAULT ''")
    # 2026-12-30 (0.3.0): "Pertains to" (sensitive context, never synced), and hand-over of items
    # created here for another copy (handover = 'pending' until that copy collects them).
    cols = _columns(conn, "items")
    for col, ddl in (("pertains_to", "TEXT NOT NULL DEFAULT ''"), ("handover", "TEXT NOT NULL DEFAULT ''"),
                     ("handover_error", "TEXT NOT NULL DEFAULT ''")):
        if col not in cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {col} {ddl}")
    # Changes to another copy's items, queued here until that copy collects them.
    conn.execute("""CREATE TABLE IF NOT EXISTS remote_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
        origin TEXT NOT NULL,
        kind TEXT NOT NULL,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending',
        result TEXT NOT NULL DEFAULT '',
        done_at TEXT
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS remote_actions_state ON remote_actions(origin, state)")
    # 0.4.0: a project tag per item, and events replaced or removed here (edited milestones),
    # so the receiving copy can drop its copy of the old event.
    if "project" not in _columns(conn, "items"):
        conn.execute("ALTER TABLE items ADD COLUMN project TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE INDEX IF NOT EXISTS items_project ON items(project)")
    # 0.5.0: short item keys (TM-12), and where assistant-imported changes came from (so the
    # same email or message is never imported twice). Local to this copy, never synced.
    cols = _columns(conn, "items")
    if "seq" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN seq INTEGER")
    if "ref" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN ref TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS items_seq ON items(seq)")
    conn.execute("CREATE INDEX IF NOT EXISTS items_ref ON items(ref)")
    conn.execute("""CREATE TABLE IF NOT EXISTS source_refs (
        ref TEXT PRIMARY KEY,
        item_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS sync_deleted_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id INTEGER NOT NULL,
        item_id TEXT NOT NULL,
        at TEXT NOT NULL
    )""")


def origin_sql(conn, alias: str = "") -> str:
    """SQL condition hiding items synced from another copy, when that's switched on."""
    if not get_meta(conn, "hide_synced", False):
        return ""
    col = f"{alias}.origin" if alias else "origin"
    return f" AND {col} = '{INSTANCE}'"


def get_meta(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def set_meta(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, json.dumps(value)),
    )


def settings(conn: sqlite3.Connection) -> dict:
    return {
        "areas": get_meta(conn, "areas", DEFAULT_AREAS),
        "nudge": {**DEFAULT_NUDGE, **get_meta(conn, "nudge", {})},
        "instance": INSTANCE,
        "hide_synced": get_meta(conn, "hide_synced", False),
        "workdays": {**DEFAULT_WORKDAYS, **get_meta(conn, "workdays", {})},
        "project_colors": get_meta(conn, "project_colors", {}),
        "ref_prefix": ref_prefix(conn),
    }


def backup(conn: sqlite3.Connection, keep: int = 14) -> Path | None:
    """One copy per day in data/backups, newest `keep` kept. Safe while the app runs."""
    folder = DB_PATH.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{DB_PATH.stem}-{today().isoformat()}.db"
    if target.exists():
        return None
    dest = sqlite3.connect(target)
    with dest:
        conn.backup(dest)
    dest.close()
    for old in sorted(folder.glob(f"{DB_PATH.stem}-*.db"))[:-keep]:
        old.unlink()
    return target
