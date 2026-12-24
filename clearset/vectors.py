#!/usr/bin/env python3
"""Optional int8 SQLite BLOB vector storage, matrix caching, and RRF hybrid search."""

import datetime
import math
import sqlite3
import struct
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from clearset.embedders import (
    Embedder,
    FastEmbedEmbedder,
    GeminiEmbedder,
    HttpEmbedder,
    Model2VecEmbedder,
    resolve_embedder,
)

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore

__all__ = [
    "Embedder", "FastEmbedEmbedder", "GeminiEmbedder", "HttpEmbedder", "Model2VecEmbedder",
    "resolve_embedder", "init_vectors_schema", "quantize_int8", "dequantize_int8",
    "reciprocal_rank_fusion", "get_indexed_embedding_stats", "vector_search",
    "embed_workspace_chunks", "run_hybrid_search",
]

_MATRIX_CACHE: Dict[Tuple[str, str], Tuple[Tuple[int, int, int, str], List[int], Any]] = {}


def init_vectors_schema(conn: sqlite3.Connection) -> None:
    """Ensure chunk_embeddings table and index exist."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS chunk_embeddings (
            chunk_id INTEGER PRIMARY KEY REFERENCES doc_chunks(id) ON DELETE CASCADE,
            model_id TEXT NOT NULL,
            dims INTEGER NOT NULL,
            quant TEXT NOT NULL,
            scale REAL NOT NULL,
            vec BLOB NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_chunk_embeddings_model ON chunk_embeddings(model_id);
        """
    )
    conn.commit()


def _l2_normalize_list(vec: Sequence[float]) -> List[float]:
    vals = [float(x) for x in vec]
    norm = math.sqrt(sum(x * x for x in vals))
    if norm <= 0.0:
        return [0.0] * len(vals)
    return [x / norm for x in vals]


def quantize_int8(vec: Sequence[float]) -> Tuple[bytes, float, int]:
    """L2-normalize and quantize a float vector into signed int8 bytes."""
    normed = _l2_normalize_list(vec)
    dims = len(normed)
    if dims == 0:
        return b"", 1.0, 0
    max_abs = max(abs(x) for x in normed)
    scale = max_abs / 127.0 if max_abs > 0.0 else 1.0
    q_vals = [max(-127, min(127, int(round(x / scale)))) for x in normed]
    return struct.pack(f"{dims}b", *q_vals), float(scale), dims


def dequantize_int8(blob: bytes, scale: float) -> List[float]:
    """Reconstruct normalized float vector from int8 BLOB + scale."""
    if not blob:
        return []
    q_vals = struct.unpack(f"{len(blob)}b", blob)
    return _l2_normalize_list([v * scale for v in q_vals])


def reciprocal_rank_fusion(
    fts_ids: Sequence[int],
    vec_ids: Sequence[int],
    k: int = 60,
    fts_weight: float = 1.0,
    vec_weight: float = 1.0,
) -> List[Tuple[int, float]]:
    """Fuse ranked chunk ID lists with weighted Reciprocal Rank Fusion."""
    scores: Dict[int, float] = {}
    for rank, cid in enumerate(fts_ids, start=1):
        scores[cid] = scores.get(cid, 0.0) + float(fts_weight) / (k + rank)
    for rank, cid in enumerate(vec_ids, start=1):
        scores[cid] = scores.get(cid, 0.0) + float(vec_weight) / (k + rank)
    return sorted(scores.items(), key=lambda x: (-x[1], x[0]))


