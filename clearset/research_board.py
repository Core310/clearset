"""
ClearSet Cross-Session Research Debate Board (clearset/research_board.py).
Provides a portable, tool-agnostic SQLite WAL message board inside .cs/cs_turns.db
(or ~/.cs/global_research.db for uninitialized folders) so subagents and cross-tmux
main agents can observe live research activity, post threaded claims/challenges/rebuttals,
and finalize verified findings into research_runs and cs-fetch swarm-packet.
"""

import datetime
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .engine import get_turns_db_path, init_turns_db
from .research_store import record_research_run

GLOBAL_BOARDS_DB_ENV = "CLEARSET_GLOBAL_RESEARCH_DB"
VALID_POST_KINDS = {"STATUS", "CLAIM", "EVIDENCE", "CHALLENGE", "REBUTTAL", "CONCESSION", "NOTE", "VERDICT"}


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def get_global_boards_db_path() -> Path:
    """Return global fallback DB path for uninitialized workspaces without .cs/ or .cta/."""
    env_val = os.environ.get(GLOBAL_BOARDS_DB_ENV, "").strip()
    return Path(env_val).expanduser() if env_val else Path.home() / ".cs" / "global_research.db"


def _resolve_hub_db_path(hub_db_path: Optional[Path] = None) -> Optional[Path]:
    if hub_db_path is not None:
        return Path(hub_db_path)
    if "CLEARSET_HUB_DB" in os.environ:
        raw = os.environ.get("CLEARSET_HUB_DB", "").strip()
        return Path(raw) if raw else None
    return Path.home() / ".cs" / "context_hub.db"


def resolve_board_db_path(workspace: Path, force_workspace: bool = False) -> Tuple[Path, bool]:
    """Resolve the SQLite DB holding research boards for workspace without creating stray .cs/ dirs."""
    ws = Path(workspace).resolve()
    has_cs = (ws / ".cs").exists() or (ws / ".cta").exists()
    if has_cs or force_workspace:
        return get_turns_db_path(ws), True
    return get_global_boards_db_path(), False


def resolve_project_workspace(
    project_hint: Optional[str], fallback: Path, hub_db_path: Optional[Path] = None
) -> Path:
    """Resolve --project <name|path> using ~/.cs/context_hub.db active projects table."""
    if not project_hint or not str(project_hint).strip():
        return Path(fallback).resolve()
    hint = str(project_hint).strip()
    direct = Path(hint).expanduser()
    if direct.exists():
        return direct.resolve()
    hub_db = _resolve_hub_db_path(hub_db_path)
    if hub_db is None or not hub_db.exists():
        return Path(fallback).resolve()
    try:
        conn = sqlite3.connect(f"file:{hub_db}?mode=ro", uri=True, timeout=1.0)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT path FROM projects WHERE lower(name) = lower(?) ORDER BY updated_at DESC LIMIT 1",
                (hint,),
            ).fetchone()
            if not row:
                row = conn.execute(
                    "SELECT path FROM projects WHERE lower(name) LIKE lower(?) OR lower(path) LIKE lower(?) "
                    "ORDER BY status = 'active' DESC, updated_at DESC LIMIT 1",
                    (f"%{hint}%", f"%{hint}%"),
                ).fetchone()
            return Path(row["path"]).resolve() if row else Path(fallback).resolve()
        finally:
            conn.close()
    except sqlite3.Error:
        return Path(fallback).resolve()


