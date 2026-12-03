#!/usr/bin/env python3
"""
ClearSet Global Context Hub CLI (`cs hub`):
Provides subcommands for cross-project/thread resume, search, thread reading,
pinning notes, and managing project status.
"""

import json
from pathlib import Path
from typing import Any, Dict

from clearset.hub import (
    hub_keep,
    hub_manage_project,
    hub_resume,
    hub_search,
    hub_thread,
    sync_hub,
)


def format_hub_brief(data: Dict[str, Any]) -> str:
    """Render hub_resume or hub_search output as a compact plain-text brief."""
    if "results" in data:
        lines = []
        if data.get("needs_clarification"):
            lines.append(f"Clarification needed: {data.get('clarification_reason', 'Ask the user which item to resume.')}")
        lines.append(f"Matches for '{data['query']}':")
        for r in data["results"]:
            if r["type"] == "project":
                lines.append(f"- [project] {r['name']} ({r['path']}): next={r['next_todo'] or 'none'}")
            elif r["type"] == "pin":
                lines.append(f"- [pin] {r['topic']}: {r['note']}")
            elif r["type"] == "thread":
                lines.append(f"- [thread {r['id']}] {r['title']}: {r['intent']} -> {r['outcome']}")
            else:
                lines.append(f"- [course {r['course']}] {r['title']} ({r['path']})")
        if data.get("active_projects"):
            lines.append("Active projects & courses:")
            for pr in data["active_projects"]:
                lines.append(f"- {pr['name']} ({pr['path']}): {pr['next_todo'] or 'no next todo'}")
        return "\n".join(lines)

    lines = ["ClearSet Global Resume Board:"]
    if data.get("needs_clarification"):
        lines.append(f"Clarification needed: {data.get('clarification_reason', 'Ask the user which item to resume.')}")
    if data.get("pins"):
        lines.append("Pinned:")
        for p in data["pins"]:
            lines.append(f"- {p['topic']}: {p['note']}")
    if data.get("projects"):
        lines.append("Active projects & courses:")
        for pr in data["projects"]:
            lines.append(f"- {pr['name']} ({pr['path']}): {pr['next_todo'] or 'no next todo'}")
    if data.get("recent_threads"):
        lines.append("Recent threads:")
        for th in data["recent_threads"]:
            lines.append(f"- [{th['id']}] {th['title']}: {th['intent']}")
    return "\n".join(lines)


def register_hub_subparser(subparsers: Any) -> None:
    """Register `cs hub` subcommands on the ClearSet CLI parser."""
    p_hub = subparsers.add_parser("hub", help="Global cross-project and past-thread context hub")
    p_hub.add_argument("--json", action="store_true", help="Output JSON")
    hub_sub = p_hub.add_subparsers(dest="hub_command", help="Hub action")

    p_res = hub_sub.add_parser("resume", help="Show global resume board or match a hint")
    p_res.add_argument("hint", nargs="?", default="", help="Optional topic or project hint")
    p_res.add_argument("--detail", choices=["brief", "verbose"], default="brief")
    p_res.add_argument("--all", action="store_true", help="Include deprecated/archived items")
    p_res.add_argument("--limit", type=int, default=5)
    p_res.add_argument("--json", action="store_true", help="Output JSON")

    p_srch = hub_sub.add_parser("search", help="Search across projects, courses, pins, and threads")
    p_srch.add_argument("query", help="Search query")
    p_srch.add_argument("--scope", choices=["all", "projects", "courses", "pins", "threads"], default="all")
    p_srch.add_argument("--detail", choices=["brief", "verbose"], default="brief")
    p_srch.add_argument("--limit", type=int, default=5)
    p_srch.add_argument("--json", action="store_true", help="Output JSON")

    p_thr = hub_sub.add_parser("thread", help="Read summary or clean turns from a past thread")
    p_thr.add_argument("conversation_id", help="Conversation UUID or prefix")
    p_thr.add_argument("--mode", choices=["summary", "tail", "slice"], default="summary")
    p_thr.add_argument("--limit", type=int, default=4)
    p_thr.add_argument("--step-start", type=int, default=None)
    p_thr.add_argument("--json", action="store_true", help="Output JSON")

    p_keep = hub_sub.add_parser("keep", help="Save or update a pinned cross-session topic note")
    p_keep.add_argument("topic", help="Short topic label")
    p_keep.add_argument("note", help="Note text to keep")
    p_keep.add_argument("--kind", choices=["pin", "decision", "wishlist", "deadline"], default="pin")
    p_keep.add_argument("--status", choices=["active", "resolved", "superseded"], default="active")
    p_keep.add_argument("--project", default="", help="Optional linked project path")
    p_keep.add_argument("--json", action="store_true", help="Output JSON")

    p_proj = hub_sub.add_parser("project", help="Register or update a project status (e.g. deprecated)")
    p_proj.add_argument("path", nargs="?", default="", help="Project path or name")
    p_proj.add_argument("--status", choices=["active", "paused", "deprecated", "archived"], default=None)
    p_proj.add_argument("--tags", default=None)
    p_proj.add_argument("--scan", action="store_true", help="Rescan configured roots")
    p_proj.add_argument("--json", action="store_true", help="Output JSON")

    p_sync = hub_sub.add_parser("sync", help="Force incremental sync of projects, courses, and transcripts")
    p_sync.add_argument("--json", action="store_true", help="Output JSON")


def _print_thread_result(res: Dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(res, indent=2))
        return
    if "error" in res:
        print(f"Error: {res['error']}")
        return
    print(f"[{res['conversation_id'][:8]}] {res['title']} ({res['updated_at']})")
    for t in res.get("turns", []):
        print(f"  {t['step_index']} [{t['role']}]: {t['text']}")
    if not res.get("turns"):
        print(f"  intent: {res['last_user_intent']}\n  outcome: {res['last_outcome']}")


def handle_hub_cli(args: Any, _workspace: Path) -> None:
    """Execute `cs hub` CLI subcommands."""
    cmd = getattr(args, "hub_command", None)
    as_json = bool(getattr(args, "json", False))
    if cmd in (None, "resume"):
        res = hub_resume(
            hint=getattr(args, "hint", ""),
            detail=getattr(args, "detail", "brief"),
            include_deprecated=bool(getattr(args, "all", False)),
            limit=getattr(args, "limit", 5),
        )
        print(json.dumps(res, indent=2) if as_json else format_hub_brief(res))
    elif cmd == "search":
        res = hub_search(args.query, scope=args.scope, limit=args.limit, detail=args.detail)
        print(json.dumps(res, indent=2) if as_json else format_hub_brief(res))
    elif cmd == "thread":
        _print_thread_result(hub_thread(args.conversation_id, mode=args.mode, limit=args.limit, step_start=args.step_start), as_json)
    elif cmd == "keep":
        res = hub_keep(args.topic, args.note, kind=args.kind, status=args.status, project_path=args.project)
        print(json.dumps(res, indent=2) if as_json else f"Saved pin '{res['topic']}' ({res['pin_status']}).")
    elif cmd == "project":
        res = hub_manage_project(path=args.path, status=args.status, tags=args.tags, scan=args.scan)
        print(json.dumps(res, indent=2) if as_json else f"Updated project: {res}")
    elif cmd == "sync":
        res = sync_hub()
        print(json.dumps(res, indent=2) if as_json else f"Hub synced: {res}")
