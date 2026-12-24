#!/usr/bin/env python3
"""
ClearSet Hub Ingestion & Scrubbing Helpers:
Discovers project/course checkpoints, parses course manifests, and cleans
Antigravity transcript.jsonl logs into compact, noise-free turns.
"""

import datetime
import json
import os
import re
import sqlite3
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from clearset.continuity import (
    is_clearset_metadata_file,
    parse_utc_epoch,
    resolve_owning_workspace,
    utc_now_iso,
)
from clearset.engine import get_latest_checkpoint, parse_continue_here

_USER_REQ_RE = re.compile(r"</?USER_REQUEST>", re.IGNORECASE)
_META_BLOCK_RE = re.compile(r"<ADDITIONAL_METADATA>.*?(?:</ADDITIONAL_METADATA>|$)", re.DOTALL | re.IGNORECASE)
_SETTINGS_BLOCK_RE = re.compile(r"<USER_SETTINGS_CHANGE>.*?(?:</USER_SETTINGS_CHANGE>|$)", re.DOTALL | re.IGNORECASE)
_SETTINGS_TEXT_RE = re.compile(r"The user changed setting `[^`]+` from .*?(?:exact string\.|ask about it\.)", re.DOTALL)
_SKILL_BLOCK_RE = re.compile(r"<SKILL>.*?</SKILL>", re.DOTALL | re.IGNORECASE)
_TAG_STRIP_RE = re.compile(r"</?(?:CONTEXT|SYSTEM)[^>]*>", re.IGNORECASE)
_SLASH_PREFIX_RE = re.compile(r"^/(?:cs-resume|cs-clear|clear|resume|compact)\b[:\s,-]*", re.IGNORECASE)
_BOILERPLATE_ONLY = {"/cs-resume", "/cs-clear", "/clear", "resume", "cs-resume", ""}
COURSE_ALIASES = {
    "gender_and_global_politics": "course wgs wgs3563 womens gender studies",
    "database_management_systems": "course dbms 4513 cs4513",
    "data_mining": "course 5593 cs5593",
    "ethical_and_responsible_ai": "course 4083 cs4083 5083 cs5083 ai ethics",
    "capstone_software_engineering": "course 4273 cs4273 capstone",
}