def get_indexed_embedding_stats(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    """Return embedded chunk counts grouped by model_id and quant."""
    rows = conn.execute(
        "SELECT model_id, quant, dims, COUNT(*) AS cnt FROM chunk_embeddings GROUP BY model_id, quant, dims ORDER BY cnt DESC"
    ).fetchall()
    return [{"model_id": r["model_id"], "quant": r["quant"], "dims": int(r["dims"]), "chunks": int(r["cnt"])} for r in rows]


def _load_cached_matrix(conn: sqlite3.Connection, db_path: Path, model_id: str) -> Tuple[List[int], Any]:
    dv = int(conn.execute("PRAGMA data_version").fetchone()[0])
    sig_row = conn.execute(
        "SELECT COUNT(*), COALESCE(MAX(chunk_id), 0), COALESCE(MAX(updated_at), '') FROM chunk_embeddings WHERE model_id = ?",
        (model_id,),
    ).fetchone()
    sig = (dv, int(sig_row[0]), int(sig_row[1]), str(sig_row[2]))
    cache_key = (str(db_path.resolve()), model_id)
    cached = _MATRIX_CACHE.get(cache_key)
    if cached and cached[0] == sig:
        return cached[1], cached[2]

    rows = conn.execute(
        "SELECT chunk_id, scale, vec FROM chunk_embeddings WHERE model_id = ? ORDER BY chunk_id ASC",
        (model_id,),
    ).fetchall()
    chunk_ids = [int(r["chunk_id"]) for r in rows]
    if not rows:
        mat = np.empty((0, 0), dtype=np.float32) if np is not None else []
        _MATRIX_CACHE[cache_key] = (sig, chunk_ids, mat)
        return chunk_ids, mat

    if np is not None:
        mats = [np.frombuffer(r["vec"], dtype=np.int8).astype(np.float32) * float(r["scale"]) for r in rows]
        mat = np.vstack(mats)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        mat = mat / norms
    else:
        mat = [dequantize_int8(r["vec"], float(r["scale"])) for r in rows]
    _MATRIX_CACHE[cache_key] = (sig, chunk_ids, mat)
    return chunk_ids, mat


def vector_search(
    conn: sqlite3.Connection,
    db_path: Path,
    query_vec: Sequence[float],
    model_id: str,
    limit: int = 20,
    allowed_chunk_ids: Optional[Set[int]] = None,
) -> List[Tuple[int, float]]:
    """Score normalized embeddings for `model_id` by cosine similarity."""
    if int(limit) <= 0:
        return []
    init_vectors_schema(conn)
    chunk_ids, mat = _load_cached_matrix(conn, db_path, model_id)
    if not chunk_ids:
        return []

    q_norm = _l2_normalize_list(query_vec)
    if np is not None and isinstance(mat, np.ndarray):
        q_arr = np.asarray(q_norm, dtype=np.float32)
        if mat.shape[1] != q_arr.shape[0]:
            raise ValueError(f"Query vector dim {q_arr.shape[0]} != indexed dim {mat.shape[1]} for {model_id}")
        scores = mat @ q_arr
        if allowed_chunk_ids is not None:
            mask = np.array([cid in allowed_chunk_ids for cid in chunk_ids], dtype=bool)
            if not np.any(mask):
                return []
            scores = np.where(mask, scores, -2.0)
        k = min(int(limit), len(chunk_ids))
        top_idx = np.argpartition(-scores, k - 1)[:k]
        top_idx = top_idx[np.argsort(-scores[top_idx])]
        return [(chunk_ids[i], float(scores[i])) for i in top_idx if scores[i] > -1.5]

    if allowed_chunk_ids is not None and not allowed_chunk_ids:
        return []
    scored: List[Tuple[int, float]] = []
    for cid, vec in zip(chunk_ids, mat):
        if len(vec) != len(q_norm):
            raise ValueError(f"Query vector dim {len(q_norm)} != indexed dim {len(vec)} for {model_id}")
        if allowed_chunk_ids is not None and cid not in allowed_chunk_ids:
            continue
        scored.append((cid, sum(a * b for a, b in zip(vec, q_norm))))
    scored.sort(key=lambda x: (-x[1], x[0]))
    return scored[: int(limit)]


def embed_workspace_chunks(
    workspace: Path,
    provider: Optional[str] = None,
    batch_size: int = 32,
    force: bool = False,
    embedder: Optional[Any] = None,
) -> Dict[str, Any]:
    """Generate and store int8 embeddings for workspace doc chunks."""
    from clearset.docs import get_docs_db_path, init_docs_db

    ws = Path(workspace).resolve()
    db_path = get_docs_db_path(ws)
    if not db_path.exists():
        return {"status": "error", "error": "docs index not initialized; run `cs docs index`"}

    emb = embedder if embedder is not None else resolve_embedder(provider=provider)
    if emb is None:
        return {"status": "skipped", "reason": "no embedding provider configured"}

    conn = init_docs_db(db_path)
    init_vectors_schema(conn)
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    try:
        if force:
            rows = conn.execute("SELECT id, heading, content FROM doc_chunks ORDER BY id ASC").fetchall()
        else:
            rows = conn.execute(
                """
                SELECT c.id, c.heading, c.content FROM doc_chunks c
                LEFT JOIN chunk_embeddings e ON e.chunk_id = c.id AND e.model_id = ?
                WHERE e.chunk_id IS NULL
                ORDER BY c.id ASC
                """,
                (emb.model_id,),
            ).fetchall()

        total_chunks = int(conn.execute("SELECT COUNT(*) FROM doc_chunks").fetchone()[0])
        embedded = 0
        dims = int(getattr(emb, "dims", 0))
        for i in range(0, len(rows), max(1, int(batch_size))):
            batch = rows[i : i + max(1, int(batch_size))]
            texts = [f"{r['heading']}\n{r['content']}" if r["heading"] else r["content"] for r in batch]
            vecs = emb.embed_documents(texts)
            records = []
            for row, vec in zip(batch, vecs):
                blob, scale, vdim = quantize_int8(vec)
                dims = vdim or dims
                records.append((int(row["id"]), emb.model_id, vdim, "int8", scale, blob, now))
            conn.executemany(
                """
                INSERT INTO chunk_embeddings (chunk_id, model_id, dims, quant, scale, vec, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chunk_id) DO UPDATE SET
                    model_id=excluded.model_id, dims=excluded.dims, quant=excluded.quant,
                    scale=excluded.scale, vec=excluded.vec, updated_at=excluded.updated_at
                """,
                records,
            )
            embedded += len(records)

        conn.execute("INSERT OR REPLACE INTO docs_meta(key, value) VALUES('last_embed_model', ?)", (emb.model_id,))
        conn.execute("INSERT OR REPLACE INTO docs_meta(key, value) VALUES('last_embed_provider', ?)", (emb.provider_name,))
        conn.commit()
    finally:
        conn.close()

    return {
        "status": "ok", "provider": emb.provider_name, "model_id": emb.model_id,
        "dims": dims, "embedded": embedded, "skipped": max(0, total_chunks - embedded),
        "total_chunks": total_chunks,
    }


def _filter_allowed_chunk_ids(conn: sqlite3.Connection, ext: Optional[str], path_prefix: Optional[str]) -> Optional[Set[int]]:
    if not ext and not path_prefix:
        return None
    parts, params = [], []
    if ext:
        parts.append("d.ext = ?")
        params.append(ext.lower() if ext.startswith(".") else f".{ext.lower()}")
    if path_prefix:
        esc = path_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        parts.append("d.rel_path LIKE ? ESCAPE '\\'")
        params.append(f"{esc}%")
    rows = conn.execute(
        f"SELECT c.id FROM doc_chunks c JOIN documents d ON d.id = c.doc_id WHERE {' AND '.join(parts)}",
        params,
    ).fetchall()
    return {int(r[0]) for r in rows}


def _hydrate_ranked_hits(
    conn: sqlite3.Connection,
    ranked: Sequence[Tuple[int, float]],
    fts_by_id: Dict[int, Dict[str, Any]],
    vec_by_id: Dict[int, float],
    source_tag: str,
) -> List[Dict[str, Any]]:
    if not ranked:
        return []
    ids = [cid for cid, _ in ranked]
    ph = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT c.id AS chunk_id, c.doc_id, d.rel_path, d.ext, c.page_start, c.page_end, c.heading, c.content "
        f"FROM doc_chunks c JOIN documents d ON d.id = c.doc_id WHERE c.id IN ({ph})",
        ids,
    ).fetchall()
    by_id = {int(r["chunk_id"]): r for r in rows}
    out: List[Dict[str, Any]] = []
    for cid, score in ranked:
        r = by_id.get(cid)
        if not r:
            continue
        fts_hit = fts_by_id.get(cid)
        snippet = fts_hit["snippet"] if fts_hit else " ".join(r["content"].split())[:260]
        src = "hybrid" if (cid in fts_by_id and cid in vec_by_id) else ("fts5" if cid in fts_by_id else source_tag)
        out.append({
            "chunk_id": cid, "doc_id": int(r["doc_id"]), "rel_path": r["rel_path"], "ext": r["ext"],
            "page_start": int(r["page_start"]), "page_end": int(r["page_end"]), "heading": r["heading"],
            "snippet": snippet, "score": round(float(score), 6), "match_source": src,
            **({"bm25_score": fts_hit["bm25_score"]} if fts_hit else {}),
            **({"cosine": round(vec_by_id[cid], 4)} if cid in vec_by_id else {}),
        })
    return out


