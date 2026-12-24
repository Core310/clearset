#!/usr/bin/env python3
"""Zero-dependency document extractors and section chunker for ClearSet."""

import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DOC_EXTENSIONS = {".pdf", ".md", ".txt", ".tex", ".bib", ".rst", ".docx", ".pptx", ".ipynb"}
DOC_IGNORED_DIRS = {
    ".git", ".cs", ".cta", ".cache", "__pycache__", "node_modules",
    ".venv", "venv", "trash", ".ruff_cache", "dist", "build",
}
_SLIDE_RE = re.compile(r"^ppt/slides/slide(\d+)\.xml$")
_MD_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


def extract_pdf(path: Path, timeout: int) -> Tuple[List[Dict[str, Any]], int, str, str]:
    """Extract per-page text from a PDF using pdftotext split on form feeds."""
    if not shutil.which("pdftotext"):
        return [], 0, "error", "pdftotext binary not found"
    try:
        proc = subprocess.run(
            ["pdftotext", str(path), "-"],
            capture_output=True, text=True, errors="replace", timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        return [], 0, "timeout", f"pdftotext exceeded {timeout}s timeout"
    except OSError as exc:
        return [], 0, "error", str(exc)

    if proc.returncode != 0:
        err = (proc.stderr or "").strip() or f"pdftotext exit {proc.returncode}"
        return [], 0, "error", err[:300]

    raw_pages = proc.stdout.split("\f")
    if raw_pages and raw_pages[-1] == "":
        raw_pages.pop()
    page_count = max(len(raw_pages), 1 if proc.stdout.strip() else 0)
    sections: List[Dict[str, Any]] = []
    for idx, page_txt in enumerate(raw_pages, start=1):
        cleaned = page_txt.strip()
        if cleaned:
            sections.append({"page_start": idx, "page_end": idx, "heading": f"Page {idx}", "text": cleaned})
    if not sections:
        return [], page_count, "empty_text", "no extractable text (possibly scanned PDF)"
    return sections, page_count, "ok", ""


def extract_docx(path: Path) -> Tuple[List[Dict[str, Any]], int, str, str]:
    """Extract paragraph text from a DOCX archive via stdlib zipfile + ElementTree."""
    try:
        with zipfile.ZipFile(path) as zf:
            if "word/document.xml" not in zf.namelist():
                return [], 0, "error", "missing word/document.xml"
            root = ET.fromstring(zf.read("word/document.xml"))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ET.ParseError, OSError, KeyError, RuntimeError, zlib.error, EOFError) as exc:
        return [], 0, "error", str(exc)[:300]

    paras: List[str] = []
    for elem in root.iter():
        if elem.tag.endswith("}p") or elem.tag == "p":
            texts = [t.text for t in elem.iter() if (t.tag.endswith("}t") or t.tag == "t") and t.text]
            joined = "".join(texts).strip()
            if joined:
                paras.append(joined)
    body = "\n\n".join(paras).strip()
    if not body:
        return [], 1, "empty_text", "empty docx"
    return [{"page_start": 1, "page_end": 1, "heading": path.stem, "text": body}], 1, "ok", ""


def extract_pptx(path: Path) -> Tuple[List[Dict[str, Any]], int, str, str]:
    """Extract slide-numbered text from a PPTX archive via stdlib zipfile + ElementTree."""
    try:
        with zipfile.ZipFile(path) as zf:
            slides: List[Tuple[int, str]] = []
            for name in zf.namelist():
                m = _SLIDE_RE.match(name)
                if m:
                    slides.append((int(m.group(1)), name))
            slides.sort(key=lambda x: x[0])
            sections: List[Dict[str, Any]] = []
            for slide_num, member in slides:
                root = ET.fromstring(zf.read(member))
                texts = [t.text.strip() for t in root.iter() if (t.tag.endswith("}t") or t.tag == "t") and t.text and t.text.strip()]
                if texts:
                    sections.append({"page_start": slide_num, "page_end": slide_num, "heading": f"Slide {slide_num}", "text": "\n".join(texts)})
            page_count = len(slides)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ET.ParseError, OSError, KeyError, RuntimeError, zlib.error, EOFError) as exc:
        return [], 0, "error", str(exc)[:300]

    if not sections:
        return [], page_count, "empty_text", "empty pptx"
    return sections, page_count, "ok", ""


