#!/usr/bin/env python3
"""Per-workspace document indexing and FTS5 retrieval (.cs/cs_docs.db)."""

import datetime
import hashlib
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from clearset.doc_extract import (
    DOC_EXTENSIONS,
    DOC_IGNORED_DIRS,
    chunk_sections,
    collect_doc_files,
    extract_document,
)
from clearset.engine import get_cs_dir

DOCS_DB_NAME = "cs_docs.db"
__all__ = [
    "DOCS_DB_NAME", "DOC_EXTENSIONS", "DOC_IGNORED_DIRS", "chunk_sections",
    "get_docs_db_path", "init_docs_db", "index_documents", "search_documents",
    "read_document", "docs_status",
]


def get_docs_db_path(workspace: Path) -> Path:
    """Return path to per-workspace document database."""
    return get_cs_dir(Path(workspace).resolve()) / DOCS_DB_NAME


def _table_exists(cur: sqlite3.Cursor, name: str) -> bool:
    cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,))
    return cur.fetchone() is not None


def init_docs_db(db_path: Path) -> sqlite3.Connection:
    """Initialize SQLite WAL database with external-content FTS5 tables."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        PRAGMA busy_timeout=5000;
        PRAGMA foreign_keys=ON;

        CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rel_path TEXT UNIQUE NOT NULL,
            ext TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            sha256 TEXT NOT NULL DEFAULT '',
            page_count INTEGER NOT NULL DEFAULT 0,
            extract_status TEXT NOT NULL DEFAULT 'ok',
            error_msg TEXT NOT NULL DEFAULT '',
            indexed_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS doc_chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            chunk_index INTEGER NOT NULL,
            page_start INTEGER NOT NULL DEFAULT 1,
            page_end INTEGER NOT NULL DEFAULT 1,
            heading TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL,
            char_len INTEGER NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_doc_chunks_doc ON doc_chunks(doc_id, chunk_index);

        CREATE VIRTUAL TABLE IF NOT EXISTS doc_chunks_fts USING fts5(
            heading,
            content,
            content='doc_chunks',
            content_rowid='id',
            tokenize='porter unicode61'
        );

        CREATE TRIGGER IF NOT EXISTS doc_chunks_ai AFTER INSERT ON doc_chunks BEGIN
            INSERT INTO doc_chunks_fts(rowid, heading, content)
            VALUES (new.id, new.heading, new.content);
        END;

        CREATE TRIGGER IF NOT EXISTS doc_chunks_ad AFTER DELETE ON doc_chunks BEGIN
            INSERT INTO doc_chunks_fts(doc_chunks_fts, rowid, heading, content)
            VALUES ('delete', old.id, old.heading, old.content);
        END;

        CREATE TRIGGER IF NOT EXISTS doc_chunks_au AFTER UPDATE ON doc_chunks BEGIN
            INSERT INTO doc_chunks_fts(doc_chunks_fts, rowid, heading, content)
            VALUES ('delete', old.id, old.heading, old.content);
            INSERT INTO doc_chunks_fts(rowid, heading, content)
            VALUES (new.id, new.heading, new.content);
        END;

        CREATE TABLE IF NOT EXISTS docs_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """
    )
    conn.commit()
    return conn


def _delete_doc_chunks(cur: sqlite3.Cursor, doc_id: int) -> None:
    """Explicitly delete chunks (and embeddings if present) so FTS5 triggers fire."""
    if _table_exists(cur, "chunk_embeddings"):
        cur.execute(
            "DELETE FROM chunk_embeddings WHERE chunk_id IN (SELECT id FROM doc_chunks WHERE doc_id = ?)",
            (doc_id,),
        )
    cur.execute("DELETE FROM doc_chunks WHERE doc_id = ?", (doc_id,))


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            block = f.read(65536)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _record_too_large(
    cur: sqlite3.Cursor, existing: Optional[sqlite3.Row], rel: str, ext: str, size: int, mtime_ns: int, limit: int, now: str
) -> None:
    msg = f"exceeds {limit} bytes"
    if existing:
        _delete_doc_chunks(cur, existing["id"])
        cur.execute(
            "UPDATE documents SET size_bytes=?, mtime_ns=?, sha256='', page_count=0, extract_status='skipped_too_large', error_msg=?, indexed_at=? WHERE id=?",
            (size, mtime_ns, msg, now, existing["id"]),
        )
    else:
        cur.execute(
            "INSERT INTO documents (rel_path, ext, size_bytes, mtime_ns, sha256, page_count, extract_status, error_msg, indexed_at) VALUES (?, ?, ?, ?, '', 0, 'skipped_too_large', ?, ?)",
            (rel, ext, size, mtime_ns, msg, now),
        )