def _iso_from_mtime(mtime: float) -> str:
    return datetime.datetime.fromtimestamp(mtime, tz=datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def clean_user_text(raw: str) -> str:
    """Strip Antigravity XML wrappers, metadata blocks, and slash command boilerplate."""
    text = _META_BLOCK_RE.sub("", raw or "")
    text = _SETTINGS_BLOCK_RE.sub("", text)
    text = _SETTINGS_TEXT_RE.sub("", text)
    text = _SKILL_BLOCK_RE.sub("", text)
    text = _USER_REQ_RE.sub("", text)
    text = _TAG_STRIP_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    if text.lower() in _BOILERPLATE_ONLY:
        return ""
    stripped = _SLASH_PREFIX_RE.sub("", text).strip()
    return stripped if stripped else ""


def clean_model_text(raw: str) -> str:
    """Compact model response text for clean indexing and snippet display."""
    text = re.sub(r"\[([^\]]+)\]\(file://[^)]+\)", r"\1", raw or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _first_outcome_line(raw: str) -> str:
    """Extract a concise first summary sentence from a model reply."""
    for line in (raw or "").splitlines():
        s = clean_model_text(line).lstrip("#-* ").strip()
        if len(s) >= 18 and not s.lower().startswith("summary:"):
            return _truncate(s, 160)
    return _truncate(clean_model_text(raw), 160)


def extract_transcript_turns(transcript_path: Path) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """Parse transcript.jsonl into cleaned user/model turns plus a compact summary card."""
    turns: List[Dict[str, Any]] = []
    first_intent = ""
    last_intent = ""
    last_outcome = ""
    last_ts = ""
    skip_next_model = False

    with open(transcript_path, "r", encoding="utf-8", errors="replace") as f_in:
        for idx, line in enumerate(f_in):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue

            src = obj.get("source", "")
            kind = obj.get("type", "")
            ts = obj.get("created_at", "") or ""
            step = int(obj.get("step_index", idx))
            raw_content = obj.get("content") or ""

            if src == "USER_EXPLICIT" and kind == "USER_INPUT":
                cleaned = clean_user_text(str(raw_content))
                if cleaned:
                    skip_next_model = False
                    turns.append({"step_index": step, "role": "user", "text": cleaned, "created_at": ts})
                    if not first_intent:
                        first_intent = cleaned
                    last_intent = cleaned
                    last_ts = ts or last_ts
                else:
                    skip_next_model = True
            elif src == "MODEL" and kind == "PLANNER_RESPONSE" and raw_content:
                cleaned = clean_model_text(str(raw_content))
                if cleaned:
                    turns.append({"step_index": step, "role": "model", "text": cleaned, "created_at": ts})
                    if not skip_next_model:
                        last_outcome = _first_outcome_line(str(raw_content))
                    last_ts = ts or last_ts

    if not last_ts:
        last_ts = _iso_from_mtime(transcript_path.stat().st_mtime)

    card = {
        "fallback_title": _truncate(first_intent or "Untitled session", 72),
        "last_user_intent": _truncate(last_intent, 120),
        "last_outcome": last_outcome,
        "updated_at": last_ts,
    }
    return turns, card


def collect_brain_artifacts(brain_dir: Path) -> str:
    """Read compact text from user-facing markdown/scratch notes inside a brain directory."""
    parts: List[str] = []
    for candidate in sorted(brain_dir.glob("*.md")) + sorted((brain_dir / "scratch").glob("*.md")):
        if candidate.name.startswith(".") or not candidate.is_file():
            continue
        try:
            snippet = clean_model_text(candidate.read_text(encoding="utf-8", errors="replace")[:1200])
            if snippet:
                parts.append(f"{candidate.name}: {snippet}")
        except OSError:
            continue
    return " | ".join(parts)


def fetch_antigravity_titles(timeout: float = 0.6) -> Dict[str, Dict[str, Any]]:
    """Best-effort query to ConversationService for titles and archived flags."""
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not token:
        return {}
    url = f"http://{addr}/product.v1.ConversationService/ListConversations"
    payload = json.dumps({"pageSize": 100, "includeArchived": True}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": token,
        },
    )
    meta: Dict[str, Dict[str, Any]] = {}
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for conv in data.get("conversations", []):
            cid = conv.get("id")
            if not cid:
                continue
            ann = conv.get("annotations", {})
            state = conv.get("state", {})
            meta[cid] = {
                "title": ann.get("title") or state.get("summary") or "",
                "archived": 1 if ann.get("archived") else 0,
                "updated_at": state.get("updateTime") or "",
            }
    except Exception:
        return {}
    return meta


def _parse_resume_md(resume_file: Path) -> Dict[str, str]:
    info: Dict[str, str] = {}
    if not resume_file.exists():
        return info
    try:
        text = resume_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return info
    field_map = {
        "milestone": "milestone",
        "phase": "phase",
        "task": "task",
        "next todo": "next_todo",
        "checkpoint timestamp": "last_checkpoint_at",
    }
    for line in text.splitlines():
        m = re.match(r"^\s*[-*]\s+(?:\*\*)?([A-Za-z0-9_ -]+)(?:\*\*)?:\s*(.*)$", line)
        if not m:
            continue
        key = m.group(1).strip().lower()
        if key in field_map:
            info[field_map[key]] = m.group(2).strip()
    return info


def parse_project_checkpoint(project_dir: Path, kind: str = "project") -> Dict[str, str]:
    """Extract normalized checkpoint metadata from RESUME HERE.md, .continue-here, or DB."""
    info = _parse_resume_md(project_dir / "RESUME HERE.md")
    cont = parse_continue_here(project_dir / ".continue-here")
    for k in ("milestone", "phase", "task", "next_todo"):
        if not info.get(k) and cont.get(k):
            info[k] = cont[k]

    db_ckpt = get_latest_checkpoint(project_dir)
    for k in ("milestone", "phase", "task", "next_todo"):
        if not info.get(k) and db_ckpt.get(k):
            info[k] = db_ckpt[k]
    if not info.get("last_checkpoint_at"):
        if db_ckpt.get("timestamp"):
            info["last_checkpoint_at"] = db_ckpt["timestamp"]
        else:
            for marker in ("RESUME HERE.md", ".continue-here", ".planning/STATE.md"):
                p = project_dir / marker
                if p.exists():
                    info["last_checkpoint_at"] = _iso_from_mtime(p.stat().st_mtime)
                    break

    return {
        "name": project_dir.name,
        "path": str(project_dir.resolve()),
        "kind": kind,
        "milestone": info.get("milestone", ""),
        "phase": info.get("phase", ""),
        "task": info.get("task", ""),
        "next_todo": info.get("next_todo", ""),
        "last_checkpoint_at": info.get("last_checkpoint_at", ""),
    }


def default_scan_roots() -> List[Tuple[Path, int, str]]:
    """Return configured workspace roots as (path, max_depth, default_kind)."""
    env_roots = os.environ.get("CLEARSET_HUB_ROOTS", "").strip()
    if env_roots:
        return [(Path(p).expanduser(), 1, "project") for p in env_roots.split(os.pathsep) if p.strip()]
    home = Path.home()
    return [
        (home / "D" / "gh", 1, "project"),
        (home / "D" / "gh" / "home_lab" / "school", 0, "course"),
        (home / "D" / "media" / "courses", 1, "course"),
    ]


def _is_tracked_workspace(path: Path) -> bool:
    markers = ("RESUME HERE.md", ".continue-here", ".cs", ".cta", ".planning")
    return any((path / m).exists() for m in markers)


def discover_projects(roots: Optional[List[Tuple[Path, int, str]]] = None) -> List[Dict[str, str]]:
    """Discover ClearSet/CTA/planning workspaces across configured roots without duplicates."""
    seen: set = set()
    found: List[Dict[str, str]] = []
    for root, depth, default_kind in roots or default_scan_roots():
        if not root.exists():
            continue
        candidates = [root] if depth == 0 else [p for p in sorted(root.iterdir()) if p.is_dir() and not p.name.startswith(".")]
        for cand in candidates:
            resolved = cand.resolve()
            if str(resolved) in seen or not _is_tracked_workspace(resolved):
                continue
            seen.add(str(resolved))
            kind = default_kind
            if (resolved / ".cta").exists() and kind == "project":
                kind = "cta"
            elif (resolved / ".cs").exists() and kind == "project":
                kind = "cs"
            info = parse_project_checkpoint(resolved, kind=kind)
            info["default_tags"] = COURSE_ALIASES.get(resolved.name, kind)
            found.append(info)
    return found


def load_course_manifest(manifest_path: Optional[Path] = None) -> List[Dict[str, str]]:
    """Read course material entries from courses/.manifest.json."""
    target = manifest_path or (Path.home() / "D" / "media" / "courses" / ".manifest.json")
    if not target.exists():
        return []
    try:
        raw = json.loads(target.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return []
    items: List[Dict[str, str]] = []
    if not isinstance(raw, dict):
        return items
    for key, val in raw.items():
        if not isinstance(val, dict):
            continue
        local_path = str(val.get("local_path", ""))
        filename = str(val.get("filename", "")) or Path(local_path).name
        course = "courses"
        if "/courses/" in local_path:
            after = local_path.split("/courses/", 1)[1]
            course = after.split("/", 1)[0] or "courses"
        items.append({
            "item_key": str(key),
            "course": course,
            "title": filename,
            "path": local_path,
            "updated_at": str(val.get("updated_at", "")),
        })
    return items


EDIT_TOOL_NAMES = {
    "edit_file", "write_file", "write_to_file",
    "replace_file_content", "multi_replace_file_content",
}
_PATH_ARG_KEYS = ("Path", "path", "TargetFile", "file_path", "filepath")


def _unwrap_json_arg(val: Any) -> str:
    if not isinstance(val, str):
        return ""
    s = val.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            unwrapped = json.loads(s)
            return unwrapped if isinstance(unwrapped, str) else s[1:-1]
        except json.JSONDecodeError:
            return s[1:-1]
    return s


def extract_edited_workspaces(transcript_path: Path, fallback_mtime: float = 0.0) -> Tuple[Dict[str, Dict[str, Any]], bool]:
    """Extract owning workspaces touched by edit/write tool_calls in transcript.jsonl."""
    workspaces: Dict[str, Dict[str, Any]] = {}
    user_turns = 0
    try:
        lines = transcript_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}, False

    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("source") == "USER_EXPLICIT" and obj.get("type") == "USER_INPUT":
            user_turns += 1
            continue
        calls = obj.get("tool_calls")
        if not isinstance(calls, list):
            continue
        ts = str(obj.get("created_at") or "")
        ep = parse_utc_epoch(ts) or fallback_mtime
        ts_out = ts or (_iso_from_mtime(fallback_mtime) if fallback_mtime else utc_now_iso())
        for call in calls:
            if not isinstance(call, dict) or call.get("name") not in EDIT_TOOL_NAMES:
                continue
            args = call.get("args")
            if not isinstance(args, dict):
                continue
            raw_path = ""
            for key in _PATH_ARG_KEYS:
                if key in args and args[key]:
                    raw_path = _unwrap_json_arg(args[key])
                    break
            if not raw_path:
                continue
            p = Path(raw_path)
            if not p.is_absolute():
                continue
            ws, is_init = resolve_owning_workspace(p)
            if not is_init and not (ws / ".git").exists():
                continue
            try:
                rel = p.resolve().relative_to(ws).as_posix()
            except (OSError, ValueError):
                continue
            if is_clearset_metadata_file(rel):
                continue
            ws_key = str(ws)
            entry = workspaces.setdefault(
                ws_key, {"edit_count": 0, "last_edit_at": ts_out, "last_edit_epoch": ep, "sample_files": []}
            )
            entry["edit_count"] += 1
            if ep >= entry["last_edit_epoch"]:
                entry["last_edit_epoch"] = ep
                entry["last_edit_at"] = ts_out
            if rel not in entry["sample_files"] and len(entry["sample_files"]) < 5:
                entry["sample_files"].append(rel)

    return workspaces, (user_turns == 0)


def ensure_thread_workspaces_table(conn: sqlite3.Connection) -> None:
    """Ensure indexed thread_workspaces provenance table exists in context_hub.db."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS thread_workspaces (
            conversation_id TEXT NOT NULL,
            workspace_path TEXT NOT NULL,
            edit_count INTEGER NOT NULL DEFAULT 0,
            last_edit_at TEXT DEFAULT '',
            last_edit_epoch REAL DEFAULT 0.0,
            sample_files TEXT DEFAULT '[]',
            is_subagent INTEGER DEFAULT 0,
            PRIMARY KEY (conversation_id, workspace_path)
        );
        CREATE INDEX IF NOT EXISTS idx_tw_workspace_epoch
            ON thread_workspaces(workspace_path, last_edit_epoch DESC);
        """
    )


