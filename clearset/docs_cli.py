#!/usr/bin/env python3
"""CLI subcommands for ClearSet Per-Workspace Document Search (`cs docs` / `cs-docs`)."""

import argparse
import json
from pathlib import Path
from typing import Any, Dict

from clearset.docs import docs_status, index_documents, read_document, search_documents
from clearset.engine import find_workspace
from clearset.vectors import embed_workspace_chunks


def format_docs_search(data: Dict[str, Any]) -> str:
    """Render document search results as compact text."""
    results = data.get("results", [])
    if not results:
        note = f" ({data['note']})" if data.get("note") else ""
        return f"No document matches for '{data.get('query', '')}'{note}."
    lines = [f"Matches for '{data['query']}' ({data.get('search_mode', 'fts5')}):"]
    if data.get("note"):
        lines.append(f"Note: {data['note']}")
    for r in results:
        pages = f"p.{r['page_start']}" if r["page_start"] == r["page_end"] else f"p.{r['page_start']}-{r['page_end']}"
        head = f" | {r['heading']}" if r.get("heading") else ""
        lines.append(f"- {r['rel_path']} ({pages}{head}) [score={r['score']}]: {r['snippet']}")
    return "\n".join(lines)


def _register_docs_actions(docs_sub: Any) -> None:
    p_idx = docs_sub.add_parser("index", help="Incrementally index workspace PDFs, Markdown, Office XML, and text")
    p_idx.add_argument("paths", nargs="*", help="Optional relative paths or subdirectories to index")
    p_idx.add_argument("--force", action="store_true", help="Re-extract even if mtime/hash unchanged")
    p_idx.add_argument("--timeout", type=int, default=20, help="Per-PDF pdftotext timeout in seconds")
    p_idx.add_argument("--max-mb", type=int, default=100, help="Skip files larger than this MB limit")
    p_idx.add_argument("--embed", action="store_true", help="Also generate vector embeddings for chunks")
    p_idx.add_argument("--provider", default=None, help="Embedding provider (gemini, http, model2vec, fastembed)")
    p_idx.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output JSON")

    p_srch = docs_sub.add_parser("search", help="Search indexed workspace documents")
    p_srch.add_argument("query", help="Search query")
    p_srch.add_argument("--limit", type=int, default=10)
    p_srch.add_argument("--ext", default=None, help="Filter by extension (e.g. pdf, .md)")
    p_srch.add_argument("--path", dest="path_prefix", default=None, help="Filter by relative path prefix")
    p_srch.add_argument("--mode", choices=["auto", "fts", "hybrid", "vector"], default="auto")
    p_srch.add_argument("--provider", default=None, help="Embedding provider override")
    p_srch.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output JSON")

    p_read = docs_sub.add_parser("read", help="Read indexed chunks or page range from a document")
    p_read.add_argument("path", help="Relative document path")
    p_read.add_argument("--page-start", type=int, default=None)
    p_read.add_argument("--page-end", type=int, default=None)
    p_read.add_argument("--chunk-id", type=int, default=None)
    p_read.add_argument("--max-chars", type=int, default=12000)
    p_read.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output JSON")

    p_stat = docs_sub.add_parser("status", help="Show document index stats and extraction issues")
    p_stat.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output JSON")

    p_emb = docs_sub.add_parser("embed", help="Generate vector embeddings for indexed chunks")
    p_emb.add_argument("--provider", default=None, help="Embedding provider (gemini, http, model2vec, fastembed)")
    p_emb.add_argument("--batch-size", type=int, default=32)
    p_emb.add_argument("--force", action="store_true", help="Re-embed all chunks")
    p_emb.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output JSON")


def register_docs_subparser(subparsers: Any) -> None:
    """Register `cs docs` subcommands on the ClearSet CLI parser."""
    p_docs = subparsers.add_parser("docs", help="Per-workspace document indexing and FTS5/hybrid search")
    p_docs.add_argument("--json", action="store_true", help="Output JSON")
    docs_sub = p_docs.add_subparsers(dest="docs_command", help="Docs action")
    _register_docs_actions(docs_sub)


def _print_index_result(res: Dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(res, indent=2))
        return
    print(
        f"Indexed {res['indexed']}, skipped {res['skipped']}, pruned {res['pruned']}, "
        f"empty {res['empty_text']}, timeout {res['timeout']}, failed {res['failed']} "
        f"(total {res['total_docs']} docs, {res['total_chunks']} chunks)"
    )


def _print_status_result(res: Dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(res, indent=2))
        return
    if not res["exists"]:
        print(f"No document index at {res['db_path']}. Run `cs docs index`.")
        return
    print(f"Docs index: {res['total_docs']} docs, {res['total_chunks']} chunks ({res['db_size_bytes']} bytes)")
    print(f"By ext: {res['by_ext']}")
    print(f"By status: {res['by_status']}")
    if res.get("embedded_chunks"):
        print(f"Embeddings: {res['embedded_chunks']}")
    for iss in res["issues"][:10]:
        print(f"- {iss['rel_path']} [{iss['status']}]: {iss['error']}")


def handle_docs_cli(args: Any, workspace: Path) -> None:
    """Execute `cs docs` CLI subcommands."""
    ws = find_workspace(workspace)
    cmd = getattr(args, "docs_command", None)
    as_json = bool(getattr(args, "json", False))

    if cmd == "index":
        res = index_documents(
            ws, paths=args.paths or None, force=bool(args.force),
            pdf_timeout=int(args.timeout), max_file_bytes=int(args.max_mb) * 1024 * 1024,
            embed=bool(args.embed), provider=args.provider,
        )
        _print_index_result(res, as_json)
    elif cmd == "search":
        res = search_documents(
            ws, args.query, limit=int(args.limit), ext=args.ext,
            path_prefix=args.path_prefix, mode=args.mode, provider=args.provider,
        )
        print(json.dumps(res, indent=2) if as_json else format_docs_search(res))
    elif cmd == "read":
        res = read_document(
            ws, args.path, page_start=args.page_start, page_end=args.page_end,
            chunk_id=args.chunk_id, max_chars=int(args.max_chars),
        )
        if as_json:
            print(json.dumps(res, indent=2))
        elif "error" in res:
            print(f"Error: {res['error']}")
        else:
            print(f"{res['rel_path']} ({res['chunk_count']} chunks, status={res['extract_status']}):\n\n{res['content']}")
    elif cmd == "embed":
        res = embed_workspace_chunks(ws, provider=args.provider, batch_size=int(args.batch_size), force=bool(args.force))
        print(json.dumps(res, indent=2) if as_json else f"Embeddings: {res}")
    else:
        _print_status_result(docs_status(ws), as_json)


def main() -> None:
    """Standalone entrypoint (`cs-docs`)."""
    parser = argparse.ArgumentParser(description="ClearSet Document Search (`cs-docs`)")
    parser.add_argument("--workspace", default=".", help="Target workspace directory")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    docs_sub = parser.add_subparsers(dest="docs_command", help="Docs action")
    _register_docs_actions(docs_sub)
    args = parser.parse_args()
    handle_docs_cli(args, Path(args.workspace).resolve())


if __name__ == "__main__":
    main()
