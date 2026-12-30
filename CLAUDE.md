# Taskmaster: notes for coding agents and contributors

A self-hosted, single-user tracker (FastAPI + SQLite + a vanilla JS page). See README.md
for what it does. Machine-specific notes, if any, are in `CLAUDE.local.md` (git-ignored).

## Layout
- `taskmaster/db.py`: schema, connection, settings in `meta`, timestamps (UTC `...Z` strings; "today" in `TZ`), daily backup.
- `taskmaster/items.py`: all writes. Each write also inserts an `events` row: that log is the source of the stats. Keep it that way.
  Past work: `came_in` + `history` on create, `POST /api/items/{id}/milestones`, `came_in` on PATCH. Backdated events carry `meta.backdated`; `_replay()` then recomputes the item (status, delivered/closed dates, reopen_count, from_status/type of each status event) from events ordered by `at, id`, and raises Invalid (nothing saved) if the history doesn't add up. A date-only time is noon local; "today" means now. Single milestones can't be deleted yet: delete and re-log the item.
- `taskmaster/stats.py`: turnaround = created → first delivered; on me = inbox + active time before first delivery; load = open items at intake.
- `taskmaster/review.py`: weekly review and sync report (`meta` keys `last_review_at`, `last_report_at:<area>`).
- `taskmaster/quarter.py`: Quarter at a Glance (`/api/quarter?year&q&area`), current vs previous quarter, all from items + events.
- `taskmaster/export_md.py`: Markdown for both reports (`/api/report.md`, `/api/quarter.md`, served as attachments).
- Notepad: `items.notepad` column, `PUT /api/items/{id}/notepad`. Local only: allowed on synced items, never sent (`notepad` events are not in `sync.EVENT_TYPES`, so `outgoing()` skips them). At most one `notepad` event per item per day.
- `taskmaster/sync.py`: one-way sync between copies. Receiver `/api/sync/status|push` (bearer token); sender loop when `TASKMASTER_SYNC_URL` is set; `/api/outbox` = this copy's sync state for Settings. A copy with a sync URL sends and never receives.
- `taskmaster/app.py`: FastAPI routes under `/api`, serves `static/`.
- `taskmaster/static/`: one-page UI, hash routes, no build step.
- `scripts/demo_data.py`: fake data, refuses to run unless TASKMASTER_DB contains "demo".
- `scripts/autostart.py`: start at login (macOS LaunchAgent, systemd user service, Windows Startup VBS). Standard library only (Python 3.8+). Runs `uv run --no-dev --frozen uvicorn ... --host 127.0.0.1`. Settings come from `.env`, read by `taskmaster.load_env_file()` on import (existing env vars win; tests disable it via `TASKMASTER_ENV_FILE=""` in conftest).

## Run / test
- `uv run pytest` (tests in `tests/`).
- `docker compose up -d --build` serves on 127.0.0.1:8000. Deployment-specific settings go in `compose.override.yml` (git-ignored).
- Never commit `data/`, `.env`, `compose.override.yml` or `CLAUDE.local.md`.

## Design rules
- Sync sends **bare** items only: the fields in `BARE_ITEM` / `BARE_EVENT`, never titles, descriptions, notes, names or steps. The receiver also ignores anything else. Don't widen these without making it opt-in.
- Synced items are read-only on the receiver (`items._own`), rankable, and hideable (`meta.hide_synced`, applied via `db.origin_sql`).
- Pushes are idempotent: events stored with `remote_id = "<origin>:<id>"` (unique). Cursor per origin in `meta sync_in:<origin>`. If a sender's DB is reset, its event ids restart: clear `sync_in:<origin>` on the receiver first.
- `/api/health` stays unauthenticated and fast (proxies poll it).
- **Mixed versions must keep working** (a sending copy may be months behind). See the rules at `sync.PROTOCOL`:
  - The receiver tolerates unknown fields and event types (skips them, cursor moves on) and defaults missing optional item fields (`ITEM_DEFAULTS`). Never make a new field required on the receiver.
  - New synced fields or event types: add them as optional; old receivers ignore them.
  - Bump `PROTOCOL` / raise a `MIN_*_PROTOCOL` only when an old peer would store wrong data. That shows "Update needed" in Settings (HTTP 426); say so in the release notes.
  - DB migrations (`db._migrate`) only add (columns, indexes), are idempotent, and never rewrite data. `tests/test_compat.py` covers an old DB and old/new payloads.
  - Bump `__version__` (taskmaster/__init__.py) and pyproject `version` together.
- No login: the app assumes localhost or a private network. Keep it that way in docs and defaults.