def _upsert_document_chunks(
    cur: sqlite3.Cursor, existing: Optional[sqlite3.Row], rel: str, fpath: Path, size: int, mtime_ns: int,
    sha: str, page_count: int, status: str, err_msg: str, now: str, chunks: List[Dict[str, Any]],
) -> None:
    if existing:
        doc_id = existing["id"]
        _delete_doc_chunks(cur, doc_id)
        cur.execute(
            "UPDATE documents SET ext=?, size_bytes=?, mtime_ns=?, sha256=?, page_count=?, extract_status=?, error_msg=?, indexed_at=? WHERE id=?",
            (fpath.suffix.lower(), size, mtime_ns, sha, page_count, status, err_msg, now, doc_id),
        )
    else:
        cur.execute(
            "INSERT INTO documents (rel_path, ext, size_bytes, mtime_ns, sha256, page_count, extract_status, error_msg, indexed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (rel, fpath.suffix.lower(), size, mtime_ns, sha, page_count, status, err_msg, now),
        )
        doc_id = int(cur.lastrowid)
    if chunks:
        cur.executemany(
            "INSERT INTO doc_chunks (doc_id, chunk_index, page_start, page_end, heading, content, char_len) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(doc_id, idx, c["page_start"], c["page_end"], c["heading"], c["content"], len(c["content"])) for idx, c in enumerate(chunks)],
        )


