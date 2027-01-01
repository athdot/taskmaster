# Taskmaster

Taskmaster is a self-hosted, single-user task tracker for work and life. It records every
change to every item, so performance stats come out of normal use: turnaround time, time
spent working vs waiting on others, reopen rate, and how these change with workload.

Main features:

- quick capture of requests from any source, including verbal ones
- a clear owner for the next step of every item
- deliberate deprioritization: parking needs a reason and a review date
- a printable status report for team meetings

![The Now page: active items in priority order, items waiting on others, and the inbox](docs/screenshots/now.png)

<details>
<summary>More screenshots</summary>

An item: journal entries, a notepad that turns lines into steps, and details including
Pertains to.

![An item page](docs/screenshots/item.png)

The quarterly review, compared with the previous quarter, printable or downloadable as
Markdown.

![Quarterly review](docs/screenshots/quarter.png)

</details>

Screenshots show demo data from `scripts/demo_data.py`.

## How it works

Each item is in exactly one state:

| State | Meaning | Next step is with |
| --- | --- | --- |
| Inbox | Captured, not triaged yet | the owner (to triage) |
| Active | Being worked on | the owner |
| Waiting | Handed off to a named person | that person |
| Parked | Set aside on purpose, with a reason and a review date | nobody until the review date |
| Delivered | Handed over. Can be reopened; reopens are counted in the stats | – |
| Dropped | Not going to be done (needs a reason; kept in the history) | – |

### Features