def extract_ipynb(path: Path) -> Tuple[List[Dict[str, Any]], int, str, str]:
    """Extract markdown and code cell sources from a Jupyter notebook."""
    try:
        nb = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError) as exc:
        return [], 0, "error", str(exc)[:300]

    sections: List[Dict[str, Any]] = []
    cells = nb.get("cells") if isinstance(nb, dict) else None
    if not isinstance(cells, list):
        return [], 0, "error", "invalid notebook structure"
    for idx, cell in enumerate(cells, start=1):
        if not isinstance(cell, dict):
            continue
        src = cell.get("source", "")
        text = ("".join(str(x) for x in src) if isinstance(src, list) else str(src)).strip()
        if text:
            ctype = cell.get("cell_type", "cell")
            sections.append({"page_start": idx, "page_end": idx, "heading": f"Cell {idx} ({ctype})", "text": text})
    if not sections:
        return [], len(cells), "empty_text", "empty notebook"
    return sections, len(cells), "ok", ""


def extract_markdown(text: str, fallback_heading: str) -> List[Dict[str, Any]]:
    """Split markdown into heading sections while ignoring fenced code blocks."""
    sections: List[Dict[str, Any]] = []
    cur_heading = fallback_heading
    buf: List[str] = []
    in_fence = False
    for line in text.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            buf.append(line)
            continue
        m = None if in_fence else _MD_HEADING_RE.match(line)
        if m:
            body = "\n".join(buf).strip()
            if body:
                sections.append({"page_start": 1, "page_end": 1, "heading": cur_heading, "text": body})
            cur_heading = m.group(2).strip()
            buf = [line]
        else:
            buf.append(line)
    body = "\n".join(buf).strip()
    if body:
        sections.append({"page_start": 1, "page_end": 1, "heading": cur_heading, "text": body})
    return sections


def extract_document(path: Path, pdf_timeout: int) -> Tuple[List[Dict[str, Any]], int, str, str]:
    """Dispatch document extraction by extension."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        return extract_pdf(path, pdf_timeout)
    if ext == ".docx":
        return extract_docx(path)
    if ext == ".pptx":
        return extract_pptx(path)
    if ext == ".ipynb":
        return extract_ipynb(path)
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError as exc:
        return [], 0, "error", str(exc)[:300]
    if not text:
        return [], 1, "empty_text", "empty file"
    if ext == ".md":
        return extract_markdown(text, path.stem), 1, "ok", ""
    return [{"page_start": 1, "page_end": 1, "heading": path.stem, "text": text}], 1, "ok", ""


def chunk_sections(
    sections: List[Dict[str, Any]], max_chunk_chars: int = 2400, overlap: int = 200
) -> List[Dict[str, Any]]:
    """Split oversized sections on clean boundaries while preserving page/heading metadata."""
    if max_chunk_chars <= 0:
        raise ValueError("max_chunk_chars must be positive")
    overlap = max(0, overlap)
    chunks: List[Dict[str, Any]] = []
    for sec in sections:
        text = sec["text"].strip()
        if not text:
            continue
        if len(text) <= max_chunk_chars:
            chunks.append({
                "page_start": sec["page_start"], "page_end": sec["page_end"],
                "heading": sec["heading"], "content": text,
            })
            continue
        start, n = 0, len(text)
        while start < n:
            end = min(start + max_chunk_chars, n)
            if end < n:
                cut = text.rfind("\n\n", start + max_chunk_chars // 2, end)
                if cut == -1:
                    cut = text.rfind("\n", start + max_chunk_chars // 2, end)
                if cut == -1:
                    cut = text.rfind(" ", start + max_chunk_chars // 2, end)
                if cut > start:
                    end = cut
            piece = text[start:end].strip()
            if piece:
                chunks.append({
                    "page_start": sec["page_start"], "page_end": sec["page_end"],
                    "heading": sec["heading"], "content": piece,
                })
            if end >= n:
                break
            next_start = end - overlap if overlap < (end - start) else end
            start = next_start if next_start > start else end
    return chunks


def collect_doc_files(workspace: Path, paths: Optional[List[str]]) -> List[Path]:
    """Collect allowed document files under workspace or explicit subpaths."""
    ws = Path(workspace).resolve()
    if not paths:
        return _walk_doc_files(ws)
    found: List[Path] = []
    for raw in paths:
        p = Path(raw)
        cand = p.resolve() if p.is_absolute() else (ws / p).resolve()
        try:
            cand.relative_to(ws)
        except ValueError as exc:
            raise ValueError(f"Path escapes workspace: {raw}") from exc
        if not cand.exists():
            continue
        if cand.is_file() and cand.suffix.lower() in DOC_EXTENSIONS and not cand.is_symlink():
            found.append(cand)
        elif cand.is_dir():
            found.extend(_walk_doc_files(cand))
    return sorted(set(found))


def _walk_doc_files(root_dir: Path) -> List[Path]:
    results: List[Path] = []
    for root, dirs, files in os.walk(root_dir):
        dirs[:] = sorted(d for d in dirs if d not in DOC_IGNORED_DIRS)
        rp = Path(root)
        for fname in sorted(files):
            fp = rp / fname
            if fp.suffix.lower() in DOC_EXTENSIONS and not fp.is_symlink():
                results.append(fp)
    return results
