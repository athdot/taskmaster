# Taskmaster: notes for coding agents and contributors

A self-hosted, single-user tracker (FastAPI + SQLite + a vanilla JS page). See README.md
for what it does. Machine-specific notes, if any, are in `CLAUDE.local.md` (git-ignored).

## Layout
- `taskmaster/db.py`: schema, connection, settings in `meta`, timestamps (UTC `...Z` strings; "today" in `TZ`), daily backup.
- `taskmaster/items.py`: all writes. Each write also inserts an `events` row: that log is the source of the stats. Keep it that way.
  Past work: `came_in` + `history` on create, `POST /api/items/{id}/milestones`, `came_in` on PATCH. Backdated events carry `meta.backdated`; `_replay()` then recomputes the item (status, delivered/closed dates, reopen_count, from_status/type of each status event) from events ordered by `at, id`, and raises Invalid (nothing saved) if the history doesn't add up. A date without a time is 9:00 local (`items.DEFAULT_TIME`, `meta.time = false`; before 0.5.1 it was noon with no flag), placed after any later entry the item already has that day (`_day_slot`); with a time, durations are exact.
  Corrections: `PATCH|DELETE /api/items/{id}/events/{event_id}` (status, reopened and note events). **Events are never changed in place**: `_reissue()` inserts a replacement (new id) and `_drop_event()` records the old id in `sync_deleted_events`, so the receiving copy deletes its copy (`deleted_events` in the push, protocol 3). `_replay()` and `rank_reason()` go through `_reissue()` too.
- `taskmaster/workdays.py`: working-day counting (`meta workdays`: areas, holiday preset "" or "us", extra dates). `Calendar.seconds()` / `days_between()` are used by stats, quarter and `items.decorate`; areas not listed count calendar time.
- Projects: `items.project` (free text, ≤ 60 chars). Colors in `meta project_colors` (name → slot 0-7, assigned once by `items.projects()`, slots no area uses first). Synced only with titles (`share.titles`).
- `taskmaster/stats.py`: turnaround = created → first delivered; on me = inbox + active time before first delivery; load = open items at intake.
- `taskmaster/review.py`: weekly review (on the Now page: `items.board` adds `attention` per item) and status report (`meta` keys `last_review_at`, `last_report_at:<area>`); `decision_log()` (every milestone in a period, per item) is used by both reports.
- `taskmaster/quarter.py`: Quarterly review (`/api/quarter?year&q&area`), current vs previous quarter, all from items + events.
- `taskmaster/export_md.py`: Markdown for both reports (`/api/report.md`, `/api/quarter.md`, served as attachments).
- Notepad: `items.notepad` column, `PUT /api/items/{id}/notepad`. Local only: allowed on synced items, never sent (`notepad` events are not in `sync.EVENT_TYPES`, so `outgoing()` skips them). At most one `notepad` event per item per day.
- Item keys (0.5.0): `items.seq` (this copy's number, never reused: `meta ref_last`) and `items.ref` ("TM-12"; prefix `meta ref_prefix`, Settings). Synced items keep the sender's `ref` (optional bare field). `items.resolve()` turns a key or id into an id (`GET /api/items/{key}` accepts both).
- `taskmaster/assist.py` + `scripts/mcp_server.py` (stdlib only, talks HTTP to `/api/assist/*`): context, find, item, preview (applied to an in-memory copy of the DB, nothing saved) and apply. Changes go through items.py/handover.py like the UI; events get `meta.via = "assistant"` (`items.EVENT_TAGS`); applied `source_ref`s are kept in `source_refs` and skipped next time. Local only, never synced. No delete tools.
- Today list (0.5.2): `items.today_list()` / `GET /api/today` (overdue, due today, follow-ups, top of ranking, review dates, inbox; working-day areas left out on days off). Used by `taskmaster/widgets/taskmaster-today.js` (Scriptable widget, no build), served at `/widget/today.js` with the request's base URL filled in (Settings links it).
- `taskmaster/handover.py`: items and milestones entered on the receiving copy for a sending copy (see Design rules).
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
- Sync sends **bare** items: the fields in `BARE_ITEM` / `BARE_EVENT`. Titles and event text (`DETAIL_TYPES`: note, status, reopened, rank) only when the sender opts in (`meta sync_share`, Settings; changing it sets `sync_resend`, so the next push re-sends all and the receiver re-applies the rules). Never `pertains_to`, description, requester, waiting_on, steps or the notepad. The receiver ignores anything else and stores titles/details only if the payload's `share` says so (older senders: never). Don't widen these without making it opt-in.
- Hand-overs (`taskmaster/handover.py`, protocol 2): the receiver queues items (`items.handover = <sender>`, then `<sender>:collected`, read-only) and actions (`remote_actions`) for a sender; the sender collects them in `push_once` (`GET /api/sync/handover`, `POST /api/sync/handover/ack`) before pushing. The sender's next push adopts the item (`handover.adopt`: origin flips, local events and never-synced fields erased). Applied action keys are kept in `meta handover_done:<receiver>` so nothing is applied twice. A sender is registered on first contact (`sync.contact` on `/status` and `/handover`), so an empty sender is a target too. Area owners (`meta area_owner`, receiver Settings): `POST /api/items` without `handover_to` goes to the area's owner; `handover_to: ""` keeps it local.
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
