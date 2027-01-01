#!/usr/bin/env python3
"""Taskmaster MCP server: lets an AI assistant (Claude Desktop, or any MCP client) read this copy
of Taskmaster and propose changes to it: new items, milestones, journal entries, steps.

It talks to the running Taskmaster at http://127.0.0.1:<TASKMASTER_PORT from .env, else 8000>
(or TASKMASTER_URL), so the data never leaves the machine through this server. Standard library
only (Python 3.8+), so the system python3 can run it.

    python3 scripts/mcp_server.py            # serve over stdio (what the MCP client runs)
    python3 scripts/mcp_server.py check      # is Taskmaster reachable? what would the assistant see?
    python3 scripts/mcp_server.py config     # the entry for claude_desktop_config.json
    python3 scripts/mcp_server.py install    # add that entry to Claude Desktop's config (backup kept)
"""

import json
import os
import platform
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
NAME = "taskmaster"
PROTOCOLS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]


def env_file_value(key, default=""):
    path = REPO / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("export "):
                line = line[7:]
            if line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key:
                return v.strip().strip("\"'")
    return default


def base_url():
    url = os.environ.get("TASKMASTER_URL") or env_file_value("TASKMASTER_URL")
    if url:
        return url.rstrip("/")
    port = os.environ.get("TASKMASTER_PORT") or env_file_value("TASKMASTER_PORT", "8000")
    return f"http://127.0.0.1:{port}"


class ApiError(Exception):
    pass


def api(method, path, body=None, query=None):
    url = base_url() + path
    if query:
        url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v not in (None, "")})
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode() or "null")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode()).get("detail")
        except Exception:
            detail = e.reason
        raise ApiError(f"Taskmaster answered {e.code}: {detail}") from None
    except (urllib.error.URLError, OSError) as e:
        raise ApiError(f"Taskmaster isn't reachable at {base_url()} ({getattr(e, 'reason', e)}). "
                       "Is it running? On this machine: python3 scripts/autostart.py status") from None


# What the assistant is told -----------------------------------------------------------------

INSTRUCTIONS = """\
Taskmaster is the owner's tracker of work and personal commitments. Items have a key (e.g. TM-12),
an area, a status (inbox, active, waiting, parked, delivered, dropped) and a history of dated
milestones. Stats (turnaround, time waiting on others, reopen rate) are computed from that history,
so dates matter: use the date something happened (the email's or meeting's date), never today's
date for past events. Give the time too when the source has it (YYYY-MM-DDTHH:MM, local time):
a date alone counts as 9:00 am, so durations under a day are only exact with times.

How to work with it:
1. Call taskmaster_context first: areas, projects, people, and every open item.
2. For each request, hand-off, delivery or follow-up you find in the owner's email, chats or
   meetings, decide whether it belongs to an existing item. Search with find_items using
   distinctive words (people, product, ticket, client) and check open AND recently closed items.
   Prefer a milestone on the existing item. Create a new item only for a distinct piece of work
   no item covers. Someone coming back about delivered work = an "active" milestone on that item
   (it reopens it), not a new item.
3. Titles are generic and descriptive ("Quarterly reserve analysis refresh"). Client, deal,
   product, ticket or other sensitive specifics go in pertains_to, never in the title.
4. Give every change a source_ref: a stable id of the message it came from (email message id,
   Teams message link, meeting id + date). Taskmaster skips a source_ref it has already applied,
   so re-running the same period is safe.
5. Only record what the sources show. A hand-off ("waiting") needs waiting_on (who has it now).
   A new item starts as inbox (not triaged) or active; later states go in its milestones.
6. Call preview_changes with the whole batch. Show the owner a short table: new or existing (key),
   title, what happens, date, and the source. Point out possible_duplicates and errors. Ask for
   confirmation, then call apply_changes with exactly the confirmed changes. Never apply without
   the owner's confirmation in this conversation.
"""