def run_hybrid_search(
    conn: sqlite3.Connection,
    db_path: Path,
    query: str,
    fts_hits: List[Dict[str, Any]],
    limit: int = 10,
    ext: Optional[str] = None,
    path_prefix: Optional[str] = None,
    mode: str = "auto",
    provider: Optional[str] = None,
    embedder: Optional[Any] = None,
) -> Tuple[str, List[Dict[str, Any]], Optional[str]]:
    """Run vector/RRF hybrid search when configured; cleanly fall back to FTS5."""
    if mode == "fts":
        return "fts5", fts_hits[:limit], None
    init_vectors_schema(conn)
    stats = get_indexed_embedding_stats(conn)
    if not stats:
        note = None if mode == "auto" else "no embeddings indexed; run `cs docs index --embed` (fell back to fts5)"
        return "fts5", fts_hits[:limit], note
    try:
        emb = embedder if embedder is not None else resolve_embedder(provider=provider)
    except (RuntimeError, ValueError) as exc:
        return "fts5", fts_hits[:limit], f"{exc} (fell back to fts5)"
    if emb is None:
        return "fts5", fts_hits[:limit], "embeddings exist, but no active provider configured (fell back to fts5)"
    indexed_models = {s["model_id"] for s in stats}
    if emb.model_id not in indexed_models:
        return "fts5", fts_hits[:limit], f"model_id mismatch: active '{emb.model_id}' not in {sorted(indexed_models)} (fell back to fts5)"

    try:
        q_vec = emb.embed_query(query)
        allowed = _filter_allowed_chunk_ids(conn, ext, path_prefix)
        vec_pairs = vector_search(conn, db_path, q_vec, emb.model_id, limit=max(limit * 3, 20), allowed_chunk_ids=allowed)
    except (RuntimeError, ValueError) as exc:
        return "fts5", fts_hits[:limit], f"vector search error: {exc} (fell back to fts5)"

    fts_by_id = {int(h["chunk_id"]): h for h in fts_hits}
    vec_by_id = {cid: sim for cid, sim in vec_pairs}
    if mode == "vector":
        return "vector", _hydrate_ranked_hits(conn, vec_pairs[:limit], fts_by_id, vec_by_id, "vector"), None
    fused = reciprocal_rank_fusion(
        [int(h["chunk_id"]) for h in fts_hits],
        [cid for cid, _ in vec_pairs],
        vec_weight=float(getattr(emb, "default_vec_weight", 1.0)),
    )[:limit]
    return "hybrid", _hydrate_ranked_hits(conn, fused, fts_by_id, vec_by_id, "vector"), None
