"""
ClearSet (cs) Deep Research & Academic Literature Engine.
Provides discovery-first literature retrieval (arXiv Atom API, OpenAlex REST API,
local PDF/Markdown corpus extraction via pdftotext) and Google Gemini Deep Research
Interactions API (deep-research-max-preview-04-2026 / deep-research-preview-04-2026)
with automatic SQLite blackboard persistence in cs_turns.db.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional

from .engine import get_turns_db_path, init_turns_db, log_learning_or_concern

ARXIV_API_URL = "http://export.arxiv.org/api/query"
OPENALEX_API_URL = "https://api.openalex.org/works"
ATOM_NS = "{http://www.w3.org/2005/Atom}"
DEFAULT_GEMINI_AGENT = "deep-research-max-preview-04-2026"


def _clean_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _build_arxiv_bibtex(arxiv_id: str, title: str, authors: List[str], year: str) -> str:
    first_author = "unknown"
    if authors:
        parts = authors[0].strip().split()
        first_author = re.sub(r"[^a-zA-Z0-9]", "", parts[-1]).lower() or "author"
    cite_key = f"{first_author}{year}{re.sub(r'[^a-zA-Z0-9]', '', arxiv_id)[:6]}"
    author_str = " and ".join(authors) if authors else "Unknown"
    return (
        f"@article{{{cite_key},\n"
        f"  title={{{title}}},\n"
        f"  author={{{author_str}}},\n"
        f"  journal={{arXiv preprint arXiv:{arxiv_id}}},\n"
        f"  year={{{year}}}\n"
        f"}}"
    )


def _parse_arxiv_entry(entry: ET.Element) -> Dict[str, Any]:
    raw_id = entry.findtext(f"{ATOM_NS}id", default="")
    arxiv_id = raw_id.rstrip("/").split("/")[-1]
    title = _clean_whitespace(entry.findtext(f"{ATOM_NS}title", default=""))
    summary = _clean_whitespace(entry.findtext(f"{ATOM_NS}summary", default=""))
    published = _clean_whitespace(entry.findtext(f"{ATOM_NS}published", default=""))
    year = published[:4] if len(published) >= 4 else "2026"
    authors = [
        _clean_whitespace(a.findtext(f"{ATOM_NS}name", default=""))
        for a in entry.findall(f"{ATOM_NS}author")
        if _clean_whitespace(a.findtext(f"{ATOM_NS}name", default=""))
    ]
    pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf" if arxiv_id else ""
    for link_el in entry.findall(f"{ATOM_NS}link"):
        if link_el.attrib.get("title") == "pdf" or link_el.attrib.get("type") == "application/pdf":
            pdf_url = link_el.attrib.get("href", "") or pdf_url
    return {
        "arxiv_id": arxiv_id,
        "title": title,
        "authors": authors,
        "published": published,
        "year": year,
        "summary": summary,
        "pdf_url": pdf_url,
        "bibtex": _build_arxiv_bibtex(arxiv_id, title, authors, year),
    }


def parse_arxiv_atom_xml(xml_text: str) -> List[Dict[str, Any]]:
    """Parse arXiv Atom XML response into structured paper dictionaries."""
    if not xml_text.strip():
        return []
    root = ET.fromstring(xml_text)
    return [_parse_arxiv_entry(entry) for entry in root.findall(f"{ATOM_NS}entry")]


def search_arxiv(query: str, max_results: int = 10, timeout: int = 15) -> List[Dict[str, Any]]:
    """Query the arXiv API and return structured metadata and BibTeX entries."""
    encoded_q = urllib.parse.quote(query)
    url = (
        f"{ARXIV_API_URL}?search_query=all:{encoded_q}"
        f"&start=0&max_results={int(max_results)}&sortBy=relevance&sortOrder=descending"
    )
    req = urllib.request.Request(
        url, headers={"User-Agent": "ClearSet-Research-Agent/1.0 (mailto:research@clearset.local)"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        xml_text = resp.read().decode("utf-8", errors="replace")
    return parse_arxiv_atom_xml(xml_text)


def reconstruct_openalex_abstract(inverted_index: Optional[Dict[str, List[int]]]) -> str:
    """Reconstruct plain-text abstract from an OpenAlex abstract_inverted_index dict."""
    if not inverted_index or not isinstance(inverted_index, dict):
        return ""
    position_map: Dict[int, str] = {}
    for word, positions in inverted_index.items():
        if isinstance(positions, list):
            for pos in positions:
                if isinstance(pos, int):
                    position_map[pos] = word
    if not position_map:
        return ""
    return _clean_whitespace(" ".join(position_map[idx] for idx in sorted(position_map.keys())))


def parse_openalex_response(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse OpenAlex JSON payload into normalized work dictionaries."""
    works = payload.get("results", [])
    if not isinstance(works, list):
        return []
    parsed: List[Dict[str, Any]] = []
    for item in works:
        if not isinstance(item, dict):
            continue
        authors = [
            str((auth.get("author") or {}).get("display_name"))
            for auth in (item.get("authorships") or [])
            if isinstance(auth, dict) and (auth.get("author") or {}).get("display_name")
        ]
        oa_info = item.get("open_access") or {}
        parsed.append(
            {
                "id": str(item.get("id", "")),
                "doi": str(item.get("doi") or ""),
                "title": _clean_whitespace(str(item.get("display_name") or item.get("title") or "")),
                "authors": authors,
                "publication_year": item.get("publication_year"),
                "cited_by_count": int(item.get("cited_by_count") or 0),
                "oa_url": str(oa_info.get("oa_url") or ""),
                "abstract": reconstruct_openalex_abstract(item.get("abstract_inverted_index")),
            }
        )
    return parsed


