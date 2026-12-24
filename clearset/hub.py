#!/usr/bin/env python3
"""
ClearSet Global Context Hub (`cs hub`):
Cross-workspace SQLite WAL + FTS5 router for resuming active projects,
coursework, pinned working-memory notes, and Antigravity conversation threads.
"""

import datetime
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from clearset.hub_sync import (
    backfill_thread_workspaces_if_needed,
    collect_brain_artifacts,
    discover_projects,
    ensure_thread_workspaces_table,
    extract_transcript_turns,
    fetch_antigravity_titles,
    load_course_manifest,
    sync_thread_workspaces_for_transcript,
)

GLOBAL_HUB_DB = Path.home() / ".cs" / "context_hub.db"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS projects (
    path TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT DEFAULT 'project', status TEXT DEFAULT 'active',
    tags TEXT DEFAULT '', milestone TEXT DEFAULT '', phase TEXT DEFAULT '', task TEXT DEFAULT '',
    next_todo TEXT DEFAULT '', last_checkpoint_at TEXT DEFAULT '', updated_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS pins (
    id INTEGER PRIMARY KEY AUTOINCREMENT, topic_key TEXT NOT NULL UNIQUE, topic TEXT NOT NULL,
    note TEXT NOT NULL, kind TEXT DEFAULT 'pin', status TEXT DEFAULT 'active',
    project_path TEXT DEFAULT '', created_at TEXT DEFAULT '', updated_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS threads (
    conversation_id TEXT PRIMARY KEY, title TEXT DEFAULT '', last_user_intent TEXT DEFAULT '',
    last_outcome TEXT DEFAULT '', transcript_path TEXT DEFAULT '', brain_dir TEXT DEFAULT '',
    mtime REAL DEFAULT 0.0, file_size INTEGER DEFAULT 0, turn_count INTEGER DEFAULT 0,
    updated_at TEXT DEFAULT '', archived INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS thread_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL, step_index INTEGER NOT NULL,
    role TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT DEFAULT '', UNIQUE(conversation_id, step_index)
);
CREATE TABLE IF NOT EXISTS course_items (
    item_key TEXT PRIMARY KEY, course TEXT NOT NULL, title TEXT NOT NULL,
    path TEXT DEFAULT '', updated_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS sync_state (
    source TEXT PRIMARY KEY, mtime REAL DEFAULT 0.0, updated_at TEXT DEFAULT ''
);
CREATE VIRTUAL TABLE IF NOT EXISTS hub_fts USING fts5(
    doc_id UNINDEXED, doc_type UNINDEXED, title, body, tokenize='porter unicode61'
);
"""


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def get_hub_db_path(db_path: Optional[Path] = None) -> Path:
    """Resolve the global context hub SQLite database path."""
    if db_path is not None:
        return Path(db_path)
    env_path = os.environ.get("CLEARSET_HUB_DB", "").strip()
    return Path(env_path) if env_path else GLOBAL_HUB_DB


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    resolved = get_hub_db_path(db_path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(resolved)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_hub_db(db_path: Optional[Path] = None) -> Path:
    """Initialize global context hub tables and FTS5 index."""
    resolved = get_hub_db_path(db_path)
    conn = _connect(resolved)
    conn.executescript(_SCHEMA_SQL)
    ensure_thread_workspaces_table(conn)
    conn.commit()
    conn.close()
    return resolved


def _upsert_fts(cur: sqlite3.Cursor, doc_id: str, doc_type: str, title: str, body: str) -> None:
    cur.execute("DELETE FROM hub_fts WHERE doc_id = ? AND doc_type = ?", (doc_id, doc_type))
    cur.execute(
        "INSERT INTO hub_fts (doc_id, doc_type, title, body) VALUES (?, ?, ?, ?)",
        (doc_id, doc_type, title, body),
    )


def _fts_queries(raw_query: str) -> List[str]:
    tokens = re.findall(r"[A-Za-z0-9_]+", raw_query or "")
    if not tokens:
        return []
    quoted = [f'"{t}"' for t in tokens[:10]]
    queries = [" AND ".join(quoted)]
    if len(quoted) > 1:
        queries.append(" OR ".join(quoted))
    return queries


def _sync_projects(cur: sqlite3.Cursor, now: str, roots: Optional[List[Tuple[Path, int, str]]]) -> int:
    count = 0
    for proj in discover_projects(roots):
        cur.execute("SELECT status, tags FROM projects WHERE path = ?", (proj["path"],))
        existing = cur.fetchone()
        status = existing["status"] if existing else "active"
        default_tags = proj.get("default_tags", proj["kind"])
        tags = existing["tags"] if (existing and existing["tags"] and existing["tags"] != proj["kind"]) else default_tags
        cur.execute(
            "INSERT INTO projects (path, name, kind, status, tags, milestone, phase, task, next_todo, last_checkpoint_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(path) DO UPDATE SET name=excluded.name, kind=excluded.kind, tags=excluded.tags, "
            "milestone=excluded.milestone, phase=excluded.phase, task=excluded.task, "
            "next_todo=excluded.next_todo, last_checkpoint_at=excluded.last_checkpoint_at, updated_at=excluded.updated_at",
            (
                proj["path"], proj["name"], proj["kind"], status, tags,
                proj["milestone"], proj["phase"], proj["task"], proj["next_todo"],
                proj["last_checkpoint_at"], now,
            ),
        )
        body = " ".join(p for p in (proj["kind"], tags, proj["milestone"], proj["phase"], proj["task"], proj["next_todo"], proj["path"]) if p)
        _upsert_fts(cur, proj["path"], "project", proj["name"], body)
        count += 1
    return count


def _sync_courses(cur: sqlite3.Cursor, now: str, manifest_path: Optional[Path]) -> int:
    target = manifest_path or (Path.home() / "D" / "media" / "courses" / ".manifest.json")
    if not target.exists():
        return 0
    mtime = target.stat().st_mtime
    cur.execute("SELECT mtime FROM sync_state WHERE source = ?", (str(target),))
    row = cur.fetchone()
    if row and abs(float(row["mtime"]) - mtime) < 1e-6:
        return 0
    items = load_course_manifest(target)
    for item in items:
        cur.execute(
            "INSERT INTO course_items (item_key, course, title, path, updated_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(item_key) DO UPDATE SET course=excluded.course, title=excluded.title, path=excluded.path, updated_at=excluded.updated_at",
            (item["item_key"], item["course"], item["title"], item["path"], item["updated_at"]),
        )
        _upsert_fts(cur, item["item_key"], "course", f"{item['course']} {item['title']}", item["path"])
    cur.execute(
        "INSERT INTO sync_state (source, mtime, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(source) DO UPDATE SET mtime=excluded.mtime, updated_at=excluded.updated_at",
        (str(target), mtime, now),
    )
    return len(items)


def _sync_threads(cur: sqlite3.Cursor, brain_dir: Optional[Path], fetch_titles: bool) -> int:
    root = brain_dir or Path(os.environ.get("CLEARSET_BRAIN_DIR") or (Path.home() / ".gemini" / "antigravity-cli" / "brain"))
    if not root.exists():
        return 0
    titles = fetch_antigravity_titles() if fetch_titles else {}
    updated = 0
    for t_path in root.glob("*/.system_generated/logs/transcript.jsonl"):
        b_dir = t_path.parent.parent.parent
        cid = b_dir.name
        st = t_path.stat()
        cur.execute("SELECT mtime, file_size, title, archived FROM threads WHERE conversation_id = ?", (cid,))
        existing = cur.fetchone()
        live = titles.get(cid, {})
        if existing and abs(float(existing["mtime"]) - st.st_mtime) < 1e-6 and int(existing["file_size"]) == st.st_size:
            if live and (live.get("title") and live["title"] != existing["title"] or live.get("archived", 0) != existing["archived"]):
                cur.execute(
                    "UPDATE threads SET title = ?, archived = ? WHERE conversation_id = ?",
                    (live.get("title") or existing["title"], int(live.get("archived", existing["archived"])), cid),
                )
            continue

        turns, card = extract_transcript_turns(t_path)
        title = live.get("title") or (existing["title"] if existing and existing["title"] else "") or card["fallback_title"]
        archived = int(live.get("archived", existing["archived"] if existing else 0))
        updated_at = live.get("updated_at") or card["updated_at"]

        cur.execute(
            "INSERT INTO threads (conversation_id, title, last_user_intent, last_outcome, transcript_path, brain_dir, mtime, file_size, turn_count, updated_at, archived) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(conversation_id) DO UPDATE SET title=excluded.title, last_user_intent=excluded.last_user_intent, "
            "last_outcome=excluded.last_outcome, transcript_path=excluded.transcript_path, brain_dir=excluded.brain_dir, "
            "mtime=excluded.mtime, file_size=excluded.file_size, turn_count=excluded.turn_count, updated_at=excluded.updated_at, archived=excluded.archived",
            (
                cid, title, card["last_user_intent"], card["last_outcome"],
                str(t_path), str(b_dir), st.st_mtime, st.st_size, len(turns), updated_at, archived,
            ),
        )
        cur.execute("DELETE FROM thread_turns WHERE conversation_id = ?", (cid,))
        cur.executemany(
            "INSERT OR REPLACE INTO thread_turns (conversation_id, step_index, role, text, created_at) VALUES (?, ?, ?, ?, ?)",
            [(cid, t["step_index"], t["role"], t["text"], t["created_at"]) for t in turns],
        )
        artifacts = collect_brain_artifacts(b_dir)
        fts_body = " ".join(t["text"] for t in turns)
        if artifacts:
            fts_body = f"{fts_body} {artifacts}".strip()
        _upsert_fts(cur, cid, "thread", title, fts_body)
        sync_thread_workspaces_for_transcript(cur, cid, t_path, st.st_mtime)
        updated += 1
    return updated


def sync_hub(
    db_path: Optional[Path] = None,
    roots: Optional[List[Tuple[Path, int, str]]] = None,
    brain_dir: Optional[Path] = None,
    manifest_path: Optional[Path] = None,
    fetch_titles: bool = True,
) -> Dict[str, int]:
    """Incrementally sync projects, coursework manifests, and Antigravity transcripts."""
    init_hub_db(db_path)
    conn = _connect(db_path)
    cur = conn.cursor()
    now = _utc_now()
    projects_count = _sync_projects(cur, now, roots)
    courses_count = _sync_courses(cur, now, manifest_path)
    threads_count = _sync_threads(cur, brain_dir, fetch_titles)
    backfill_thread_workspaces_if_needed(cur)
    conn.commit()
    conn.close()
    return {"projects": projects_count, "courses": courses_count, "threads": threads_count}


def hub_keep(
    topic: str,
    note: str,
    kind: str = "pin",
    status: str = "active",
    project_path: str = "",
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Save, update, or resolve/supersede a cross-session pinned note or decision."""
    init_hub_db(db_path)
    conn = _connect(db_path)
    cur = conn.cursor()
    now = _utc_now()
    topic_key = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-") or "note"
    cur.execute(
        "INSERT INTO pins (topic_key, topic, note, kind, status, project_path, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(topic_key) DO UPDATE SET topic=excluded.topic, note=excluded.note, "
        "kind=excluded.kind, status=excluded.status, project_path=excluded.project_path, updated_at=excluded.updated_at",
        (topic_key, topic.strip(), note.strip(), kind, status, project_path, now, now),
    )
    _upsert_fts(cur, topic_key, "pin", topic.strip(), f"{kind} {note.strip()} {project_path}".strip())
    conn.commit()
    conn.close()
    return {"status": "ok", "topic_key": topic_key, "topic": topic.strip(), "pin_status": status}


def hub_manage_project(
    path: str = "",
    status: Optional[str] = None,
    tags: Optional[str] = None,
    scan: bool = False,
    db_path: Optional[Path] = None,
    roots: Optional[List[Tuple[Path, int, str]]] = None,
) -> Dict[str, Any]:
    """Update a project's status/tags (e.g. deprecated) or trigger a root scan."""
    init_hub_db(db_path)
    if scan:
        sync_hub(db_path=db_path, roots=roots, fetch_titles=False)
    if not path:
        return {"status": "ok", "scanned": scan}

    resolved = str(Path(path).expanduser().resolve())
    conn = _connect(db_path)
    cur = conn.cursor()
    now = _utc_now()
    cur.execute("SELECT * FROM projects WHERE path = ? OR name = ?", (resolved, path))
    row = cur.fetchone()
    if row:
        new_status = status if status is not None else row["status"]
        new_tags = tags if tags is not None else row["tags"]
        cur.execute(
            "UPDATE projects SET status = ?, tags = ?, updated_at = ? WHERE path = ?",
            (new_status, new_tags, now, row["path"]),
        )
        body = " ".join(p for p in (row["kind"], new_tags, row["milestone"], row["phase"], row["task"], row["next_todo"], row["path"]) if p)
        _upsert_fts(cur, row["path"], "project", row["name"], body)
        target_path, target_name = row["path"], row["name"]
    else:
        p_obj = Path(resolved)
        new_status = status or "active"
        new_tags = tags or "project"
        cur.execute(
            "INSERT INTO projects (path, name, kind, status, tags, updated_at) VALUES (?, ?, 'project', ?, ?, ?)",
            (resolved, p_obj.name, new_status, new_tags, now),
        )
        _upsert_fts(cur, resolved, "project", p_obj.name, f"{new_tags} {resolved}")
        target_path, target_name = resolved, p_obj.name
    conn.commit()
    conn.close()
    return {"status": "ok", "name": target_name, "path": target_path, "project_status": new_status, "tags": new_tags}


def _row_to_brief_item(doc_type: str, row: sqlite3.Row, detail: str) -> Dict[str, Any]:
    if doc_type == "project":
        item = {"type": "project", "name": row["name"], "kind": row["kind"], "path": row["path"], "next_todo": row["next_todo"], "updated_at": row["last_checkpoint_at"] or row["updated_at"]}
        if detail == "verbose":
            item.update({"milestone": row["milestone"], "phase": row["phase"], "task": row["task"], "status": row["status"]})
        return item
    if doc_type == "pin":
        return {"type": "pin", "topic": row["topic"], "note": row["note"] if detail == "verbose" else row["note"][:140], "kind": row["kind"], "updated_at": row["updated_at"]}
    if doc_type == "thread":
        item = {"type": "thread", "id": row["conversation_id"][:8], "conversation_id": row["conversation_id"], "title": row["title"], "intent": row["last_user_intent"], "outcome": row["last_outcome"], "updated_at": row["updated_at"]}
        return item
    return {"type": "course", "course": row["course"], "title": row["title"], "path": row["path"], "updated_at": row["updated_at"]}


def _resolve_fts_doc(
    cur: sqlite3.Cursor, doc_type: str, doc_id: str, include_deprecated: bool
) -> Optional[sqlite3.Row]:
    if doc_type == "project":
        cur.execute("SELECT * FROM projects WHERE path = ?", (doc_id,))
        row = cur.fetchone()
        return row if row and (include_deprecated or row["status"] not in ("deprecated", "archived")) else None
    if doc_type == "pin":
        cur.execute("SELECT * FROM pins WHERE topic_key = ? AND status = 'active'", (doc_id,))
        return cur.fetchone()
    if doc_type == "thread":
        cur.execute("SELECT * FROM threads WHERE conversation_id = ?", (doc_id,))
        row = cur.fetchone()
        return row if row and (include_deprecated or not row["archived"]) else None
    cur.execute("SELECT * FROM course_items WHERE item_key = ?", (doc_id,))
    return cur.fetchone()


def hub_search(
    query: str,
    scope: str = "all",
    limit: int = 5,
    detail: str = "brief",
    include_deprecated: bool = False,
    db_path: Optional[Path] = None,
    sync: bool = True,
) -> Dict[str, Any]:
    """Search projects, pins, coursework, and cleaned Antigravity threads via SQLite FTS5."""
    sync_hub(db_path=db_path) if sync else init_hub_db(db_path)
    conn = _connect(db_path)
    cur = conn.cursor()
    scope_map = {"projects": ("project",), "pins": ("pin",), "threads": ("thread",), "courses": ("course",)}
    allowed = scope_map.get(scope, ("pin", "project", "thread", "course"))
    placeholders = ",".join("?" for _ in allowed)

    hits: List[Tuple[str, str, str]] = []
    for fts_q in _fts_queries(query):
        if scope == "all":
            # Prioritize matching pins and active projects before general threads/courses.
            for dt in ("pin", "project", "thread", "course"):
                cur.execute(
                    "SELECT doc_id, doc_type, snippet(hub_fts, 3, '', '', '...', 18) AS snip "
                    "FROM hub_fts WHERE hub_fts MATCH ? AND doc_type = ? ORDER BY bm25(hub_fts) LIMIT ?",
                    (fts_q, dt, limit),
                )
                hits.extend((r["doc_id"], r["doc_type"], r["snip"]) for r in cur.fetchall())
        else:
            cur.execute(
                f"SELECT doc_id, doc_type, snippet(hub_fts, 3, '', '', '...', 18) AS snip "
                f"FROM hub_fts WHERE hub_fts MATCH ? AND doc_type IN ({placeholders}) ORDER BY bm25(hub_fts) LIMIT ?",
                (fts_q, *allowed, limit * 3),
            )
            hits = [(r["doc_id"], r["doc_type"], r["snip"]) for r in cur.fetchall()]
        if hits:
            break

    results: List[Dict[str, Any]] = []
    seen: set = set()
    for doc_id, doc_type, snip in hits:
        if (doc_type, doc_id) in seen or len(results) >= limit:
            continue
        seen.add((doc_type, doc_id))
        row = _resolve_fts_doc(cur, doc_type, doc_id, include_deprecated)
        if not row:
            continue
        item = _row_to_brief_item(doc_type, row, detail)
        if detail == "verbose" and snip:
            item["snippet"] = snip
        results.append(item)
    conn.close()
    return {"query": query, "scope": scope, "count": len(results), "results": results}


def hub_thread(
    conversation_id: str,
    mode: str = "summary",
    limit: int = 4,
    step_start: Optional[int] = None,
    db_path: Optional[Path] = None,
    sync: bool = True,
) -> Dict[str, Any]:
    """Fetch a compact thread summary or clean user/model turns on demand."""
    sync_hub(db_path=db_path) if sync else init_hub_db(db_path)
    conn = _connect(db_path)
    cur = conn.cursor()
    cur.execute(
        "SELECT * FROM threads WHERE conversation_id = ? OR conversation_id LIKE ? ORDER BY updated_at DESC LIMIT 1",
        (conversation_id, f"{conversation_id}%"),
    )
    thread = cur.fetchone()
    if not thread:
        conn.close()
        return {"error": f"Thread not found: {conversation_id}"}

    cid = thread["conversation_id"]
    out: Dict[str, Any] = {
        "conversation_id": cid, "title": thread["title"], "updated_at": thread["updated_at"],
        "turn_count": thread["turn_count"], "last_user_intent": thread["last_user_intent"], "last_outcome": thread["last_outcome"],
    }
    if mode == "summary":
        b_dir = Path(thread["brain_dir"]) if thread["brain_dir"] else None
        if b_dir and b_dir.exists():
            artifacts = [p.name for p in sorted(b_dir.glob("*.md")) if not p.name.startswith(".")]
            if artifacts:
                out["artifacts"] = artifacts
    elif mode == "slice" and step_start is not None:
        cur.execute("SELECT step_index, role, text, created_at FROM thread_turns WHERE conversation_id = ? AND step_index >= ? ORDER BY step_index ASC LIMIT ?", (cid, step_start, limit))
        out["turns"] = [dict(r) for r in cur.fetchall()]
    else:
        cur.execute("SELECT step_index, role, text, created_at FROM thread_turns WHERE conversation_id = ? ORDER BY step_index DESC LIMIT ?", (cid, limit))
        out["turns"] = list(reversed([dict(r) for r in cur.fetchall()]))
    conn.close()
    return out


def _active_project_items(cur: sqlite3.Cursor, include_deprecated: bool, limit: int, detail: str) -> List[Dict[str, Any]]:
    clause = "" if include_deprecated else "WHERE status NOT IN ('deprecated', 'archived')"
    cur.execute(f"SELECT * FROM projects {clause} ORDER BY last_checkpoint_at DESC, updated_at DESC LIMIT ?", (limit,))
    return [_row_to_brief_item("project", r, detail) for r in cur.fetchall()]


def hub_resume(
    hint: str = "",
    detail: str = "brief",
    include_deprecated: bool = False,
    limit: int = 5,
    db_path: Optional[Path] = None,
    sync: bool = True,
) -> Dict[str, Any]:
    """Route /cs-resume cleanly across active projects, courses, pins, and past threads."""
    if hint and hint.strip():
        res = hub_search(hint.strip(), scope="all", limit=limit, detail=detail, include_deprecated=include_deprecated, db_path=db_path, sync=sync)
        projs = [r for r in res["results"] if r["type"] == "project"]
        pins = [r for r in res["results"] if r["type"] == "pin"]
        if not projs and not pins:
            conn = _connect(db_path)
            res["active_projects"] = _active_project_items(conn.cursor(), include_deprecated, max(limit, 6), detail)
            conn.close()
            res["needs_clarification"] = True
            res["clarification_reason"] = f"No active project or pinned note matched '{hint.strip()}'."
        elif len(projs) > 1:
            res["needs_clarification"] = True
            res["clarification_reason"] = f"Multiple projects matched '{hint.strip()}'."
        else:
            res["needs_clarification"] = False
        return res

    sync_hub(db_path=db_path) if sync else init_hub_db(db_path)
    conn = _connect(db_path)
    cur = conn.cursor()

    cur.execute("SELECT * FROM pins WHERE status = 'active' ORDER BY updated_at DESC LIMIT ?", (limit,))
    pins = [_row_to_brief_item("pin", r, detail) for r in cur.fetchall()]
    projects = _active_project_items(cur, include_deprecated, limit, detail)

    arch_clause = "" if include_deprecated else "WHERE archived = 0"
    cur.execute(f"SELECT * FROM threads {arch_clause} ORDER BY updated_at DESC LIMIT ?", (limit,))
    threads = [_row_to_brief_item("thread", r, detail) for r in cur.fetchall()]
    conn.close()

    return {
        "mode": "board",
        "detail": detail,
        "needs_clarification": True,
        "clarification_reason": "No workspace checkpoint found here and no project or topic hint was given.",
        "pins": pins,
        "projects": projects,
        "recent_threads": threads,
    }
