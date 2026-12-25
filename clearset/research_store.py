"""
ClearSet Research Store & Engineering Context Aggregator.
Persists structured Deep Research runs inside .cs/cs_turns.db (research_runs table + compact
1-line learnings_concerns sync so RESUME HERE.md stays token-lean), aggregates pre-research
workspace context across docs/codebase/turns, feeds swarm task packets, and queries HN Algolia.
"""

import datetime
import json
import sqlite3
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from .engine import (
    get_codebase_db_path,
    get_turns_db_path,
    init_turns_db,
    log_learning_or_concern,
)

HN_ALGOLIA_SEARCH_URL = "https://hn.algolia.com/api/v1/search"
HN_ALGOLIA_BY_DATE_URL = "https://hn.algolia.com/api/v1/search_by_date"


def init_research_table(conn: sqlite3.Connection) -> None:
    """Ensure the research_runs table exists inside .cs/cs_turns.db."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS research_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            query TEXT NOT NULL,
            backend TEXT NOT NULL,
            summary TEXT NOT NULL,
            findings_json TEXT DEFAULT '[]',
            constraints_json TEXT DEFAULT '[]',
            sources_json TEXT DEFAULT '[]',
            related_files_json TEXT DEFAULT '[]',
            learning_id INTEGER
        );
        """
    )
    conn.commit()


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def _clean_list(items: Any, limit: int = 20) -> List[str]:
    if not isinstance(items, list):
        return []
    out: List[str] = []
    for item in items:
        text = " ".join(str(item).split()).strip()
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _row_to_run(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "run_id": int(row["id"]),
        "timestamp": str(row["timestamp"]),
        "query": str(row["query"]),
        "backend": str(row["backend"]),
        "summary": str(row["summary"]),
        "findings": json.loads(row["findings_json"] or "[]"),
        "constraints": json.loads(row["constraints_json"] or "[]"),
        "sources": json.loads(row["sources_json"] or "[]"),
        "related_files": json.loads(row["related_files_json"] or "[]"),
        "learning_id": row["learning_id"],
    }


def _sync_compact_learning(
    workspace: Path, turns_db: Path, run_id: int, meta: Dict[str, Any]
) -> int:
    snippet = str(meta["summary"])[:220]
    tag = f"[run #{run_id}, {meta['backend']}, {meta['sources_count']} sources -> cs-research show {run_id}]"
    learning_id = log_learning_or_concern(
        workspace=workspace,
        session_id=f"cs-research:{meta['backend']}",
        kind="LEARNING",
        category="deep-research",
        title=f"Deep Research: {meta['query'][:72]}",
        details=f"{snippet} {tag}",
        files=meta["files"][:5],
    )
    conn = sqlite3.connect(turns_db)
    conn.execute("UPDATE research_runs SET learning_id = ? WHERE id = ?", (learning_id, run_id))
    conn.commit()
    conn.close()
    return learning_id