CHANGE = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["create", "milestone", "update", "step"],
                   "description": "create: a new item. milestone: something that happened on an existing item "
                                  "(or a journal entry). update: change fields of an existing item. step: add a "
                                  "checklist step to an existing item."},
        "item": {"type": "string", "description": "milestone/update/step: the item's key, e.g. TM-12."},
        "source_ref": {"type": "string", "description": "Stable id of the email, message or meeting this "
                                                        "comes from. Already-applied refs are skipped."},
        "title": {"type": "string", "description": "create: generic, descriptive title (no sensitive specifics)."},
        "area": {"type": "string", "description": "create: one of the areas from taskmaster_context."},
        "project": {"type": "string", "description": "create: project tag (reuse an existing one if it fits)."},
        "pertains_to": {"type": "string", "description": "create: sensitive context (client, deal, product, "
                                                         "ticket). Never synced to other copies."},
        "description": {"type": "string"},
        "requester": {"type": "string", "description": "create: who asked for it."},
        "source": {"type": "string", "enum": ["verbal", "email", "chat", "meeting", "ticket", "self", "other"]},
        "size": {"type": "string", "enum": ["S", "M", "L", "XL"]},
        "due": {"type": "string", "description": "YYYY-MM-DD, only if a deadline was stated."},
        "received": {"type": "string", "description": "create: date the request came in (YYYY-MM-DD, or "
                                                      "YYYY-MM-DDTHH:MM local time)."},
        "status": {"type": "string", "enum": ["inbox", "active"], "description": "create: starting state."},
        "milestones": {"type": "array", "description": "create: what happened since it came in, oldest first.",
                       "items": {"type": "object", "properties": {
                           "type": {"type": "string",
                                    "enum": ["active", "waiting", "delivered", "parked", "dropped", "note"]},
                           "date": {"type": "string"}, "note": {"type": "string"},
                           "waiting_on": {"type": "string"}, "park_until": {"type": "string"}},
                           "required": ["type", "date"]}},
        "steps": {"type": "array", "items": {"type": "string"}, "description": "create: checklist steps."},
        "note": {"type": "string", "description": "create: first journal entry. milestone: the journal text, "
                                                  "or the reason for a parked/dropped/delivered milestone."},
        "type": {"type": "string", "enum": ["active", "waiting", "delivered", "parked", "dropped", "note"],
                 "description": "milestone: active = work (re)started or it came back to the owner; waiting = "
                                "handed off (needs waiting_on); delivered; parked (needs note, park_until); "
                                "dropped (needs note); note = journal entry."},
        "date": {"type": "string", "description": "milestone: when it happened (YYYY-MM-DD or "
                                                  "YYYY-MM-DDTHH:MM). Leave out only for 'now'."},
        "waiting_on": {"type": "string"},
        "park_until": {"type": "string", "description": "YYYY-MM-DD review date."},
        "fields": {"type": "object", "description": "update: fields to change (title, area, project, pertains_to, "
                                                    "description, requester, source, size, due, received)."},
        "text": {"type": "string", "description": "step: the step's text."},
    },
    "required": ["action"],
}

TOOLS = [
    {"name": "taskmaster_context",
     "description": "Start here. This copy's areas, projects, people, today's date and time zone, the key "
                    "prefix, and every open item (plus items closed in the last 30 days).",
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"title": "Taskmaster overview", "readOnlyHint": True, "openWorldHint": False}},
    {"name": "find_items",
     "description": "Search items (open and closed) by words in the title, pertains_to, project, requester, "
                    "waiting_on, description or notepad, or by key. Best matches first. Use it before creating "
                    "an item, to find the existing one.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Words or a key (TM-12)."},
         "status": {"type": "string", "description": "Optional, comma-separated statuses."},
         "area": {"type": "string"}, "project": {"type": "string"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 100}}},
     "annotations": {"title": "Find items", "readOnlyHint": True, "openWorldHint": False}},
    {"name": "get_item",
     "description": "One item in full: fields, notepad, steps, and its dated history (which entries were "
                    "imported, and from which source refs).",
     "inputSchema": {"type": "object", "properties": {"key": {"type": "string", "description": "e.g. TM-12"}},
                     "required": ["key"]},
     "annotations": {"title": "Get item", "readOnlyHint": True, "openWorldHint": False}},
    {"name": "preview_changes",
     "description": "Dry run of a batch of changes (up to 50): what each would do, the key a new item would "
                    "get, possible duplicates, already-imported source refs, and errors. Saves nothing. Show "
                    "the result to the owner and get confirmation before apply_changes.",
     "inputSchema": {"type": "object", "properties": {"changes": {"type": "array", "items": CHANGE}},
                     "required": ["changes"]},
     "annotations": {"title": "Preview changes", "readOnlyHint": True, "openWorldHint": False}},
    {"name": "apply_changes",
     "description": "Apply a batch of changes the owner confirmed (same format as preview_changes). Each change "
                    "is applied on its own; results say ok, skipped (already imported) or error.",
     "inputSchema": {"type": "object", "properties": {"changes": {"type": "array", "items": CHANGE}},
                     "required": ["changes"]},
     "annotations": {"title": "Apply changes", "readOnlyHint": False, "destructiveHint": False,
                     "idempotentHint": True, "openWorldHint": False}},
]

PROMPTS = [
    {"name": "catch_up",
     "description": "Go through recent email, Teams messages and meetings and bring Taskmaster up to date.",
     "arguments": [{"name": "since", "description": "Start date (YYYY-MM-DD). Default: 7 days ago.",
                    "required": False},
                   {"name": "focus", "description": "Optional: a project, person or topic to limit it to.",
                    "required": False}]},
]


