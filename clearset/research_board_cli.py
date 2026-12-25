"""
CLI registration and command dispatch for `cs-research board ...`.
Supports cross-session routing via `--project <name>` and `--all` scanning.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

from .research_board import (
    finalize_research_board,
    list_research_boards,
    post_board_message,
    read_research_board,
    render_research_board,
    resolve_project_workspace,
    start_research_board,
)


def _add_project_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", "-p", default="", help="Resolve target workspace by ClearSet hub project name or path")


def _add_post_and_finalize_parsers(bsub: argparse._SubParsersAction, parent: argparse.ArgumentParser) -> None:
    p_post = bsub.add_parser("post", parents=[parent])
    _add_project_flag(p_post)
    p_post.add_argument("board_id", type=int)
    p_post.add_argument("--from", dest="from_agent", default="agent")
    p_post.add_argument("--to", dest="to_agent", default="ALL")
    p_post.add_argument("--kind", default="NOTE")
    p_post.add_argument("--round", dest="round_num", type=int, default=1)
    p_post.add_argument("--reply-to", type=int, default=None)
    p_post.add_argument("--content", default="")
    p_post.add_argument("--source", action="append", default=[])
    p_post.add_argument("--stdin-json", action="store_true")

    p_fin = bsub.add_parser("finalize", parents=[parent])
    _add_project_flag(p_fin)
    p_fin.add_argument("board_id", type=int)
    p_fin.add_argument("--summary", default="")
    p_fin.add_argument("--finding", action="append", default=[])
    p_fin.add_argument("--constraint", action="append", default=[])
    p_fin.add_argument("--source", action="append", default=[])
    p_fin.add_argument("--file", dest="files", action="append", default=[])
    p_fin.add_argument("--stdin-json", action="store_true")
    p_fin.add_argument("--no-db", action="store_true")


def register_board_subparser(
    subparsers: argparse._SubParsersAction, sub_ws_parent: argparse.ArgumentParser
) -> None:
    """Register `cs-research board <start|post|read|list|render|finalize>` subcommands."""
    p_board = subparsers.add_parser("board", parents=[sub_ws_parent], help="ClearSet SQLite research debate board")
    bsub = p_board.add_subparsers(dest="board_cmd", required=True)

    p_start = bsub.add_parser("start", parents=[sub_ws_parent])
    _add_project_flag(p_start)
    p_start.add_argument("query")
    p_start.add_argument("--mode", default="engineering")
    p_start.add_argument("--agents", default="", help="Comma-separated participant agent names")
    p_start.add_argument("--force-workspace", action="store_true")

    p_read = bsub.add_parser("read", parents=[sub_ws_parent])
    _add_project_flag(p_read)
    p_read.add_argument("board_id", type=int)
    p_read.add_argument("--since-id", type=int, default=0)
    p_read.add_argument("--for", dest="for_agent", default="")
    p_read.add_argument("--round", dest="round_num", type=int, default=None)
    p_read.add_argument("--limit", type=int, default=0)

    p_list = bsub.add_parser("list", parents=[sub_ws_parent])
    _add_project_flag(p_list)
    p_list.add_argument("--all", dest="include_all", action="store_true")
    p_list.add_argument("--status", default=None)
    p_list.add_argument("--limit", type=int, default=15)

    p_ren = bsub.add_parser("render", parents=[sub_ws_parent])
    _add_project_flag(p_ren)
    p_ren.add_argument("board_id", type=int)
    _add_post_and_finalize_parsers(bsub, sub_ws_parent)


def _cmd_start(ws: Path, args: argparse.Namespace) -> Dict[str, Any]:
    agents = [a.strip() for a in str(args.agents or "").split(",") if a.strip()]
    return start_research_board(ws, args.query, mode=args.mode, participants=agents, force_workspace=args.force_workspace)


def _cmd_post(ws: Path, args: argparse.Namespace) -> Dict[str, Any]:
    payload: Dict[str, Any] = json.loads(sys.stdin.read() or "{}") if args.stdin_json else {}
    content = str(payload.get("content") or args.content or "").strip()
    if not content:
        raise SystemExit("cs-research board post requires --content or JSON 'content'.")
    meta = {
        "to_agent": payload.get("to_agent") or args.to_agent,
        "round_num": payload.get("round_num", args.round_num),
        "reply_to": payload.get("reply_to", args.reply_to),
        "sources": payload.get("sources", args.source),
    }
    return post_board_message(
        ws,
        args.board_id,
        from_agent=str(payload.get("from_agent") or args.from_agent),
        kind=str(payload.get("kind") or args.kind),
        content=content,
        meta=meta,
    )


def _cmd_read(ws: Path, args: argparse.Namespace) -> Dict[str, Any]:
    return read_research_board(
        ws,
        args.board_id,
        filters={
            "since_id": args.since_id,
            "for_agent": args.for_agent,
            "round_num": args.round_num,
            "limit": args.limit,
        },
    )


def _cmd_finalize(ws: Path, args: argparse.Namespace) -> Dict[str, Any]:
    payload: Dict[str, Any] = json.loads(sys.stdin.read() or "{}") if args.stdin_json else {}
    summary = str(payload.get("summary") or args.summary or "").strip()
    if not summary:
        raise SystemExit("cs-research board finalize requires --summary or JSON 'summary'.")
    details = {
        "findings": payload.get("findings", args.finding),
        "constraints": payload.get("constraints", args.constraint),
        "sources": payload.get("sources", args.source),
        "files": payload.get("files", args.files),
        "backend": payload.get("backend", "board-workflow"),
        "record_to_db": False if args.no_db else payload.get("record_to_db"),
    }
    return finalize_research_board(ws, args.board_id, summary=summary, details=details)


_BOARD_HANDLERS = {
    "start": _cmd_start,
    "post": _cmd_post,
    "read": _cmd_read,
    "list": lambda ws, a: list_research_boards(ws, include_all=a.include_all, status=a.status, limit=a.limit),
    "render": lambda ws, a: render_research_board(ws, a.board_id),
    "finalize": _cmd_finalize,
}


def handle_board_cli(workspace: Path, args: argparse.Namespace) -> Any:
    """Resolve target workspace (via --project if given) and execute board subcommand."""
    target_ws = resolve_project_workspace(getattr(args, "project", ""), workspace)
    return _BOARD_HANDLERS[args.board_cmd](target_ws, args)