def record_research_run(
    workspace: Path,
    query: str,
    summary: str,
    backend: str = "workflow",
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Persist a structured research run in cs_turns.db and sync a compact 1-line learning row."""
    workspace = workspace.resolve()
    opts = details or {}
    turns_db = get_turns_db_path(workspace)
    if not turns_db.exists():
        init_turns_db(turns_db)

    findings = _clean_list(opts.get("findings"), limit=15)
    constraints = _clean_list(opts.get("constraints"), limit=15)
    sources = _clean_list(opts.get("sources"), limit=20)
    files = _clean_list(opts.get("files"), limit=15)
    compact = " ".join(str(summary or "").split()).strip() or f"Research completed for: {query[:120]}"

    conn = sqlite3.connect(turns_db)
    init_research_table(conn)
    ts = _utc_now_iso()
    cur = conn.execute(
        """
        INSERT INTO research_runs
        (timestamp, query, backend, summary, findings_json, constraints_json, sources_json, related_files_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (ts, query.strip(), backend.strip() or "workflow", compact, json.dumps(findings), json.dumps(constraints), json.dumps(sources), json.dumps(files)),
    )
    run_id = int(cur.lastrowid or 0)
    conn.commit()
    conn.close()

    learning_id: Optional[int] = None
    if opts.get("log_learning", True):
        learning_id = _sync_compact_learning(
            workspace,
            turns_db,
            run_id,
            {"query": query.strip(), "summary": compact, "backend": backend, "sources_count": len(sources), "files": files},
        )
    return {
        "run_id": run_id,
        "learning_id": learning_id,
        "timestamp": ts,
        "query": query.strip(),
        "backend": backend,
        "summary": compact,
        "findings_count": len(findings),
        "constraints_count": len(constraints),
        "sources_count": len(sources),
    }


def list_research_runs(workspace: Path, limit: int = 10) -> List[Dict[str, Any]]:
    """List recent Deep Research runs recorded in .cs/cs_turns.db."""
    turns_db = get_turns_db_path(workspace.resolve())
    if not turns_db.exists():
        return []
    conn = sqlite3.connect(turns_db)
    conn.row_factory = sqlite3.Row
    init_research_table(conn)
    rows = conn.execute(
        "SELECT * FROM research_runs ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
    ).fetchall()
    conn.close()
    return [_row_to_run(r) for r in rows]


def get_research_run(workspace: Path, run_id: int) -> Optional[Dict[str, Any]]:
    """Fetch a single structured Deep Research run by ID."""
    turns_db = get_turns_db_path(workspace.resolve())
    if not turns_db.exists():
        return None
    conn = sqlite3.connect(turns_db)
    conn.row_factory = sqlite3.Row
    init_research_table(conn)
    row = conn.execute("SELECT * FROM research_runs WHERE id = ?", (int(run_id),)).fetchone()
    conn.close()
    return _row_to_run(row) if row else None


def get_swarm_research_context(workspace: Path, limit: int = 2) -> List[Dict[str, Any]]:
    """Return compact research runs (summary + negative constraints + top sources) for swarm packets."""
    runs = list_research_runs(workspace, limit=limit)
    packets: List[Dict[str, Any]] = []
    for run in runs:
        packets.append(
            {
                "run_id": run["run_id"],
                "query": run["query"][:120],
                "summary": run["summary"][:260],
                "constraints": run["constraints"][:4],
                "sources": run["sources"][:4],
            }
        )
    return packets


def gather_research_context(workspace: Path, query: str, limit: int = 5) -> Dict[str, Any]:
    """Collect a compact pre-research workspace snapshot across docs, codebase AST, and prior runs."""
    workspace = workspace.resolve()
    docs_hits: List[Dict[str, Any]] = []
    from .docs import get_docs_db_path, search_documents

    if get_docs_db_path(workspace).exists():
        res = search_documents(workspace, query, limit=int(limit), mode="auto")
        docs_hits = [
            {
                "file": h["rel_path"],
                "pages": f"{h['page_start']}-{h['page_end']}",
                "snippet": str(h.get("snippet", ""))[:220],
            }
            for h in res.get("results", [])[: int(limit)]
        ]

    code_symbols: List[Dict[str, Any]] = []
    if get_codebase_db_path(workspace).exists():
        from .fetch import fetch_context_data

        ctx = fetch_context_data(workspace, query)
        for item in (ctx.get("symbols") or [])[: int(limit)]:
            code_symbols.append(
                {
                    "file": item.get("file", ""),
                    "symbol": item.get("name", ""),
                    "kind": item.get("kind", ""),
                    "signature": str(item.get("signature", ""))[:160],
                }
            )

    prior_runs = get_swarm_research_context(workspace, limit=int(limit))
    from .research_board import list_research_boards

    active_boards = list_research_boards(workspace, include_all=True, status="open", limit=4)
    return {
        "workspace": str(workspace),
        "query": query,
        "docs_indexed": get_docs_db_path(workspace).exists(),
        "codebase_indexed": get_codebase_db_path(workspace).exists(),
        "local_docs": docs_hits,
        "codebase_symbols": code_symbols,
        "prior_research_runs": prior_runs,
        "active_boards": active_boards,
    }


def search_hn(
    query: str, max_results: int = 10, sort_by_date: bool = False, timeout: int = 15
) -> List[Dict[str, Any]]:
    """Query the zero-auth Hacker News Algolia API for practitioner discussions and links."""
    base_url = HN_ALGOLIA_BY_DATE_URL if sort_by_date else HN_ALGOLIA_SEARCH_URL
    params = urllib.parse.urlencode({"query": query, "tags": "story", "hitsPerPage": int(max_results)})
    req = urllib.request.Request(
        f"{base_url}?{params}",
        headers={"User-Agent": "ClearSet-Research-Agent/1.4 (mailto:research@clearset.local)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    hits = payload.get("hits", [])
    if not isinstance(hits, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in hits:
        if not isinstance(item, dict):
            continue
        oid = str(item.get("objectID") or "")
        out.append(
            {
                "object_id": oid,
                "title": str(item.get("title") or item.get("story_title") or "").strip(),
                "url": str(item.get("url") or f"https://news.ycombinator.com/item?id={oid}"),
                "hn_url": f"https://news.ycombinator.com/item?id={oid}" if oid else "",
                "author": str(item.get("author") or ""),
                "points": int(item.get("points") or 0),
                "num_comments": int(item.get("num_comments") or 0),
                "created_at": str(item.get("created_at") or ""),
            }
        )
    return out