def prompt_text(args):
    since = (args or {}).get("since") or "7 days ago"
    focus = (args or {}).get("focus")
    return (f"Bring Taskmaster up to date from my work email, Teams chats and channel messages, and meeting "
            f"transcripts since {since}" + (f", limited to {focus}" if focus else "") + ". "
            "Look for: new requests made to me, things I handed off or am waiting on, things I delivered, "
            "work that came back to me, decisions to park or drop something, and notes worth keeping. "
            "Start with taskmaster_context, match each finding to an existing item before creating one, "
            "then preview the whole batch and show it to me as a table. Apply only what I confirm.")


def call_tool(name, args):
    args = args or {}
    if name == "taskmaster_context":
        return api("GET", "/api/assist/context")
    if name == "find_items":
        return api("GET", "/api/assist/find", query={"q": args.get("query", ""), "status": args.get("status"),
                                                      "area": args.get("area"), "project": args.get("project"),
                                                      "limit": args.get("limit")})
    if name == "get_item":
        return api("GET", "/api/assist/item/" + urllib.parse.quote(str(args.get("key", "")), safe=""))
    if name in ("preview_changes", "apply_changes"):
        return api("POST", "/api/assist/" + ("preview" if name == "preview_changes" else "apply"),
                   {"changes": args.get("changes")})
    raise KeyError(name)


# JSON-RPC over stdio ------------------------------------------------------------------------

def version():
    try:
        for line in (REPO / "taskmaster" / "__init__.py").read_text(encoding="utf-8").splitlines():
            if line.startswith("__version__"):
                return line.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return "0"


def handle(msg):
    """The response to one message, or None for a notification."""
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:
        return None  # notifications (initialized, cancelled, ...) need no answer

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    if method == "initialize":
        asked = params.get("protocolVersion")
        return ok({"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                   "capabilities": {"tools": {}, "prompts": {}},
                   "serverInfo": {"name": NAME, "title": "Taskmaster", "version": version()},
                   "instructions": INSTRUCTIONS})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        if name not in {t["name"] for t in TOOLS}:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"Unknown tool: {name}"}}
        try:
            out = call_tool(name, params.get("arguments"))
            return ok({"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=1)}],
                       "isError": False})
        except ApiError as e:
            return ok({"content": [{"type": "text", "text": str(e)}], "isError": True})
    if method == "prompts/list":
        return ok({"prompts": PROMPTS})
    if method == "prompts/get":
        if params.get("name") != "catch_up":
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "Unknown prompt"}}
        return ok({"description": PROMPTS[0]["description"],
                   "messages": [{"role": "user", "content": {"type": "text",
                                                             "text": prompt_text(params.get("arguments"))}}]})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def serve(stdin=sys.stdin, stdout=sys.stdout):
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            batch = msg if isinstance(msg, list) else [msg]
            answers = [a for a in (handle(m) if isinstance(m, dict) else
                                   {"jsonrpc": "2.0", "id": None, "error": {"code": -32600,
                                                                          "message": "Invalid request"}}
                                   for m in batch) if a is not None]
            if not answers:
                continue
            out = answers if isinstance(msg, list) else answers[0]
        stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        stdout.flush()


# Setup commands -----------------------------------------------------------------------------

def claude_config_path():
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    if system == "Windows":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Claude" / \
            "claude_desktop_config.json"
    return Path.home() / ".config" / "Claude" / "claude_desktop_config.json"


def entry():
    return {"command": sys.executable, "args": [str(Path(__file__).resolve())]}


def cmd_config():
    print(json.dumps({"mcpServers": {NAME: entry()}}, indent=2))
    print(f"\nClaude Desktop's config file: {claude_config_path()}", file=sys.stderr)


def cmd_install():
    path = claude_config_path()
    cfg = {}
    if path.is_file():
        try:
            cfg = json.loads(path.read_text(encoding="utf-8") or "{}")
        except ValueError:
            sys.exit(f"{path} isn't valid JSON; fix it or add the entry by hand (python3 {sys.argv[0]} config).")
        backup = path.with_name(path.name + ".bak")
        shutil.copy2(path, backup)
        print(f"Backup: {backup}")
    cfg.setdefault("mcpServers", {})[NAME] = entry()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    print(f"Added '{NAME}' to {path}.\nQuit Claude Desktop completely and open it again to load it.")
    cmd_check()


def cmd_check():
    try:
        ctx = api("GET", "/api/assist/context")
    except ApiError as e:
        sys.exit(str(e))
    print(f"Taskmaster at {base_url()}: copy '{ctx['copy']}', {len(ctx['open_items'])} open items, "
          f"areas {', '.join(ctx['areas'])}, keys {ctx['key_prefix']}-n.")


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "serve"
    if cmd == "serve":
        serve()
    elif cmd == "config":
        cmd_config()
    elif cmd == "install":
        cmd_install()
    elif cmd == "check":
        cmd_check()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
