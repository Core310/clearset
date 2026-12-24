# Milestone M005: Per-Workspace Document Search & Pluggable Hybrid Retrieval

## Goal
Add per-workspace document indexing (`.cs/cs_docs.db`), SQLite FTS5 BM25 search with page citations, MCP/research integration, and optional pluggable hybrid semantic embeddings (plain SQLite BLOB + NumPy + RRF) to ClearSet while keeping `dependencies = []` (zero mandatory pip dependencies).

## Hardware & Design Rationale
- Storage boundary: Per-workspace `.cs/cs_docs.db` (WAL + `busy_timeout=5000`, `foreign_keys=ON`) keeps document corpora isolated per initialized project without polluting `cs_codebase.db` AST tables or `context_hub.db` resume ranking.
- Host CPU/GPU constraints: Target host uses an Intel i7-2600 (AVX1 only, no AVX2) and GTX 1060 3GB (Pascal `sm_61`, past CUDA 13 EOL). Therefore:
  - Skip `sqlite-vec` (pre-1.0, AVX2 `SIGILL` risk on pre-Haswell x86_64, only brute-force $O(N)$ at <50k chunks). Store quantized `int8` vectors in plain SQLite `BLOB`s and score with `numpy` (`mat @ q`) cached by `PRAGMA data_version`.
  - Default to zero-dependency FTS5 BM25 (`porter unicode61`, external content `doc_chunks_fts`).
  - Support pluggable optional embeddings: zero-dep HTTP (`gemini-embedding-001` MRL 768d, OpenAI-compatible/Ollama `/api/embed`), `model2vec` (`potion-retrieval-32M`, AVX1-safe static lookup), and `fastembed` (`BAAI/bge-small-en-v1.5`, guarded by a subprocess `onnxruntime` `SIGILL` smoke test).
- Ingestion safety: Explicit `cs docs index` (never inside default `cs sync` or `hub_search`), `(mtime_ns, size_bytes)` stat fast-skip before hashing/parsing, per-file `pdftotext` timeout (`20s`), and persisted `extract_status` (`ok`, `empty_text`, `timeout`, `error`, `skipped_too_large`).

## Phases & Todos

### Phase 1: Core Per-Workspace Document Indexer
- Add `clearset/docs.py` (<450 lines): `.cs/cs_docs.db` schema, external-content FTS5 triggers, explicit `doc_chunks` deletion before document delete/replace, zero-dep extractors (`.pdf` via `pdftotext` split on `\f`, `.docx`/`.pptx` via `zipfile` + `ElementTree`, `.ipynb` via `json`, `.md`/`.txt`/`.tex`/`.bib`/`.rst`), section/page chunking with char cap overlap, `index_documents`, `search_documents`, `read_document`, `docs_status`.
- Add `clearset/docs_cli.py` (<220 lines) for `cs docs index|search|read|status` and `cs-docs`.
- Update `clearset/engine.py` (add `.docx`, `.pptx`, `.doc`, `.xlsx` to `IGNORED_EXTENSIONS`, register/dispatch `docs` subparser), `pyproject.toml`, and `clearset/__init__.py`.
- Add `tests/test_docs.py` including FTS5 `integrity-check` and corrupted archive handling.
- Gate: `unittest`, `cs audit`, and Phase 1 read-only verifier subagent.

### Phase 2: MCP Tools, Research Fast-Path & Core Hygiene
- Expose `cs_docs_index`, `cs_docs_search`, `cs_docs_read`, and `cs_docs_status` in `clearset/mcp.py`.
- Fix latent `_mcp_log_turn` `files_touched=` -> `files=` bug in `clearset/mcp.py` and `clearset/fetch.py` shebang.
- Wire `clearset/research.py` (`search_local_papers`) to use `.cs/cs_docs.db` fast-path when present while preserving fallback compatibility.
- Add MCP and `research.py` fast-path tests to `tests/test_docs.py`.
- Gate: `unittest`, `cs audit`, and Phase 2 read-only verifier subagent.

### Phase 3: Optional Pluggable Embeddings & RRF Hybrid Search
- Add `clearset/vectors.py` (<450 lines): `chunk_embeddings` table, `int8` quantization + pure-Python/NumPy scoring, `PRAGMA data_version` matrix cache, `GeminiEmbedder`, `HttpEmbedder`, `Model2VecEmbedder`, `FastEmbedEmbedder` (subprocess `SIGILL` guard), weighted RRF (`k=60`), and `model_id` mismatch safeguard.
- Wire `--embed` / `--provider` / `--mode` into `docs.py`, `docs_cli.py`, `mcp.py`, and `__init__.py`.
- Add `tests/test_vectors.py` covering quantization fidelity, cache invalidation, RRF, model mismatch fallback, mocked HTTP/Gemini responses, `SIGILL` guard, and end-to-end hybrid search.
- Gate: `unittest`, `cs audit`, CLI smoke test, `cs sync`, `cs gate`, and final read-only verifier subagent.