- **Item keys.** Every item gets a short key such as `TM-12`, shown on its card and page.
  Search for a key, open `#/item/TM-12`, or give it to an assistant. The prefix is set in
  Settings; give each copy its own (items synced from another copy keep that copy's key).
- **AI assistant (MCP).** An MCP server lets Claude Desktop, or another MCP client, read
  Taskmaster and propose new items, milestones, journal entries and steps, for example from
  email, chats and meeting transcripts. See [AI assistant (MCP)](#ai-assistant-mcp).
- **Intake** (`+ New` or the `N` key): title, project, Pertains to (ticket, product or
  client), area, requester, source (verbal, email, chat, …), size, due date, notes and steps.
- **Projects.** An optional project tag groups related items. Each project keeps one color
  (changeable in Settings), shown as a pill and a colored edge on its cards. Lists where
  priority doesn't apply are grouped by project: waiting, inbox and parked on the Now page,
  the reports and the All page (with a project filter).
- **Optional due dates.** An item's position in the ranking sets its priority, and nudges
  keep it from going stale. A due date adds "due soon" and "overdue" flags.
- **Past work.** In the `+ New` form, *Already happened? Log past work* takes the date the
  item was received, followed by dated milestones:
  - hand-offs, resumes and reopens
  - deliveries, parks and drops
  - notes

  On an existing item, *+ Past milestone* adds one later, and *Received* can be set to an
  earlier date. Stats treat backdated entries the same as live ones, including the workload
  at intake. The history marks them "logged later".

  Every date can take an optional time. A date alone counts as 9:00 am that day (placed after
  anything the item already has later that day); with times, durations are exact: received
  at 5 pm and delivered at 9 am the next day is 16 hours, not a day.
- **Corrections.** *Edit* on any milestone or journal entry in an item's history changes its
  type, date, reason, hand-off or review date, or removes it. The whole history is checked
  again; nothing is saved if it no longer adds up. Corrections reach a receiving copy at the
  next sync.
- **Working days.** In the areas chosen in Settings, day counts (turnaround, active and
  waiting time, "updated 3d ago", the nudges) leave out weekends and holidays: US federal
  holidays, none, and any extra days off. Other areas count calendar days.
- **Ranking.** Drag the handle (⋮⋮) on the Now page. There is one order across all open
  items. Each move can carry an optional reason, which appears in the status report.
- **Journal entries** on any item: dated progress updates, shown in the history and the
  status report. An entry counts as an update.
- **Notepad** on every item: free-form working notes (meeting notes, open questions,
  changes to make), saved automatically. *Add selected lines as steps* turns selected lines
  into checklist steps. The notepad is searchable, local to its copy and never synced.
- **Nudges.** Items without an update are flagged after a set number of days:
  - inbox: 2
  - top 3 active: 3
  - other active: 7
  - waiting: 5 (a reminder to follow up)

  These limits can be changed in Settings or per item.
- **Now** is the working view: everything open, active items in priority order, plus the
  parked items with their review dates. It also holds the **weekly review**: a bar shows how
  many items need a decision, and *Review them* narrows the page to those, each card saying
  why:
  - parked items whose review date has arrived
  - the inbox (not triaged yet)
  - active items without a recent update, and waiting items due a follow-up
  - items due within 7 days

  That view also lists what was delivered since the last review, and *Mark review done*.
- **Status report** for team meetings, filtered to one area (Work by default). It covers:
  - what was delivered
  - work in progress, in priority order
  - who each waiting item is with, and for how long
  - the decision log: every milestone in the period, item by item (hand-offs, resumes,
    deliveries, reopens, priority changes, parking and drops), with reasons
  - new requests

  It prints to PDF. *Mark as reported* starts the next report from that point.
- **Quarterly review**: one calendar quarter compared with the previous one:
  - items received and delivered, median turnaround and active time, share of time waiting
  - month-by-month counts
  - breakdowns by area, requester, size and project
  - every delivered item, with its turnaround
  - the decision log for the quarter
  - what is still open or carried into the next quarter
  Both are in the *Stats* menu, next to the stats page.
- **Print and Markdown**: both reports print to PDF and download as Markdown (for sharing,
  or as input to an LLM). The Markdown is also available directly:
  `/api/report.md?area=Work&since=2026-12-01` and `/api/quarter.md?year=2026&q=4&area=Work`.
- **Stats:**
  - items delivered
  - median turnaround (received → first delivered)
  - median active time
  - share of time spent waiting on others
  - reopen rate
  - items in vs delivered per week
  - turnaround by workload at intake (the number of open items at the time, split into
    thirds of the observed range)
  - breakdowns by size, requester, area and source

## Running

With Docker:

```bash
git clone <repository-url> taskmaster && cd taskmaster
docker compose up -d --build
```

Without Docker, with Python 3.12+ and [uv](https://docs.astral.sh/uv/):

```bash
uv sync --no-dev
uv run uvicorn taskmaster.app:app --port 8000
```

The app is then at http://localhost:8000. Settings can be put in a `.env` file in the
repository folder (see `.env.example`); the app reads it on start.

### Start at login (without Docker)

```bash
cp .env.example .env        # then edit: instance name, port, sync settings
python3 scripts/autostart.py install
```

Taskmaster then starts whenever you log in, on http://127.0.0.1:8000 (localhost only), and
is restarted if it crashes. It uses a LaunchAgent on macOS, a systemd user service on Linux,
and a hidden launcher in the Startup folder on Windows. Other commands: `status`,
`restart` (after an update), `stop`, `start` and `uninstall`. The log is in
`data/logs/taskmaster.log`.

- **Data:** stored in `data/taskmaster.db` (SQLite).
- **Backups:** a copy is made daily in `data/backups/`, and the last 14 are kept.
- **Export:** `/api/export` returns all data as JSON.

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `TASKMASTER_DB` | `data/taskmaster.db` | Database file |
| `TASKMASTER_INSTANCE` | `personal` | Name of this copy (e.g. `work`, `personal`); stored on each item |
| `TZ` | System time zone (`UTC` in Docker) | Time zone for "today", e.g. `America/New_York` |
| `TASKMASTER_PORT` | `8000` | Host port (Docker) |

Areas (default: Work, Study, Projects, Home, Personal) and nudge intervals are set in
Settings.

**There is no authentication.** The Docker setup listens on localhost only. For access
from other devices, put it behind an access-controlled layer: a VPN such as Tailscale or
WireGuard, or a reverse proxy with authentication. Do not expose it directly to the
internet. Machine-specific Compose settings (proxy labels, networks) belong in a
`compose.override.yml`, which Compose merges automatically and git ignores.

## Updating

```bash
git pull
python3 scripts/autostart.py restart    # with autostart (it installs new dependencies itself)
```

Without autostart, run `uv sync --no-dev` and restart the app; with Docker, run
`docker compose up -d --build`. Data and settings are kept: on start, the database is upgraded in
place (changes only ever add to it), and a daily backup is in `data/backups/`.

Copies don't need to be updated together. Each copy shows its version in Settings, and
sync between different versions keeps working:

- The receiving copy accepts changes from older and newer senders. It ignores fields and
  history entries it doesn't know, and fills in fields an older sender leaves out.
- If a change ever makes an old copy incompatible, Settings on that copy says **Update
  needed**. Its changes are kept and sent once it's updated. Otherwise updating is optional.

## Sync between two copies (optional)

Two copies can be linked, for example one on a work computer and one on a home server, so
that the home copy shows all items. Sync is **one way**.

The sending copy pushes only the **outline** of its items:

- area, status, size, and due and park dates
- timestamps, reopen count and workload at intake
- the status events the stats are computed from

Two switches in the sending copy's Settings add more, both off by default:

- **Also share titles** (and project names)
- **Also share journal entries** and the reasons given for status and priority changes

Never sent, whatever the switches say: **Pertains to** (a field for the sensitive context of
an item, such as a ticket, product or client), description, requester, names in hand-offs,
steps and the notepad (see `BARE_ITEM`, `BARE_EVENT` and `DETAIL_TYPES` in
`taskmaster/sync.py`). The receiving copy can still use the items for planning and stats.
Turning a switch off removes what was shared at the next sync. On the receiving copy, synced
items:

- are read-only, but can be ranked
- are labelled "Synced"
- can be hidden everywhere with one switch in Settings

### Adding work for the sending copy from the receiving one

The receiving copy (for example, the one reachable from a phone) can't reach the sending
copy, so the sending copy **collects** what was entered for it on each sync:

- **Area owners:** in the receiving copy's Settings, each area can be owned by a sending
  copy (for example, Work by the work copy). New items in that area then go to that copy
  automatically. Each copy's items appear together on the receiving copy.
- **New items:** in **+ New**, "Saved in" follows the area's owner and can be changed for a
  single item. An item for another copy is stored with all its fields and stays editable
  until that copy collects it. It is then created there with
  its full history, and the receiving copy keeps only what the sharing switches allow.
- **Milestones and journal entries** for a synced item: "+ Milestone or journal entry" on its
  page. They are applied in the sending copy as dated milestones (dated when entered). If one
  can't be applied, for example because the item was delivered in the meantime, the item page
  shows why.

Collecting needs version 0.3.0 or later on both copies; older copies keep syncing as before.

```
sending copy --GET /api/sync/status, GET /api/sync/handover, POST /api/sync/push--> receiving copy
             (directly, or through any proxy that forwards to /api/sync/)
```

1. Generate a token: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
2. **Receiving copy:** set `TASKMASTER_SYNC_TOKEN` in `.env` (see `.env.example`). A copy
   with a token and no sync URL receives.
3. **Sending copy:** use the same token, a different instance name and the receiver's URL.
   A copy with a sync URL only sends; it never accepts pushes.

   ```bash
   TASKMASTER_INSTANCE=work \
   TASKMASTER_SYNC_URL=http://home-server:8000/api/sync \
   TASKMASTER_SYNC_TOKEN=<same token> \
   uv run uvicorn taskmaster.app:app --port 8000
   ```

   When a proxy is called by IP address but routes by hostname, set `TASKMASTER_SYNC_HOST`
   to the hostname it expects.

How sync runs:

- **Schedule:** every `TASKMASTER_SYNC_EVERY` seconds (default 300), the sender asks the
  receiver for its position (`GET /status`). It then sends the remaining changes in batches
  (`POST /push`).
- **Repeats are safe:** events carry their ids, so pushing the same change twice changes
  nothing.
- **Offline:** if the receiver is unreachable, the sender keeps its changes and retries
  later.
- **Settings page:** shows the last sync, pending changes and the last error, with a
  *Sync now* button.
- **Deletes:** deleting an item on the sender also deletes it on the receiver.

A proxy in front of the receiver should forward only `/api/sync/` (and `/api/health` for
health checks). The rest of the API is unauthenticated.

## AI assistant (MCP)

`scripts/mcp_server.py` is a small [MCP](https://modelcontextprotocol.io) server (Python 3.8+,
standard library only) for Claude Desktop or any MCP client. It runs on the same machine as
Taskmaster and talks to it at `http://127.0.0.1:<TASKMASTER_PORT>` (or `TASKMASTER_URL`).

**Setup** (Taskmaster running, e.g. with `scripts/autostart.py`):

```bash
python3 scripts/mcp_server.py install   # adds "taskmaster" to Claude Desktop's config (backup kept)
python3 scripts/mcp_server.py check     # confirms it can reach Taskmaster
```

Then quit Claude Desktop completely and reopen it. `python3 scripts/mcp_server.py config`
prints the entry instead, for adding it by hand or to another client.

**Tools**

| Tool | What it does |
| --- | --- |
| `taskmaster_context` | Areas, projects, people, today's date, and every open item |
| `find_items` | Search open and closed items by words or key |
| `get_item` | One item with its dated history |
| `preview_changes` | Dry run of a batch of changes: keys, possible duplicates, errors. Saves nothing |
| `apply_changes` | Applies the changes the owner confirmed |

A change is one of: `create` (with the date received and past milestones), `milestone` (on an
existing item: active, waiting, delivered, parked, dropped, or a journal `note`), `update`
(fields), or `step`. There is also a `catch_up` prompt ("go through my messages since…").

**How it stays sensible**

- The server tells the assistant to match each finding to an existing item before creating
  one, to use the date things happened, and to put sensitive specifics in Pertains to.
- Changes are previewed and shown to the owner before anything is saved.
- Each change carries a `source_ref` (the email, message or meeting it came from). A ref that
  was applied before is skipped, so importing the same week twice adds nothing.
- Imported entries are marked "imported" in History and can be corrected or removed like any
  other. There are no delete tools.
- On a receiving copy, the same rules as the UI apply: new items follow area owners, and
  milestones on synced items are queued for their copy.

What the assistant reads (email, chats) is between the assistant and those services;
Taskmaster only receives the changes it proposes. Check that the assistant is approved for
that data.

## Today widget (iPhone)

`GET /api/today` lists what matters most today, in this order: overdue, due today,
follow-ups due, the top of the ranking, parked items whose review date has arrived, then the
inbox (`?limit=`, default 12). Areas that count working days (Settings) are left out on
weekends, holidays and extra days off.

Taskmaster serves a Home Screen widget for [Scriptable](https://scriptable.app) (free, iOS)
at `/widget/today.js`, with its own address already filled in (source:
`taskmaster/widgets/taskmaster-today.js`). Settings → *iPhone widget* links to it.

1. On the phone, open `<Taskmaster address>/widget/today.js` and copy all of it.
2. In Scriptable, create a script and paste it in.
3. Add a Scriptable widget (small, medium or large) to the Home Screen and, in *Edit
   Widget*, choose the script. *Parameter*, if set, overrides the address.

The phone must be able to reach that address (same network or VPN). The widget refreshes
about every 30 minutes; when Taskmaster can't be reached it keeps the last list and says
"offline". Tapping a row opens that item. Titles appear on the Home Screen.

## Data privacy & security

Taskmaster is built to keep data on the machine it runs on.

**Storage**

- All data is in one SQLite file, `data/taskmaster.db`, with daily copies in `data/backups/`
  (the last 14 are kept). Nothing is stored anywhere else.
- The files are not encrypted by the app. Use full-disk encryption (FileVault, BitLocker,
  LUKS) on machines that hold sensitive work data.
- Deleting an item removes it and its history from the database. It remains in the backups
  until they rotate out (at most 14 days); delete those files to remove it sooner.
- `/api/export` and the Markdown downloads contain whatever they show; treat them like the
  database itself.

**Network**

- No telemetry, analytics or update checks. The page loads no external scripts, fonts or
  images. The only outgoing connection is sync, and only when `TASKMASTER_SYNC_URL` is set.
- There is no login. By default the app listens on `127.0.0.1` (localhost) only. To reach it
  from other devices, put it behind a VPN (e.g. Tailscale, WireGuard) or a reverse proxy with
  authentication; never expose it directly to the internet.
- The server's access log records request paths, including search terms (`/api/items?q=`).

**Sync between copies**

- Off unless configured, and one way only: a copy either sends or receives, never both.
- Every sync request needs the shared token (`TASKMASTER_SYNC_TOKEN`). The token is sent as
  a bearer header, so use HTTPS or a private network between the copies. Keep it in `.env`
  (git-ignored) and use a long random value.
- By default, only the outline of an item leaves the sending copy: area, status, size,
  dates and status changes. Titles and journal text are added only if switched on in the
  sending copy's Settings.
- Never sent, in any configuration: Pertains to, description, requester, names in hand-offs,
  steps and the notepad. The receiving copy also discards any field it doesn't expect.
- Items and milestones entered on the receiving copy for the sending copy are stored there
  in full until the sending copy collects them. After that, the receiving copy keeps only
  the shareable part (its backups may still hold the full entry for up to 14 days).

**Recommended for work data**

- Put identifying details (ticket numbers, client or product names) in **Pertains to**,
  which stays on the copy where it was entered.
- Leave title sharing off unless titles are free of confidential details.
- Check the employer's policy before syncing work items to a personal device.

## Development

```bash
uv sync
uv run pytest
TASKMASTER_DB=/tmp/demo.db uv run python scripts/demo_data.py   # sample data
TASKMASTER_DB=/tmp/demo.db uv run uvicorn taskmaster.app:app --reload
```

The backend (`taskmaster/`) uses FastAPI and SQLite. The UI (`taskmaster/static/`) is a
single page of plain JavaScript with no build step.

## Roadmap

- **Done:**
  - intake, states and the event log
  - journal entries, notepad, steps, ranking and parking
  - weekly review, status report, quarterly review and stats
  - past work
  - one-way sync between copies, with optional title sharing and hand-overs
  - item keys and an MCP server for AI assistants
- **Ideas:**
  - push notifications (e.g. ntfy) for new items and nudges
  - calendar import for due dates

## License

MIT. See [LICENSE](LICENSE).
