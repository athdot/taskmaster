# Taskmaster

A self-hosted tracker for everything on your plate (work, school, side projects, home)
that also measures how you're doing. Every change is logged, so the stats come out on
their own: turnaround, time the ball was with you vs with someone else, reopen rate, and
how all of that shifts when you're busy.

It's built for one person: requests that arrive in a hallway or a chat get captured in
seconds, every item always says whose move it is, setting something aside is a decision
with a date, and a sync report shows your manager what moved and why.

## How it works

**Every item is in one state, and it's always clear whose move it is.**

| State | Meaning | Whose move |
| --- | --- | --- |
| Inbox | Captured, not sorted yet | you (to decide) |
| On me (active) | You're working on it | you |
| Waiting | Handed off: you're waiting on a named person | them |
| Parked | Set aside **on purpose**: needs a reason and a date to look at it again | nobody until that date |
| Delivered | Handed over. Can be reopened, which counts in your stats | – |
| Dropped | Decided not to do it (needs a reason; kept in history) | – |

- **Intake** (`+ New` or press `N`): what, area, who asked, how it came in (verbal, email,
  chat…), size, due date, notes, steps. About 10 seconds for a verbal request.
- **Due dates are optional.** Most work has none: its place in the ranking says when it
  gets done, and the nudges make sure it doesn't go quiet. A due date only adds the
  "due soon / overdue" flags.
- **Past work**: in `+ New`, open *Already happened? Log past work*: the date it came in,
  then what happened since (handed off to…, on me again, delivered, reopened, parked,
  dropped, notes), each with its date. On any item, *+ Past milestone* adds one later, and
  *Came in* can be moved earlier. Stats count these dates as if they'd been logged live
  (load at intake is counted as it was then). Marked "logged later" in the history.
- **Ranking**: drag ⋮⋮ on the Now page. One order across everything open. After a move
  it asks *why* (optional); reasons show in the sync report.
- **Notes** on any item ("committed part 1, still on the tests"). A note counts as an update.
- **Nudges**: an item with no update for a while is flagged (defaults: inbox 2 days,
  top 3 on you 3 days, the rest 7, waiting 5 = follow up). Settings, or per item.
- **Weekly review**: parked items that came back, inbox, items gone quiet, follow-ups,
  due in 7 days, delivered since last review.
- **Sync report**: for a team sync, filtered to one area (Work by default): delivered,
  in progress in priority order, waiting on whom and for how long, priority decisions
  (re-ranks, parks, drops, reopens) with reasons, new requests. Print / PDF works.
  *Mark as reported* makes the next one start from now.
- **Stats**: delivered count, median turnaround (came in → first delivered), median time
  on you, share of time spent waiting on others, reopen rate, in vs out per week, and
  turnaround split by how busy you were when the item came in (number of open items at
  intake, split into thirds of your own range). Also by size, requester, area and source.

## Run it

With Docker:

```bash
git clone <this repo> taskmaster && cd taskmaster
docker compose up -d --build
```

Without Docker, with Python 3.12+ and [uv](https://docs.astral.sh/uv/):

```bash
uv sync --no-dev
uv run uvicorn taskmaster.app:app --port 8000
```

Then open http://localhost:8000. Data goes in `data/taskmaster.db` (SQLite). A copy is
made daily in `data/backups/` (last 14 kept). `/api/export` downloads everything as JSON.

| Setting (environment) | Default | |
| --- | --- | --- |
| `TASKMASTER_DB` | `data/taskmaster.db` | database file |
| `TASKMASTER_INSTANCE` | `personal` | name of this copy (e.g. `work`, `personal`); stored on each item |
| `TZ` | the machine's zone (`UTC` in Docker) | what "today" means, e.g. `America/New_York` |
| `TASKMASTER_PORT` | `8000` | host port (Docker) |

Areas (Work, Study, Projects, Home, Personal) and nudge times are changed in Settings.

**There's no login.** The Docker setup listens on localhost only. To reach it from other
devices, put it behind something that controls access: a VPN such as Tailscale or
WireGuard, or a reverse proxy with authentication. Don't expose it to the internet as is.
Machine-specific Compose settings (proxy labels, networks) go in a `compose.override.yml`,
which Compose merges automatically and git ignores.

## Sync between two copies (optional)

Say you keep one copy on a work laptop and one at home, and want the home copy to show
everything. Sync is **one way**: the sending copy pushes the **outline** of its items
(area, status, size, due/park dates, timestamps, reopen count, load at intake, and the
status events behind the stats), never titles, descriptions, notes, names or steps (see
`BARE_ITEM` / `BARE_EVENT` in `taskmaster/sync.py`). So work details stay on the work
machine, while the home copy can still plan your time and count the work in your stats.
There, synced items are read-only (you can still rank them), marked 🔒, and can be hidden
everywhere with one switch in Settings.

```
sending copy --GET /api/sync/status, POST /api/sync/push--> receiving copy
             (directly, or through any proxy that forwards to /api/sync/)
```

1. Make a token: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
2. **Receiving copy:** put it in `.env` as `TASKMASTER_SYNC_TOKEN` (see `.env.example`).
   A copy with a token and no sync URL receives.
3. **Sending copy:** the same token, a different instance name and the receiver's URL.
   A copy with a sync URL only sends; it never accepts pushes.

   ```bash
   TASKMASTER_INSTANCE=work \
   TASKMASTER_SYNC_URL=http://home-server:8000/api/sync \
   TASKMASTER_SYNC_TOKEN=<same token> \
   uv run uvicorn taskmaster.app:app --port 8000
   ```

   If you have to call a proxy by IP address while it routes by hostname, set
   `TASKMASTER_SYNC_HOST` to the hostname it expects.

Every `TASKMASTER_SYNC_EVERY` seconds (default 300) the sender asks the receiver how far
it got (`GET /status`) and sends the rest in batches (`POST /push`). Events carry their id,
so a repeated push changes nothing. When the receiver can't be reached (laptop away from
home, receiver down), the sender keeps its changes and tries again later. Settings shows
the last sync, what's waiting, the last error, and a *Sync now* button. Deleting an item
on the sender deletes it on the receiver too.

If you put a proxy in front of the receiver, forward only `/api/sync/` (plus `/api/health`
for health checks): everything else in the API is unauthenticated.

## Develop

```bash
uv sync
uv run pytest
TASKMASTER_DB=/tmp/demo.db uv run python scripts/demo_data.py   # fake data to look at
TASKMASTER_DB=/tmp/demo.db uv run uvicorn taskmaster.app:app --reload
```

FastAPI + SQLite backend (`taskmaster/`), one-page vanilla JS UI (`taskmaster/static/`), no build step.

## Roadmap

- **Built:** intake, states, event log, notes, steps, ranking, parking, weekly review,
  sync report, stats, past work, one-way sync between copies.
- **Ideas:** phone notifications (e.g. ntfy) for new items and nudges; calendar import for
  due dates; automatic intake from email or chat.

## License

MIT: see [LICENSE](LICENSE).