def index_documents(
    workspace: Path,
    paths: Optional[List[str]] = None,
    force: bool = False,
    pdf_timeout: int = 20,
    max_file_bytes: int = 100 * 1024 * 1024,
    embed: bool = False,
    provider: Optional[str] = None,
) -> Dict[str, Any]:
    """Incrementally index workspace documents into .cs/cs_docs.db."""
    ws = Path(workspace).resolve()
    db_path = get_docs_db_path(ws)
    conn = init_docs_db(db_path)
    cur = conn.cursor()
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    counts = {"indexed": 0, "skipped": 0, "pruned": 0, "failed": 0, "empty_text": 0, "timeout": 0}

    try:
        target_files = collect_doc_files(ws, paths)
        seen_rel: set = set()
        for fpath in target_files:
            rel = fpath.relative_to(ws).as_posix()
            seen_rel.add(rel)
            try:
                st = fpath.stat()
            except OSError:
                counts["failed"] += 1
                continue

            cur.execute("SELECT id, size_bytes, mtime_ns, sha256, extract_status FROM documents WHERE rel_path = ?", (rel,))
            existing = cur.fetchone()
            if not force and existing and existing["mtime_ns"] == st.st_mtime_ns and existing["size_bytes"] == st.st_size:
                counts["skipped"] += 1
                continue

            if st.st_size > max_file_bytes:
                _record_too_large(cur, existing, rel, fpath.suffix.lower(), st.st_size, st.st_mtime_ns, max_file_bytes, now)
                counts["skipped"] += 1
                continue

            sha = _sha256_file(fpath)
            if not force and existing and existing["sha256"] == sha and existing["extract_status"] == "ok":
                cur.execute("UPDATE documents SET mtime_ns=?, size_bytes=?, indexed_at=? WHERE id=?", (st.st_mtime_ns, st.st_size, now, existing["id"]))
                counts["skipped"] += 1
                continue

            sections, page_count, status, err_msg = extract_document(fpath, pdf_timeout)
            chunks = chunk_sections(sections) if status == "ok" else []
            if status == "ok" and not chunks:
                status, err_msg = "empty_text", "no non-empty chunks"

            _upsert_document_chunks(cur, existing, rel, fpath, st.st_size, st.st_mtime_ns, sha, page_count, status, err_msg, now, chunks)
            bucket = {"ok": "indexed", "empty_text": "empty_text", "timeout": "timeout"}.get(status, "failed")
            counts[bucket] += 1

        if paths is None:
            cur.execute("SELECT id, rel_path FROM documents")
            for row in cur.fetchall():
                if row["rel_path"] not in seen_rel:
                    _delete_doc_chunks(cur, row["id"])
                    cur.execute("DELETE FROM documents WHERE id = ?", (row["id"],))
                    counts["pruned"] += 1

        conn.commit()
        total_docs = int(cur.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
        total_chunks = int(cur.execute("SELECT COUNT(*) FROM doc_chunks").fetchone()[0])
    finally:
        conn.close()

    res: Dict[str, Any] = {
        "status": "ok", "workspace": str(ws), "db_path": str(db_path),
        **counts, "total_docs": total_docs, "total_chunks": total_chunks,
    }
    if embed:
        from clearset.vectors import embed_workspace_chunks

        res["embeddings"] = embed_workspace_chunks(ws, provider=provider, force=force)
    return res


def _fts_queries(raw_query: str) -> List[str]:
    tokens = re.findall(r"[A-Za-z0-9_]+", raw_query or "")
    if not tokens:
        return []
    quoted = [f'"{t}"' for t in tokens[:10]]
    queries = [" AND ".join(quoted)]
    if len(quoted) > 1:
        queries.append(" OR ".join(quoted))
    return queries


def _run_fts_search(
    cur: sqlite3.Cursor,
    query: str,
    limit: int,
    ext: Optional[str] = None,
    path_prefix: Optional[str] = None,
) -> List[Dict[str, Any]]:
    where_parts = ["doc_chunks_fts MATCH ?"]
    filter_params: List[Any] = []
    if ext:
        norm_ext = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        where_parts.append("d.ext = ?")
        filter_params.append(norm_ext)
    if path_prefix:
        esc = path_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where_parts.append("d.rel_path LIKE ? ESCAPE '\\'")
        filter_params.append(f"{esc}%")
    where_sql = " AND ".join(where_parts)

    for fts_q in _fts_queries(query):
        try:
            cur.execute(
                f"""
                SELECT c.id AS chunk_id, c.doc_id, d.rel_path, d.ext,
                       c.page_start, c.page_end, c.heading,
                       snippet(doc_chunks_fts, 1, '[', ']', '...', 24) AS snippet,
                       bm25(doc_chunks_fts) AS bm25_score
                FROM doc_chunks_fts
                JOIN doc_chunks c ON c.id = doc_chunks_fts.rowid
                JOIN documents d ON d.id = c.doc_id
                WHERE {where_sql}
                ORDER BY bm25(doc_chunks_fts)
                LIMIT ?
                """,
                [fts_q] + filter_params + [int(limit)],
            )
            rows = cur.fetchall()
        except sqlite3.OperationalError:
            rows = []
        if rows:
            return [
                {
                    "chunk_id": int(r["chunk_id"]), "doc_id": int(r["doc_id"]),
                    "rel_path": r["rel_path"], "ext": r["ext"],
                    "page_start": int(r["page_start"]), "page_end": int(r["page_end"]),
                    "heading": r["heading"], "snippet": r["snippet"],
                    "bm25_score": round(float(r["bm25_score"]), 4),
                    "score": round(max(0.01, -float(r["bm25_score"])), 4),
                    "match_source": "fts5",
                }
                for r in rows
            ]
    return []


def search_documents(
    workspace: Path,
    query: str,
    limit: int = 10,
    ext: Optional[str] = None,
    path_prefix: Optional[str] = None,
    mode: str = "auto",
    provider: Optional[str] = None,
    embedder: Optional[Any] = None,
) -> Dict[str, Any]:
    """Search indexed workspace documents via FTS5 BM25 or hybrid RRF."""
    ws = Path(workspace).resolve()
    db_path = get_docs_db_path(ws)
    if not db_path.exists():
        return {"query": query, "search_mode": "fts5", "total_hits": 0, "results": [], "note": "docs index not initialized; run `cs docs index`"}

    conn = init_docs_db(db_path)
    try:
        cur = conn.cursor()
        fts_limit = int(limit) if mode == "fts" else max(int(limit) * 3, 25)
        fts_hits = _run_fts_search(cur, query, limit=fts_limit, ext=ext, path_prefix=path_prefix)
        from clearset.vectors import run_hybrid_search

        search_mode, hits, note = run_hybrid_search(
            conn, db_path, query, fts_hits, limit=int(limit),
            ext=ext, path_prefix=path_prefix, mode=mode, provider=provider, embedder=embedder,
        )
    finally:
        conn.close()
    res: Dict[str, Any] = {"query": query, "search_mode": search_mode, "total_hits": len(hits), "results": hits}
    if note:
        res["note"] = note
    return res


def read_document(
    workspace: Path,
    rel_path: str,
    page_start: Optional[int] = None,
    page_end: Optional[int] = None,
    chunk_id: Optional[int] = None,
    max_chars: int = 12000,
) -> Dict[str, Any]:
    """Read indexed text chunks or page ranges for a workspace document."""
    ws = Path(workspace).resolve()
    raw_p = Path(rel_path)
    cand = raw_p.resolve() if raw_p.is_absolute() else (ws / raw_p).resolve()
    try:
        norm_rel = cand.relative_to(ws).as_posix()
    except ValueError:
        return {"error": f"Path escapes workspace: {rel_path}"}

    db_path = get_docs_db_path(ws)
    if not db_path.exists():
        return {"error": "docs index not initialized; run `cs docs index`"}

    conn = init_docs_db(db_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, rel_path, ext, page_count, extract_status FROM documents WHERE rel_path = ?", (norm_rel,))
        doc = cur.fetchone()
        if not doc:
            return {"error": f"Document not indexed: {norm_rel}"}

        sql = "SELECT id, chunk_index, page_start, page_end, heading, content FROM doc_chunks WHERE doc_id = ?"
        params: List[Any] = [doc["id"]]
        if chunk_id is not None:
            sql += " AND id = ?"
            params.append(int(chunk_id))
        else:
            if page_start is not None:
                sql += " AND page_end >= ?"
                params.append(int(page_start))
            if page_end is not None:
                sql += " AND page_start <= ?"
                params.append(int(page_end))
        sql += " ORDER BY chunk_index ASC"
        rows = cur.execute(sql, params).fetchall()
    finally:
        conn.close()

    parts: List[str] = []
    total, truncated = 0, False
    for r in rows:
        header = f"[{r['heading']} | p.{r['page_start']}-{r['page_end']}]" if r["heading"] else f"[p.{r['page_start']}-{r['page_end']}]"
        block = f"{header}\n{r['content']}"
        if total + len(block) > max_chars:
            rem = max(0, max_chars - total)
            if rem > 0:
                parts.append(block[:rem])
            truncated = True
            break
        parts.append(block)
        total += len(block) + 2

    return {
        "rel_path": doc["rel_path"], "ext": doc["ext"],
        "page_count": int(doc["page_count"]), "extract_status": doc["extract_status"],
        "chunk_count": len(rows), "truncated": truncated, "content": "\n\n".join(parts),
    }


def docs_status(workspace: Path) -> Dict[str, Any]:
    """Summarize indexed documents, chunk counts, and extraction issues."""
    ws = Path(workspace).resolve()
    db_path = get_docs_db_path(ws)
    if not db_path.exists():
        return {"exists": False, "db_path": str(db_path), "total_docs": 0, "total_chunks": 0, "by_ext": {}, "by_status": {}, "issues": []}

    conn = init_docs_db(db_path)
    try:
        cur = conn.cursor()
        total_docs = int(cur.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
        total_chunks = int(cur.execute("SELECT COUNT(*) FROM doc_chunks").fetchone()[0])
        by_ext = {r["ext"]: int(r["cnt"]) for r in cur.execute("SELECT ext, COUNT(*) AS cnt FROM documents GROUP BY ext ORDER BY cnt DESC").fetchall()}
        by_status = {r["extract_status"]: int(r["cnt"]) for r in cur.execute("SELECT extract_status, COUNT(*) AS cnt FROM documents GROUP BY extract_status ORDER BY cnt DESC").fetchall()}
        issues = [
            {"rel_path": r["rel_path"], "status": r["extract_status"], "error": r["error_msg"]}
            for r in cur.execute("SELECT rel_path, extract_status, error_msg FROM documents WHERE extract_status != 'ok' ORDER BY rel_path LIMIT 50").fetchall()
        ]
        embedded_chunks: List[Dict[str, Any]] = []
        if _table_exists(cur, "chunk_embeddings"):
            from clearset.vectors import get_indexed_embedding_stats

            embedded_chunks = get_indexed_embedding_stats(conn)
    finally:
        conn.close()

    return {
        "exists": True, "db_path": str(db_path),
        "db_size_bytes": db_path.stat().st_size,
        "total_docs": total_docs, "total_chunks": total_chunks,
        "by_ext": by_ext, "by_status": by_status,
        "embedded_chunks": embedded_chunks, "issues": issues,
    }