def sync_thread_workspaces_for_transcript(
    cur: sqlite3.Cursor, cid: str, transcript_path: Path, fallback_mtime: float
) -> int:
    """Replace thread_workspaces rows for a single conversation transcript."""
    ws_map, is_subagent = extract_edited_workspaces(transcript_path, fallback_mtime=fallback_mtime)
    cur.execute("DELETE FROM thread_workspaces WHERE conversation_id = ?", (cid,))
    if not ws_map:
        return 0
    cur.executemany(
        "INSERT INTO thread_workspaces (conversation_id, workspace_path, edit_count, last_edit_at, last_edit_epoch, sample_files, is_subagent) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (cid, ws_path, info["edit_count"], info["last_edit_at"], info["last_edit_epoch"], json.dumps(info["sample_files"]), int(is_subagent))
            for ws_path, info in ws_map.items()
        ],
    )
    return len(ws_map)


def backfill_thread_workspaces_if_needed(cur: sqlite3.Cursor) -> int:
    """One-time backfill of thread_workspaces for previously synced threads."""
    row = cur.execute("SELECT mtime FROM sync_state WHERE source = 'thread_workspaces_v2'").fetchone()
    if row is not None:
        return 0
    cur.execute("DELETE FROM thread_workspaces")
    rows = cur.execute("SELECT conversation_id, transcript_path, mtime FROM threads WHERE transcript_path != ''").fetchall()
    total = 0
    for r in rows:
        tp = Path(r["transcript_path"])
        if tp.exists():
            total += sync_thread_workspaces_for_transcript(cur, str(r["conversation_id"]), tp, float(r["mtime"] or 0.0))
    cur.execute(
        "INSERT OR REPLACE INTO sync_state (source, mtime, updated_at) VALUES ('thread_workspaces_v2', ?, ?)",
        (float(total), utc_now_iso()),
    )
    return total