def init_board_tables(conn: sqlite3.Connection) -> None:
    """Create WAL-safe research_boards and research_board_posts tables."""
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        PRAGMA busy_timeout=5000;
        PRAGMA foreign_keys=ON;

        CREATE TABLE IF NOT EXISTS research_boards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workspace_path TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            query TEXT NOT NULL,
            mode TEXT DEFAULT 'engineering',
            status TEXT DEFAULT 'open',
            participants_json TEXT DEFAULT '[]',
            research_run_id INTEGER
        );

        CREATE TABLE IF NOT EXISTS research_board_posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            board_id INTEGER NOT NULL,
            round_num INTEGER DEFAULT 1,
            from_agent TEXT NOT NULL,
            to_agent TEXT DEFAULT 'ALL',
            kind TEXT NOT NULL,
            reply_to INTEGER,
            content TEXT NOT NULL,
            sources_json TEXT DEFAULT '[]',
            timestamp TEXT NOT NULL,
            FOREIGN KEY(board_id) REFERENCES research_boards(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_rbp_board_id ON research_board_posts(board_id, id);
        """
    )


def _open_writable_board_db(workspace: Path, force_workspace: bool = False) -> Tuple[sqlite3.Connection, Path, bool]:
    db_path, is_ws = resolve_board_db_path(workspace, force_workspace=force_workspace)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if is_ws and not db_path.exists():
        init_turns_db(db_path)
    conn = sqlite3.connect(db_path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    init_board_tables(conn)
    return conn, db_path, is_ws


def _open_readonly_board_db(db_path: Path) -> Optional[sqlite3.Connection]:
    if not db_path.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.5)
        conn.row_factory = sqlite3.Row
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_boards'"
        ).fetchone()
        if not has_tbl:
            conn.close()
            return None
        return conn
    except sqlite3.Error:
        return None


def _clean_str_list(items: Any, limit: int = 20) -> List[str]:
    if not isinstance(items, list):
        return []
    out: List[str] = []
    for raw in items:
        val = " ".join(str(raw).split()).strip()
        if val and val not in out:
            out.append(val)
        if len(out) >= limit:
            break
    return out


def start_research_board(
    workspace: Path, query: str, mode: str = "engineering", participants: Optional[List[str]] = None, force_workspace: bool = False
) -> Dict[str, Any]:
    """Open a new ClearSet research debate board inside SQLite."""
    ws = Path(workspace).resolve()
    conn, db_path, is_ws = _open_writable_board_db(ws, force_workspace=force_workspace)
    ts = _utc_now_iso()
    agents = _clean_str_list(participants or [], limit=20)
    try:
        cur = conn.execute(
            "INSERT INTO research_boards (workspace_path, timestamp, updated_at, query, mode, status, participants_json) "
            "VALUES (?, ?, ?, ?, ?, 'open', ?)",
            (str(ws), ts, ts, query.strip(), mode.strip() or "engineering", json.dumps(agents)),
        )
        board_id = int(cur.lastrowid or 0)
        conn.commit()
    finally:
        conn.close()
    return {
        "board_id": board_id, "workspace": str(ws), "db_path": str(db_path),
        "workspace_scoped": is_ws, "query": query.strip(), "mode": mode.strip() or "engineering",
        "status": "open", "participants": agents, "timestamp": ts,
    }


def _record_board_post(
    conn: sqlite3.Connection, board_id: int, row_data: Tuple[Any, ...], participants: List[str], sender: str, ts: str
) -> int:
    cur = conn.execute(
        "INSERT INTO research_board_posts "
        "(board_id, round_num, from_agent, to_agent, kind, reply_to, content, sources_json, timestamp) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        row_data,
    )
    post_id = int(cur.lastrowid or 0)
    if sender not in participants:
        participants.append(sender)
    conn.execute(
        "UPDATE research_boards SET updated_at = ?, participants_json = ? WHERE id = ?",
        (ts, json.dumps(participants), int(board_id)),
    )
    return post_id


def post_board_message(
    workspace: Path,
    board_id: int,
    from_agent: str,
    kind: str,
    content: str,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Append a threaded, cited post to an open ClearSet research board (BEGIN IMMEDIATE WAL-safe)."""
    opts = meta or {}
    norm_kind = str(kind or "NOTE").strip().upper()
    if norm_kind not in VALID_POST_KINDS:
        raise ValueError(f"Unsupported post kind '{kind}'. Allowed: {sorted(VALID_POST_KINDS)}")

    conn, db_path, _ = _open_writable_board_db(workspace, force_workspace=bool(opts.get("force_workspace")))
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        board = conn.execute("SELECT id, participants_json FROM research_boards WHERE id = ?", (int(board_id),)).fetchone()
        if not board:
            raise ValueError(f"Research board #{board_id} not found in {db_path}")
        ts = _utc_now_iso()
        sender = str(from_agent or "agent").strip() or "agent"
        to_agent = str(opts.get("to_agent") or "ALL").strip() or "ALL"
        round_num = max(1, int(opts.get("round_num", 1)))
        reply_to = int(opts["reply_to"]) if opts.get("reply_to") is not None else None
        sources = _clean_str_list(opts.get("sources") or [], limit=20)
        row_data = (int(board_id), round_num, sender, to_agent, norm_kind, reply_to, content.strip(), json.dumps(sources), ts)
        post_id = _record_board_post(conn, board_id, row_data, json.loads(board["participants_json"] or "[]"), sender, ts)
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return {
        "post_id": post_id, "board_id": int(board_id), "round_num": round_num,
        "from_agent": sender, "to_agent": to_agent, "kind": norm_kind,
        "reply_to": reply_to, "sources": sources, "timestamp": ts,
    }


def _row_to_post(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "post_id": int(row["id"]), "board_id": int(row["board_id"]), "round_num": int(row["round_num"]),
        "from_agent": str(row["from_agent"]), "to_agent": str(row["to_agent"]), "kind": str(row["kind"]),
        "reply_to": row["reply_to"], "content": str(row["content"]),
        "sources": json.loads(row["sources_json"] or "[]"), "timestamp": str(row["timestamp"]),
    }


def _compute_unanswered_challenges(
    posts: List[Dict[str, Any]], for_agent: Optional[str] = None
) -> List[Dict[str, Any]]:
    answered_ids = {
        int(p["reply_to"])
        for p in posts
        if p["kind"] in {"REBUTTAL", "CONCESSION"} and p.get("reply_to") is not None
    }
    target = (for_agent or "").strip().lower()
    open_challenges: List[Dict[str, Any]] = []
    for p in posts:
        if p["kind"] != "CHALLENGE" or p["post_id"] in answered_ids:
            continue
        if target and p["to_agent"].lower() not in {target, "all"}:
            continue
        open_challenges.append(p)
    return open_challenges


def _filter_board_posts(all_posts: List[Dict[str, Any]], opts: Dict[str, Any]) -> List[Dict[str, Any]]:
    since_id = int(opts.get("since_id") or 0)
    for_agent = str(opts.get("for_agent") or "").strip().lower()
    round_num = opts.get("round_num")
    limit = int(opts.get("limit") or 0)
    filtered = [
        p for p in all_posts
        if p["post_id"] > since_id
        and (round_num is None or p["round_num"] == int(round_num))
        and (not for_agent or p["to_agent"].lower() in {for_agent, "all"} or p["from_agent"].lower() == for_agent)
    ]
    return filtered[-limit:] if limit > 0 else filtered


def read_research_board(
    workspace: Path, board_id: int, filters: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Read board metadata, threaded posts, per-agent latest activity, and unanswered challenges."""
    opts = filters or {}
    db_path, _ = resolve_board_db_path(workspace)
    conn = _open_readonly_board_db(db_path)
    if conn is None:
        return {"error": f"No research boards found in {db_path}", "board_id": int(board_id)}
    try:
        board = conn.execute("SELECT * FROM research_boards WHERE id = ?", (int(board_id),)).fetchone()
        if not board:
            return {"error": f"Research board #{board_id} not found", "board_id": int(board_id)}
        all_rows = conn.execute(
            "SELECT * FROM research_board_posts WHERE board_id = ? ORDER BY id ASC", (int(board_id),)
        ).fetchall()
    finally:
        conn.close()

    all_posts = [_row_to_post(r) for r in all_rows]
    for_agent = str(opts.get("for_agent") or "").strip()
    latest = {
        p["from_agent"]: {"post_id": p["post_id"], "round_num": p["round_num"], "kind": p["kind"], "snippet": p["content"][:140], "timestamp": p["timestamp"]}
        for p in all_posts
    }
    return {
        "board_id": int(board["id"]), "workspace": str(board["workspace_path"]),
        "query": str(board["query"]), "mode": str(board["mode"]), "status": str(board["status"]),
        "participants": json.loads(board["participants_json"] or "[]"),
        "research_run_id": board["research_run_id"], "total_posts": len(all_posts),
        "posts": _filter_board_posts(all_posts, opts), "latest_by_agent": latest,
        "unanswered_challenges": _compute_unanswered_challenges(all_posts, for_agent=for_agent or None),
        "updated_at": str(board["updated_at"]),
    }


def _scan_db_boards(db_path: Path, project_name: str, status: Optional[str]) -> List[Dict[str, Any]]:
    conn = _open_readonly_board_db(db_path)
    if conn is None:
        return []
    try:
        sql = "SELECT * FROM research_boards"
        params: Tuple[Any, ...] = ()
        if status:
            sql += " WHERE status = ?"
            params = (status,)
        sql += " ORDER BY updated_at DESC LIMIT 20"
        boards = conn.execute(sql, params).fetchall()
        out: List[Dict[str, Any]] = []
        for b in boards:
            posts = [_row_to_post(r) for r in conn.execute(
                "SELECT * FROM research_board_posts WHERE board_id = ? ORDER BY id ASC", (int(b["id"]),)
            ).fetchall()]
            open_ch = _compute_unanswered_challenges(posts)
            last = posts[-1] if posts else None
            out.append({
                "board_id": int(b["id"]),
                "project_name": project_name or Path(b["workspace_path"]).name,
                "workspace": str(b["workspace_path"]),
                "query": str(b["query"]),
                "mode": str(b["mode"]),
                "status": str(b["status"]),
                "participants": json.loads(b["participants_json"] or "[]"),
                "post_count": len(posts),
                "open_challenges": len(open_ch),
                "latest_post": f"[{last['from_agent']}:{last['kind']}] {last['content'][:120]}" if last else "",
                "research_run_id": b["research_run_id"],
                "updated_at": str(b["updated_at"]),
            })
        return out
    finally:
        conn.close()


def _collect_hub_project_dbs(hub_db_path: Optional[Path]) -> List[Tuple[Path, str]]:
    hub_db = _resolve_hub_db_path(hub_db_path)
    if hub_db is None or not hub_db.exists():
        return []
    found: List[Tuple[Path, str]] = []
    try:
        conn = sqlite3.connect(f"file:{hub_db}?mode=ro", uri=True, timeout=1.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT path, name FROM projects WHERE status = 'active'").fetchall()
            for r in rows:
                found.append((get_turns_db_path(Path(r["path"])), str(r["name"])))
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return found


def list_research_boards(
    workspace: Optional[Path] = None,
    include_all: bool = False,
    status: Optional[str] = None,
    limit: int = 15,
    hub_db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """List research boards in the current workspace or across all active ClearSet workspaces."""
    targets: List[Tuple[Path, str]] = []
    if workspace is not None:
        ws = Path(workspace).resolve()
        db_path, _ = resolve_board_db_path(ws)
        targets.append((db_path, ws.name))
    if include_all:
        targets.extend(_collect_hub_project_dbs(hub_db_path))
        targets.append((get_global_boards_db_path(), "global"))

    seen_dbs = set()
    items: List[Dict[str, Any]] = []
    for db_path, proj_name in targets:
        resolved = db_path.resolve()
        if resolved in seen_dbs:
            continue
        seen_dbs.add(resolved)
        items.extend(_scan_db_boards(resolved, proj_name, status))

    items.sort(key=lambda x: x["updated_at"], reverse=True)
    return items[: max(1, int(limit))]


def render_research_board(workspace: Path, board_id: int) -> str:
    """Render a ClearSet research board as clean terminal Markdown."""
    data = read_research_board(workspace, board_id)
    if "error" in data:
        return str(data["error"])
    lines = [
        f"## ClearSet Research Board #{data['board_id']} [{data['status']}]",
        f"- Workspace: {data['workspace']}",
        f"- Query: {data['query']}",
        f"- Mode: {data['mode']} | Participants: {', '.join(data['participants']) or 'none'}",
        f"- Posts: {data['total_posts']} | Unanswered Challenges: {len(data['unanswered_challenges'])}",
        "",
    ]
    for p in data["posts"]:
        ref = f" re:#{p['reply_to']}" if p.get("reply_to") is not None else ""
        lines.append(f"- [#{p['post_id']}] R{p['round_num']} {p['from_agent']} -> {p['to_agent']} ({p['kind']}{ref}): {p['content']}")
        if p["sources"]:
            lines.append(f"  Sources: {', '.join(p['sources'][:6])}")
    return "\n".join(lines)


def _merge_board_sources(explicit: List[str], posts: List[Dict[str, Any]]) -> List[str]:
    merged = list(explicit)
    for p in posts:
        for src in p.get("sources", []):
            if src not in merged:
                merged.append(src)
    return merged[:20]


def finalize_research_board(
    workspace: Path, board_id: int, summary: str, details: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Finalize a board, append VERDICT, preserve unanswered challenges, and persist research_runs."""
    ws = Path(workspace).resolve()
    opts = details or {}
    before = read_research_board(ws, board_id)
    if "error" in before:
        return before

    unanswered = [
        f"Unresolved challenge #{c['post_id']} ({c['from_agent']} -> {c['to_agent']}): {c['content'][:160]}"
        for c in before.get("unanswered_challenges", [])
    ]
    post_board_message(
        ws, board_id, str(opts.get("by") or "synthesizer"), "VERDICT", summary,
        {"round_num": int(opts.get("round_num", 4)), "sources": opts.get("sources") or []},
    )

    should_record = opts.get("record_to_db")
    if should_record is None:
        should_record = (ws / ".cs").exists() or (ws / ".cta").exists()

    recorded = record_research_run(
        workspace=ws, query=before["query"], summary=f"{summary} [board #{board_id}]",
        backend=str(opts.get("backend") or "board-workflow"),
        details={
            "findings": list(opts.get("findings") or []),
            "constraints": list(opts.get("constraints") or []) + unanswered,
            "sources": _merge_board_sources(list(opts.get("sources") or []), before.get("posts", [])),
            "files": list(opts.get("files") or []),
            "log_learning": bool(opts.get("log_learning", True)),
        },
    ) if should_record else None

    conn, _, _ = _open_writable_board_db(ws)
    run_id = recorded["run_id"] if recorded else None
    try:
        conn.execute(
            "UPDATE research_boards SET status = 'finalized', updated_at = ?, research_run_id = ? WHERE id = ?",
            (_utc_now_iso(), run_id, int(board_id)),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "board_id": int(board_id), "status": "finalized", "workspace": str(ws),
        "research_run_id": run_id, "learning_id": recorded["learning_id"] if recorded else None,
        "unresolved_challenges": len(unanswered), "summary": summary,
    }
