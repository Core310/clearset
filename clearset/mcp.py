#!/usr/bin/env python3
"""
ClearSet MCP Server (`cs-mcp`): Standard Model Context Protocol Server.
Exposes ClearSet SQLite retrieval, state logging, test gates, and context
management as native typed JSON-RPC tools for AI agents.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

from clearset.engine import (
    find_workspace,
    create_checkpoint,
    load_resume_state,
    log_turn_action,
)
from clearset.fetch import (
    fetch_symbol_data,
    fetch_outline_data,
    fetch_context_data,
    fetch_call_graph_data,
    fetch_turn_history_data,
    fetch_file_slice_data,
)
from clearset.sync import sync_codebase_state
from clearset.gate import run_verification_gate
from clearset.research import (
    DEFAULT_GEMINI_AGENT,
    gather_research_context,
    record_research_run,
    search_arxiv,
    search_hn,
    search_openalex,
    search_local_papers,
    run_local_deep_research,
    run_gemini_deep_research,
)
from clearset.research_board import (
    finalize_research_board,
    list_research_boards,
    post_board_message,
    read_research_board,
    resolve_project_workspace,
    start_research_board,
)
from clearset.style import (
    format_style_prompt,
    infer_domain,
    record_accepted_sample,
    record_style_rule,
)
from clearset.hub import (
    hub_keep,
    hub_manage_project,
    hub_resume,
    hub_search,
    hub_thread,
)
from clearset.hub_cli import format_hub_brief
from clearset.docs import (
    docs_status,
    index_documents,
    read_document,
    search_documents,
)

SERVER_NAME = "clearset-mcp"
SERVER_VERSION = "1.4.0"

TOOLS = [
    {
        "name": "cs_fetch_symbol",
        "description": "Retrieve exact symbol signature, line numbers, and docstring from SQLite AST index without reading full files.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Symbol name (function, class, method)"},
                "limit": {"type": "integer", "description": "Max results to return", "default": 5},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["name"]
        }
    },
    {
        "name": "cs_fetch_outline",
        "description": "Fetch compact symbol outline (functions, classes, line ranges) for any file without consuming token budget on full code.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "File path relative to workspace"},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["file"]
        }
    },
    {
        "name": "cs_fetch_slice",
        "description": "Read only an exact line range from a target file with line numbers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "File path"},
                "start": {"type": "integer", "description": "Start line (1-indexed)"},
                "end": {"type": "integer", "description": "End line (1-indexed)"},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["file", "start", "end"]
        }
    },
    {
        "name": "cs_fetch_context",
        "description": "Run compact full-text keyword search and domain tag lookup across codebase index.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search keyword or domain tag"},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["query"]
        }
    },
    {
        "name": "cs_fetch_callers",
        "description": "Fetch call graph (inbound callers and outbound dependencies) for a function or class.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Function or class name"},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["name"]
        }
    },
    {
        "name": "cs_fetch_turns",
        "description": "Fetch recent turn actions, decisions, and open issues from SQLite turn ledger.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "Number of actions to return", "default": 5},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            }
        }
    },
    {
        "name": "cs_sync_codebase",
        "description": "Deterministically scan git diff, re-index modified files into cs_codebase.db, and update YAML guides.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            }
        }
    },
    {
        "name": "cs_run_gate",
        "description": "Execute a deterministic test/linter command, verify exit code 0, and record structured audit to cs_turns.db.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Test command (e.g. 'pytest tests/' or 'ruff check .')"},
                "milestone": {"type": "string", "description": "Milestone identifier", "default": "M001"},
                "phase": {"type": "string", "description": "Phase identifier", "default": "01"},
                "task": {"type": "string", "description": "Task identifier", "default": "verification"},
                "files": {"type": "array", "items": {"type": "string"}, "description": "Files verified", "default": []},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["command"]
        }
    },
    {
        "name": "cs_checkpoint",
        "description": "Write a persistent checkpoint to RESUME HERE.md and cs_turns.db before clearing context window.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "milestone": {"type": "string", "description": "Active milestone", "default": "M001"},
                "phase": {"type": "string", "description": "Active phase", "default": "Phase 1"},
                "task": {"type": "string", "description": "Active task", "default": "Task 1"},
                "next": {"type": "string", "description": "Next concrete action to execute"},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["next"]
        }
    },
    {
        "name": "cs_resume",
        "description": "Restore active execution state from RESUME HERE.md, or route across active projects, courses, pins, and threads when outside a workspace or given a hint.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."},
                "hint": {"type": "string", "description": "Optional project, course, or topic hint to resume", "default": ""},
                "detail": {"type": "string", "enum": ["brief", "verbose"], "default": "brief"}
            }
        }
    },
    {
        "name": "cs_log_turn",
        "description": "Record an action (EXECUTION, REFACTOR, FIX, VERIFICATION) directly to SQLite turn ledger.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "description": {"type": "string", "description": "Action summary"},
                "type": {"type": "string", "enum": ["EXECUTION", "REFACTOR", "INVESTIGATION", "FIX", "VERIFICATION"], "default": "EXECUTION"},
                "status": {"type": "string", "default": "SUCCESS"},
                "milestone": {"type": "string", "default": "M001"},
                "phase": {"type": "string", "default": "01"},
                "task": {"type": "string", "default": "task-01"},
                "files": {"type": "array", "items": {"type": "string"}, "default": []},
                "summary": {"type": "string", "default": ""},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["description"]
        }
    },
    {
        "name": "cs_research_arxiv",
        "description": "Search arXiv Atom API for preprints and return structured metadata, abstracts, PDF URLs, and BibTeX entries.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query for arXiv"},
                "limit": {"type": "integer", "description": "Max results to return", "default": 5}
            },
            "required": ["query"]
        }
    },
    {
        "name": "cs_research_openalex",
        "description": "Query OpenAlex works API for citation-ranked academic literature and reconstruct inverted index abstracts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Academic search query"},
                "limit": {"type": "integer", "description": "Max results to return", "default": 5}
            },
            "required": ["query"]
        }
    },
    {
        "name": "cs_research_local",
        "description": "Search local workspace PDFs (via pdftotext), Markdown notes, and BibTeX files for matching literature.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Keyword query across local papers"},
                "limit": {"type": "integer", "description": "Max results to return", "default": 10},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["query"]
        }
    },
    {
        "name": "cs_research_hn",
        "description": "Query zero-auth Hacker News Algolia API for practitioner discussions, links, and points.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query for Hacker News stories"},
                "limit": {"type": "integer", "description": "Max stories to return", "default": 5},
                "sort_by_date": {"type": "boolean", "description": "Sort by newest instead of relevance", "default": False}
            },
            "required": ["query"]
        }
    },
    {
        "name": "cs_research_context",
        "description": "Collect a compact pre-research workspace snapshot across cs_docs.db, cs_codebase.db, and prior cs_turns.db research runs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Research topic or engineering question"},
                "limit": {"type": "integer", "description": "Max items per local source", "default": 5},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["query"]
        }
    },
    {
        "name": "cs_research_record",
        "description": "Persist an ephemeral Deep Research summary, key findings, negative constraints, and sources into .cs/cs_turns.db without writing workspace files.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Research question"},
                "summary": {"type": "string", "description": "Compact 1-2 sentence synthesis"},
                "backend": {"type": "string", "description": "Research backend label", "default": "workflow"},
                "findings": {"type": "array", "items": {"type": "string"}, "default": []},
                "constraints": {"type": "array", "items": {"type": "string"}, "default": []},
                "sources": {"type": "array", "items": {"type": "string"}, "default": []},
                "files": {"type": "array", "items": {"type": "string"}, "default": []},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["query", "summary"]
        }
    },
    {
        "name": "cs_research_board_start",
        "description": "Open a ClearSet SQLite research debate board for agent-to-agent and cross-session discussion.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Research topic or question"},
                "mode": {"type": "string", "default": "engineering"},
                "participants": {"type": "array", "items": {"type": "string"}, "default": []},
                "project": {"type": "string", "description": "Optional ClearSet hub project name or path", "default": ""},
                "workspace": {"type": "string", "default": "."}
            },
            "required": ["query"]
        }
    },
    {
        "name": "cs_research_board_post",
        "description": "Post a threaded STATUS, CLAIM, EVIDENCE, CHALLENGE, REBUTTAL, CONCESSION, NOTE, or VERDICT message onto a ClearSet research board.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "from_agent": {"type": "string"},
                "to_agent": {"type": "string", "default": "ALL"},
                "kind": {"type": "string", "default": "NOTE"},
                "round_num": {"type": "integer", "default": 1},
                "reply_to": {"type": "integer"},
                "content": {"type": "string"},
                "sources": {"type": "array", "items": {"type": "string"}, "default": []},
                "project": {"type": "string", "default": ""},
                "workspace": {"type": "string", "default": "."}
            },
            "required": ["board_id", "from_agent", "kind", "content"]
        }
    },
    {
        "name": "cs_research_board_read",
        "description": "Read threaded posts, per-agent latest activity, and unanswered challenges from a ClearSet research board.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "since_id": {"type": "integer", "default": 0},
                "for_agent": {"type": "string", "default": ""},
                "round_num": {"type": "integer"},
                "limit": {"type": "integer", "default": 0},
                "project": {"type": "string", "default": ""},
                "workspace": {"type": "string", "default": "."}
            },
            "required": ["board_id"]
        }
    },
    {
        "name": "cs_research_board_list",
        "description": "List ClearSet research debate boards in the current workspace or across all active tmux/hub workspaces (include_all=true).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_all": {"type": "boolean", "default": False},
                "status": {"type": "string"},
                "limit": {"type": "integer", "default": 15},
                "project": {"type": "string", "default": ""},
                "workspace": {"type": "string", "default": "."}
            }
        }
    },
    {
        "name": "cs_research_board_finalize",
        "description": "Finalize a ClearSet research board, append VERDICT, preserve unanswered challenges as constraints, and record into research_runs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "summary": {"type": "string"},
                "findings": {"type": "array", "items": {"type": "string"}, "default": []},
                "constraints": {"type": "array", "items": {"type": "string"}, "default": []},
                "sources": {"type": "array", "items": {"type": "string"}, "default": []},
                "files": {"type": "array", "items": {"type": "string"}, "default": []},
                "project": {"type": "string", "default": ""},
                "workspace": {"type": "string", "default": "."}
            },
            "required": ["board_id", "summary"]
        }
    },
    {
        "name": "cs_deep_research",
        "description": "Execute discovery-first literature synthesis (local corpus + OpenAlex + arXiv) or zero-dep Gemini Interactions API Deep Research and log to cs_turns.db.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Research question or literature query"},
                "limit": {"type": "integer", "description": "Max results per source", "default": 5},
                "use_gemini_api": {"type": "boolean", "description": "Use zero-dep Gemini Interactions REST API if GEMINI_API_KEY is set", "default": False},
                "agent": {"type": "string", "description": "Gemini Deep Research agent name (deep-research-preview-04-2026 or deep-research-max-preview-04-2026)", "default": "deep-research-preview-04-2026"},
                "collaborative_planning": {"type": "boolean", "description": "Request interactive plan turn on Gemini Interactions API", "default": False},
                "previous_interaction_id": {"type": "string", "description": "Prior interaction ID to refine or approve a plan"},
                "include_arxiv": {"type": "boolean", "description": "Include arXiv API results", "default": True},
                "include_openalex": {"type": "boolean", "description": "Include OpenAlex API results", "default": True},
                "output_path": {"type": "string", "description": "Optional Markdown output file path"},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["query"]
        }
    },
    {
        "name": "cs_style_learn",
        "description": "Record an explicit user writing style preference into global ClearSet style memory (~/.cs/style_memory.db).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rule": {"type": "string", "description": "Imperative writing style rule"},
                "domain": {"type": "string", "description": "Optional domain tag (inferred from workspace if omitted)"},
                "category": {"type": "string", "enum": ["preference", "banned", "formatting", "tone", "structure"], "default": "preference"},
                "pin": {"type": "boolean", "description": "Promote immediately to active", "default": False},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["rule"]
        }
    },
    {
        "name": "cs_style_prompt",
        "description": "Fetch compact learned writing style rules, metrics targets, and accepted excerpts for the workspace domain.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string", "description": "Optional domain tag"},
                "max_rules": {"type": "integer", "default": 10},
                "exemplars": {"type": "integer", "default": 2},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            }
        }
    },
    {
        "name": "cs_style_accept",
        "description": "Learn style signals and revision rules from an accepted human-edited file or before/after text pair.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "Path to accepted document"},
                "before_text": {"type": "string", "description": "Optional initial AI draft text to diff against"},
                "domain": {"type": "string", "description": "Optional domain tag"},
                "workspace": {"type": "string", "description": "Optional workspace path", "default": "."}
            },
            "required": ["file"]
        }
    },
    {
        "name": "cs_hub_resume",
        "description": "Global context router: return a token-compact resume board of active projects, courses, pinned notes, and recent threads, or match a topic hint.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "hint": {"type": "string", "description": "Optional topic, project, or course hint (e.g. 'motorcycle gear', 'capstone', 'homelab')", "default": ""},
                "detail": {"type": "string", "enum": ["brief", "verbose"], "default": "brief"},
                "include_deprecated": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 5}
            }
        }
    },
    {
        "name": "cs_hub_search",
        "description": "BM25 full-text search across global projects, coursework manifests, pinned notes, and scrubbed Antigravity chat threads.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query across past sessions, projects, or courses"},
                "scope": {"type": "string", "enum": ["all", "projects", "courses", "pins", "threads"], "default": "all"},
                "limit": {"type": "integer", "default": 5},
                "detail": {"type": "string", "enum": ["brief", "verbose"], "default": "brief"},
                "include_deprecated": {"type": "boolean", "default": False}
            },
            "required": ["query"]
        }
    },
    {
        "name": "cs_hub_thread",
        "description": "Inspect a specific past Antigravity conversation by ID/prefix without raw tool-output spam.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string", "description": "Full conversation UUID or 8-char prefix"},
                "mode": {"type": "string", "enum": ["summary", "tail", "slice"], "default": "summary"},
                "limit": {"type": "integer", "default": 4},
                "step_start": {"type": "integer", "description": "Starting step_index when mode='slice'"}
            },
            "required": ["conversation_id"]
        }
    },
    {
        "name": "cs_hub_keep",
        "description": "Pin, update, or resolve/supersede a cross-session topic note, decision, wishlist item, or deadline.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "Short topic label (e.g. 'motorcycle-gear', 'capstone-poster')"},
                "note": {"type": "string", "description": "Concise summary of what to remember"},
                "kind": {"type": "string", "enum": ["pin", "decision", "wishlist", "deadline"], "default": "pin"},
                "status": {"type": "string", "enum": ["active", "resolved", "superseded"], "default": "active"},
                "project_path": {"type": "string", "default": ""}
            },
            "required": ["topic", "note"]
        }
    },
    {
        "name": "cs_hub_project",
        "description": "Register a workspace, mark status (active, paused, deprecated, archived), or trigger a root scan.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Project path or name", "default": ""},
                "status": {"type": "string", "enum": ["active", "paused", "deprecated", "archived"]},
                "tags": {"type": "string", "description": "Comma-separated tags"},
                "scan": {"type": "boolean", "default": False}
            }
        }
    },
    {
        "name": "cs_docs_index",
        "description": "Incrementally index workspace PDFs, Markdown, Office XML, TeX, and notebooks into .cs/cs_docs.db.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}, "description": "Optional relative paths or subdirs"},
                "force": {"type": "boolean", "default": False},
                "pdf_timeout": {"type": "integer", "default": 20},
                "embed": {"type": "boolean", "default": False},
                "provider": {"type": "string", "description": "Optional embedding provider"},
                "workspace": {"type": "string", "default": "."}
            }
        }
    },
    {
        "name": "cs_docs_search",
        "description": "Search indexed workspace documents via FTS5 BM25 (or hybrid RRF when embeddings exist).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "limit": {"type": "integer", "default": 10},
                "ext": {"type": "string", "description": "Optional extension filter (e.g. pdf, .md)"},
                "path_prefix": {"type": "string", "description": "Optional relative path prefix filter"},
                "mode": {"type": "string", "enum": ["auto", "fts", "hybrid", "vector"], "default": "auto"},
                "provider": {"type": "string", "description": "Optional embedding provider"},
                "workspace": {"type": "string", "default": "."}
            },
            "required": ["query"]
        }
    },
    {
        "name": "cs_docs_read",
        "description": "Read indexed chunks or page range from a workspace document without loading the whole file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative document path"},
                "page_start": {"type": "integer"},
                "page_end": {"type": "integer"},
                "chunk_id": {"type": "integer"},
                "max_chars": {"type": "integer", "default": 12000},
                "workspace": {"type": "string", "default": "."}
            },
            "required": ["path"]
        }
    },
    {
        "name": "cs_docs_status",
        "description": "Report per-workspace document index counts, extensions, and extraction issues.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string", "default": "."}
            }
        }
    }
]


def _mcp_resume(workspace: Path, args: Dict[str, Any]) -> Dict[str, Any]:
    hint = (args.get("hint") or "").strip()
    if not hint and (workspace / "RESUME HERE.md").exists():
        return load_resume_state(workspace)
    res = hub_resume(
        hint=hint,
        detail=args.get("detail", "brief"),
        include_deprecated=bool(args.get("include_deprecated", False)),
    )
    res["brief_text"] = format_hub_brief(res)
    return res


def _mcp_hub_resume(_ws: Path, args: Dict[str, Any]) -> Dict[str, Any]:
    res = hub_resume(
        hint=args.get("hint", ""),
        detail=args.get("detail", "brief"),
        include_deprecated=bool(args.get("include_deprecated", False)),
        limit=int(args.get("limit", 5)),
    )
    res["brief_text"] = format_hub_brief(res)
    return res


def _mcp_checkpoint(workspace: Path, args: Dict[str, Any]) -> Dict[str, Any]:
    path = create_checkpoint(
        workspace=workspace,
        milestone=args.get("milestone", "M001"),
        phase=args.get("phase", "Phase 1"),
        task=args.get("task", "Task 1"),
        next_todo=args["next"],
    )
    return {"status": "ok", "checkpoint_file": str(path), "milestone": args.get("milestone", "M001"), "next": args["next"]}


def _mcp_log_turn(workspace: Path, args: Dict[str, Any]) -> Dict[str, Any]:
    aid = log_turn_action(
        workspace=workspace,
        session_id="mcp-session",
        milestone=args.get("milestone", "M001"),
        phase=args.get("phase", "01"),
        task=args.get("task", "task-01"),
        action_type=args.get("type", "EXECUTION"),
        description=args["description"],
        status=args.get("status", "SUCCESS"),
        files=args.get("files", []),
        summary=args.get("summary", ""),
    )
    return {"status": "ok", "action_id": aid}


def _mcp_deep_research(workspace: Path, args: Dict[str, Any]) -> Any:
    if args.get("use_gemini_api"):
        opts = {
            "previous_interaction_id": args.get("previous_interaction_id"),
            "workspace": workspace,
            "record_to_db": True,
            "output_path": args.get("output_path"),
        }
        return run_gemini_deep_research(
            prompt=args["query"],
            agent=args.get("agent") or DEFAULT_GEMINI_AGENT,
            collaborative_planning=bool(args.get("collaborative_planning", False)),
            options=opts,
        )
    return run_local_deep_research(
        workspace=workspace,
        query=args["query"],
        max_results=args.get("limit", 5),
        include_arxiv=args.get("include_arxiv", True),
        include_openalex=args.get("include_openalex", True),
        record_to_db=True,
        output_path=args.get("output_path"),
    )


def _mcp_style_accept(workspace: Path, args: Dict[str, Any]) -> Dict[str, Any]:
    target = Path(args["file"])
    if not target.is_absolute():
        target = workspace / target
    dom = args.get("domain") or infer_domain(workspace, str(target))
    if target.suffix.lower() in {".tex", ".ipynb", ".pdf"}:
        from clearset.audit import read_content

        after_txt = read_content(str(target))
    else:
        after_txt = target.read_text(encoding="utf-8")
    return record_accepted_sample(
        after_text=after_txt,
        domain=dom,
        file_path=str(target.resolve()),
        before_text=args.get("before_text"),
    )


_TOOL_HANDLERS = {
    "cs_fetch_symbol": lambda ws, a: fetch_symbol_data(ws, a["name"], a.get("limit", 5)),
    "cs_fetch_outline": lambda ws, a: fetch_outline_data(ws, a["file"]),
    "cs_fetch_slice": lambda ws, a: fetch_file_slice_data(ws, a["file"], a["start"], a["end"]),
    "cs_fetch_context": lambda ws, a: fetch_context_data(ws, a["query"]),
    "cs_fetch_callers": lambda ws, a: fetch_call_graph_data(ws, a["name"]),
    "cs_fetch_turns": lambda ws, a: fetch_turn_history_data(ws, a.get("limit", 5)),
    "cs_sync_codebase": lambda ws, a: sync_codebase_state(ws),
    "cs_run_gate": lambda ws, a: run_verification_gate(
        workspace=ws,
        command_str=a["command"],
        milestone=a.get("milestone", "M001"),
        phase=a.get("phase", "01"),
        task=a.get("task", "verification"),
        files=a.get("files", []),
    ),
    "cs_checkpoint": _mcp_checkpoint,
    "cs_resume": _mcp_resume,
    "cs_log_turn": _mcp_log_turn,
    "cs_research_arxiv": lambda ws, a: search_arxiv(a["query"], max_results=a.get("limit", 5)),
    "cs_research_openalex": lambda ws, a: search_openalex(a["query"], max_results=a.get("limit", 5)),
    "cs_research_hn": lambda ws, a: search_hn(
        a["query"], max_results=a.get("limit", 5), sort_by_date=bool(a.get("sort_by_date", False))
    ),
    "cs_research_local": lambda ws, a: search_local_papers(ws, a["query"], max_results=a.get("limit", 10)),
    "cs_research_context": lambda ws, a: gather_research_context(ws, a["query"], limit=a.get("limit", 5)),
    "cs_research_record": lambda ws, a: record_research_run(
        workspace=ws,
        query=a["query"],
        summary=a["summary"],
        backend=a.get("backend", "workflow"),
        details={
            "findings": a.get("findings", []),
            "constraints": a.get("constraints", []),
            "sources": a.get("sources", []),
            "files": a.get("files", []),
        },
    ),
    "cs_research_board_start": lambda ws, a: start_research_board(
        resolve_project_workspace(a.get("project"), ws),
        query=a["query"],
        mode=a.get("mode", "engineering"),
        participants=a.get("participants", []),
    ),
    "cs_research_board_post": lambda ws, a: post_board_message(
        resolve_project_workspace(a.get("project"), ws),
        board_id=int(a["board_id"]),
        from_agent=a["from_agent"],
        kind=a["kind"],
        content=a["content"],
        meta={
            "to_agent": a.get("to_agent", "ALL"),
            "round_num": int(a.get("round_num", 1)),
            "reply_to": a.get("reply_to"),
            "sources": a.get("sources", []),
        },
    ),
    "cs_research_board_read": lambda ws, a: read_research_board(
        resolve_project_workspace(a.get("project"), ws),
        board_id=int(a["board_id"]),
        filters={
            "since_id": int(a.get("since_id", 0)),
            "for_agent": a.get("for_agent", ""),
            "round_num": a.get("round_num"),
            "limit": int(a.get("limit", 0)),
        },
    ),
    "cs_research_board_list": lambda ws, a: list_research_boards(
        resolve_project_workspace(a.get("project"), ws),
        include_all=bool(a.get("include_all", False)),
        status=a.get("status"),
        limit=int(a.get("limit", 15)),
    ),
    "cs_research_board_finalize": lambda ws, a: finalize_research_board(
        resolve_project_workspace(a.get("project"), ws),
        board_id=int(a["board_id"]),
        summary=a["summary"],
        details={
            "findings": a.get("findings", []),
            "constraints": a.get("constraints", []),
            "sources": a.get("sources", []),
            "files": a.get("files", []),
        },
    ),
    "cs_deep_research": _mcp_deep_research,
    "cs_style_learn": lambda ws, a: record_style_rule(
        rule_text=a["rule"],
        domain=a.get("domain") or infer_domain(ws),
        category=a.get("category", "preference"),
        pin=a.get("pin", False),
    ),
    "cs_style_prompt": lambda ws, a: {
        "domain": a.get("domain") or infer_domain(ws),
        "prompt": format_style_prompt(
            domain=a.get("domain") or infer_domain(ws),
            max_rules=a.get("max_rules", 10),
            exemplars=a.get("exemplars", 2),
        ),
    },
    "cs_style_accept": _mcp_style_accept,
    "cs_hub_resume": _mcp_hub_resume,
    "cs_hub_search": lambda _ws, a: hub_search(
        query=a["query"],
        scope=a.get("scope", "all"),
        limit=int(a.get("limit", 5)),
        detail=a.get("detail", "brief"),
        include_deprecated=bool(a.get("include_deprecated", False)),
    ),
    "cs_hub_thread": lambda _ws, a: hub_thread(
        conversation_id=a["conversation_id"],
        mode=a.get("mode", "summary"),
        limit=int(a.get("limit", 4)),
        step_start=a.get("step_start"),
    ),
    "cs_hub_keep": lambda _ws, a: hub_keep(
        topic=a["topic"],
        note=a["note"],
        kind=a.get("kind", "pin"),
        status=a.get("status", "active"),
        project_path=a.get("project_path", ""),
    ),
    "cs_hub_project": lambda _ws, a: hub_manage_project(
        path=a.get("path", ""),
        status=a.get("status"),
        tags=a.get("tags"),
        scan=bool(a.get("scan", False)),
    ),
    "cs_docs_index": lambda ws, a: index_documents(
        ws,
        paths=a.get("paths"),
        force=bool(a.get("force", False)),
        pdf_timeout=int(a.get("pdf_timeout", 20)),
        embed=bool(a.get("embed", False)),
        provider=a.get("provider"),
    ),
    "cs_docs_search": lambda ws, a: search_documents(
        ws,
        a["query"],
        limit=int(a.get("limit", 10)),
        ext=a.get("ext"),
        path_prefix=a.get("path_prefix"),
        mode=a.get("mode", "auto"),
        provider=a.get("provider"),
    ),
    "cs_docs_read": lambda ws, a: read_document(
        ws,
        a["path"],
        page_start=a.get("page_start"),
        page_end=a.get("page_end"),
        chunk_id=a.get("chunk_id"),
        max_chars=int(a.get("max_chars", 12000)),
    ),
    "cs_docs_status": lambda ws, _a: docs_status(ws),
}


def handle_tool_call(tool_name: str, arguments: Dict[str, Any]) -> Any:
    ws_str = arguments.get("workspace", ".")
    workspace = find_workspace(Path(ws_str).resolve())
    handler = _TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise ValueError(f"Unknown tool: {tool_name}")
    return handler(workspace, arguments)


def _handle_jsonrpc_request(req: Dict[str, Any]) -> Any:
    req_id, method, params = req.get("id"), req.get("method"), req.get("params", {})
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"protocolVersion": "2024-11-05", "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}, "capabilities": {"tools": {}}},
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        try:
            data = handle_tool_call(params.get("name"), params.get("arguments", {}))
            return {"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(data, indent=2)}], "isError": False}}
        except Exception as e:
            return {"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": f"Error: {str(e)}"}], "isError": True}}
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def run_stdio_server():
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        res = _handle_jsonrpc_request(req)
        if res is not None:
            sys.stdout.write(json.dumps(res) + "\n")
            sys.stdout.flush()


def main():
    parser = argparse.ArgumentParser(description="ClearSet Model Context Protocol (MCP) Server")
    parser.add_argument("--schema", action="store_true", help="Print tools JSON schema and exit")
    args = parser.parse_args()

    if args.schema:
        print(json.dumps(TOOLS, indent=2))
    else:
        run_stdio_server()


if __name__ == "__main__":
    main()