def search_openalex(
    query: str, max_results: int = 10, mailto: str = "research@clearset.local", timeout: int = 15
) -> List[Dict[str, Any]]:
    """Query OpenAlex works endpoint for citation-ranked academic literature."""
    params = urllib.parse.urlencode({"search": query, "per-page": int(max_results), "mailto": mailto})
    req = urllib.request.Request(
        f"{OPENALEX_API_URL}?{params}",
        headers={"User-Agent": f"ClearSet-Research-Agent/1.0 (mailto:{mailto})"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw_json = resp.read().decode("utf-8", errors="replace")
    return parse_openalex_response(json.loads(raw_json))


def _extract_pdf_snippet(pdf_path: Path, max_chars: int = 600) -> str:
    """Extract text from the first two pages of a local PDF using pdftotext if installed."""
    if not shutil.which("pdftotext"):
        return ""
    proc = subprocess.run(
        ["pdftotext", "-f", "1", "-l", "2", str(pdf_path), "-"],
        capture_output=True, text=True, timeout=8, check=False,
    )
    return _clean_whitespace(proc.stdout)[:max_chars] if proc.returncode == 0 else ""


def _score_local_candidate(file_path: Path, rel_path: str, tokens: List[str]) -> Optional[Dict[str, Any]]:
    """Score a local Markdown, text, or PDF file against query tokens."""
    score = sum(3 for tok in tokens if tok in rel_path.lower())
    snippet = ""
    suffix = file_path.suffix.lower()
    if suffix in {".md", ".txt", ".rst", ".tex", ".bib"}:
        try:
            content = file_path.read_text(encoding="utf-8", errors="ignore")[:15000]
        except OSError as exc:
            return {"file": rel_path, "suffix": suffix, "score": score, "snippet": f"Read error: {exc}"}
        score += sum(content.lower().count(tok) for tok in tokens)
        if score > 0:
            snippet = _clean_whitespace(content[:600])
    elif suffix == ".pdf":
        snippet = _extract_pdf_snippet(file_path, max_chars=2000)
        score += sum(snippet.lower().count(tok) for tok in tokens)
        if score > 0:
            snippet = snippet[:600]
    if score <= 0:
        return None
    return {"file": rel_path, "suffix": suffix, "score": score, "snippet": snippet}


def search_local_papers(workspace: Path, query: str, max_results: int = 10) -> List[Dict[str, Any]]:
    """Search local workspace papers, notes, BibTeX, and PDFs for relevant literature."""
    workspace = workspace.resolve()
    from clearset.docs import get_docs_db_path, search_documents

    if get_docs_db_path(workspace).exists():
        res = search_documents(workspace, query, limit=int(max_results), mode="auto")
        hits = res.get("results", [])
        if hits:
            return [
                {
                    "file": r["rel_path"],
                    "suffix": r["ext"],
                    "score": max(1, int(round(r["score"] * 100))) if r.get("score", 0) > 0 else 1,
                    "snippet": r["snippet"],
                    "page_start": r["page_start"],
                    "page_end": r["page_end"],
                    "source": "docs_index",
                }
                for r in hits[: int(max_results)]
            ]

    tokens = [tok.lower() for tok in re.split(r"[^a-zA-Z0-9_]+", query) if len(tok) >= 2]
    if not tokens:
        return []
    ignored_dirs = {".git", ".cs", ".cta", ".cache", "__pycache__", "node_modules", ".venv", "venv"}
    allowed_exts = {".pdf", ".md", ".txt", ".tex", ".bib", ".rst"}
    matches: List[Dict[str, Any]] = []
    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in ignored_dirs]
        root_path = Path(root)
        for fname in files:
            fpath = root_path / fname
            if fpath.suffix.lower() in allowed_exts:
                scored = _score_local_candidate(fpath, str(fpath.relative_to(workspace)), tokens)
                if scored is not None:
                    matches.append(scored)
    matches.sort(key=lambda item: (-int(item["score"]), str(item["file"])))
    return matches[: int(max_results)]


def _poll_gemini_interaction(
    client: Any, interaction_id: str, agent: str, poll_interval: int, timeout: int
) -> Dict[str, Any]:
    start_ts = time.time()
    while time.time() - start_ts < timeout:
        current = client.interactions.get(id=interaction_id)
        state = str(getattr(current, "status", "")).lower()
        if state in {"completed", "succeeded", "done"}:
            outputs = getattr(current, "outputs", []) or []
            text_out = str(getattr(outputs[-1], "text", outputs[-1])) if outputs else ""
            return {"status": "COMPLETED", "agent": agent, "interaction_id": interaction_id, "report": text_out}
        if state in {"failed", "cancelled", "error"}:
            return {"status": "FAILED", "agent": agent, "interaction_id": interaction_id, "reason": state}
        time.sleep(max(1, int(poll_interval)))
    return {"status": "TIMEOUT", "agent": agent, "interaction_id": interaction_id, "reason": "Timeout exceeded"}


def run_gemini_deep_research(
    prompt: str,
    agent: str = DEFAULT_GEMINI_AGENT,
    collaborative_planning: bool = False,
    poll_interval: int = 10,
    timeout: int = 600,
) -> Dict[str, Any]:
    """Execute an autonomous research task using the Google Gen AI SDK Interactions API."""
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        return {"status": "UNAVAILABLE", "agent": agent, "reason": "GEMINI_API_KEY not set in environment."}
    try:
        from google import genai  # type: ignore
    except ImportError as exc:
        return {"status": "UNAVAILABLE", "agent": agent, "reason": f"google-genai not installed: {exc}"}

    effective_prompt = (
        f"Propose a structured research plan before synthesizing the cited report.\n\nTopic: {prompt}"
        if collaborative_planning else prompt
    )
    try:
        client = genai.Client(api_key=api_key)
        interaction = client.interactions.create(input=effective_prompt, agent=agent, background=True)
        return _poll_gemini_interaction(client, str(getattr(interaction, "id", "")), agent, poll_interval, timeout)
    except Exception as exc:
        return {"status": "ERROR", "agent": agent, "reason": str(exc)}


def format_research_markdown(bundle: Dict[str, Any]) -> str:
    """Format a research discovery bundle into a cited Markdown literature synthesis."""
    lines = [
        f"# ClearSet Deep Research Synthesis: {bundle.get('query', '')}",
        "",
        f"- **Workspace**: `{bundle.get('workspace', '')}`",
        f"- **Local Matches**: ${len(bundle.get('local_papers', []))}$",
        f"- **OpenAlex Works**: ${len(bundle.get('openalex_works', []))}$",
        f"- **arXiv Preprints**: ${len(bundle.get('arxiv_papers', []))}$",
        "",
    ]
    for idx, item in enumerate(bundle.get("local_papers", [])):
        if idx == 0:
            lines.append("## 1. Local Workspace Corpus Matches")
        lines.append(f"- **{item['file']}**: score ${item['score']}$ - {item.get('snippet') or 'Token match'}")
    for idx, work in enumerate(bundle.get("openalex_works", [])):
        if idx == 0:
            lines.extend(["", "## 2. OpenAlex Citation-Ranked Literature"])
        cites = work.get("cited_by_count", 0)
        lines.append(f"- **{work['title']}**: ({work.get('publication_year')}, cited by ${cites}$) {(work.get('abstract') or '')[:300]}")
    ax_list = bundle.get("arxiv_papers", [])
    if ax_list:
        lines.extend(["", "## 3. arXiv Preprints & BibTeX"])
        for paper in ax_list:
            lines.append(f"- **{paper['arxiv_id']}**: {paper['title']} ({paper.get('year', '')}) - {paper.get('pdf_url', '')}")
        lines.extend(["", "```bibtex"] + [p.get("bibtex", "") for p in ax_list] + ["```"])
    return "\n".join(lines)


def _fetch_remote_sources(
    query: str, max_results: int, include_arxiv: bool, include_openalex: bool
) -> Dict[str, Any]:
    arxiv_hits: List[Dict[str, Any]] = []
    openalex_hits: List[Dict[str, Any]] = []
    errors: List[str] = []
    if include_arxiv:
        try:
            arxiv_hits = search_arxiv(query, max_results=max_results)
        except Exception as exc:
            errors.append(f"arxiv: {exc}")
    if include_openalex:
        try:
            openalex_hits = search_openalex(query, max_results=max_results)
        except Exception as exc:
            errors.append(f"openalex: {exc}")
    return {"arxiv": arxiv_hits, "openalex": openalex_hits, "errors": errors}


def run_local_deep_research(
    workspace: Path,
    query: str,
    max_results: int = 5,
    include_arxiv: bool = True,
    include_openalex: bool = True,
    output_path: Optional[str] = None,
    record_to_db: bool = True,
) -> Dict[str, Any]:
    """Execute discovery-first literature synthesis and log findings to cs_turns.db."""
    workspace = workspace.resolve()
    local_hits = search_local_papers(workspace, query, max_results=max_results)
    remote = _fetch_remote_sources(query, max_results, include_arxiv, include_openalex)
    bundle: Dict[str, Any] = {
        "query": query,
        "workspace": str(workspace),
        "local_papers": local_hits,
        "openalex_works": remote["openalex"],
        "arxiv_papers": remote["arxiv"],
        "errors": remote["errors"],
        "logged_learning_id": None,
        "output_file": None,
    }
    bundle["markdown"] = format_research_markdown(bundle)
    if output_path:
        out_file = Path(output_path) if Path(output_path).is_absolute() else workspace / output_path
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(bundle["markdown"], encoding="utf-8")
        bundle["output_file"] = str(out_file)
    if record_to_db:
        turns_db = get_turns_db_path(workspace)
        if not turns_db.exists():
            init_turns_db(turns_db)
        bundle["logged_learning_id"] = log_learning_or_concern(
            workspace=workspace,
            session_id="cs-research",
            kind="LEARNING",
            category="deep-research",
            title=f"Literature synthesis: {query[:80]}",
            details=f"Query: {query} | Local: {len(local_hits)} | OpenAlex: {len(remote['openalex'])} | arXiv: {len(remote['arxiv'])}",
            files=[item["file"] for item in local_hits[:5]],
        )
    return bundle


def _build_parser() -> argparse.ArgumentParser:
    ws_parent = argparse.ArgumentParser(add_help=False)
    ws_parent.add_argument("--workspace", "-w", default=".", help="Workspace directory")
    ws_parent.add_argument("--json", action="store_true", help="Output structured JSON")
    parser = argparse.ArgumentParser(prog="cs-research", parents=[ws_parent])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("arxiv", "openalex", "local"):
        p = sub.add_parser(name, parents=[ws_parent])
        p.add_argument("query")
        p.add_argument("--limit", type=int, default=5)
    p_deep = sub.add_parser("deep", parents=[ws_parent])
    p_deep.add_argument("query")
    p_deep.add_argument("--limit", type=int, default=5)
    p_deep.add_argument("--no-arxiv", action="store_true")
    p_deep.add_argument("--no-openalex", action="store_true")
    p_deep.add_argument("--output", "-o")
    p_gem = sub.add_parser("gemini-api", parents=[ws_parent])
    p_gem.add_argument("prompt")
    p_gem.add_argument("--agent", default=DEFAULT_GEMINI_AGENT)
    p_gem.add_argument("--plan-first", action="store_true")
    p_gem.add_argument("--timeout", type=int, default=600)
    return parser


def main() -> None:
    args = _build_parser().parse_args()
    workspace = Path(args.workspace).resolve()
    if args.cmd == "arxiv":
        print(json.dumps(search_arxiv(args.query, max_results=args.limit), indent=2))
    elif args.cmd == "openalex":
        print(json.dumps(search_openalex(args.query, max_results=args.limit), indent=2))
    elif args.cmd == "local":
        print(json.dumps(search_local_papers(workspace, args.query, max_results=args.limit), indent=2))
    elif args.cmd == "deep":
        bundle = run_local_deep_research(
            workspace, args.query, args.limit, not args.no_arxiv, not args.no_openalex, args.output
        )
        print(json.dumps(bundle, indent=2) if args.json else bundle["markdown"])
    elif args.cmd == "gemini-api":
        print(json.dumps(run_gemini_deep_research(args.prompt, args.agent, args.plan_first, timeout=args.timeout), indent=2))


if __name__ == "__main__":
    main()
