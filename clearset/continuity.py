#!/usr/bin/env python3
"""Cross-workspace edit tracking and resume continuity provenance for ClearSet."""

import datetime
import json
import os
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from clearset.engine import get_turns_db_path, init_turns_db

_FRAC_RE = re.compile(r"(\.\d{6})\d+")
_CKPT_TS_RE = re.compile(r"Checkpoint Timestamp\**\s*:\s*([^\s\n]+)")
_EDITS_COUNT_RE = re.compile(r"edits=(\d+)")
_META_FILENAMES = {
    "RESUME HERE.md", ".continue-here",
    "cs_codebase_index.yml", "cs_directory_structure.yml",
    "cta_codebase_index.yml", "cta_directory_structure.yml",
}
_POST_EDIT_DEBOUNCE_SEC = 900.0
_THREAD_SKEW_SEC = 5.0


def utc_now_iso() -> str:
    """Return a valid RFC-3339/ISO-8601 UTC timestamp ending in Z."""
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def parse_utc_epoch(raw: Optional[str]) -> Optional[float]:
    """Parse ClearSet/Antigravity timestamps (including +00:00Z and 9-digit ns) to UTC epoch."""
    if not raw or not isinstance(raw, str):
        return None
    txt = raw.strip()
    if not txt:
        return None
    if txt.endswith("+00:00Z") or txt.endswith("-00:00Z"):
        txt = txt[:-1]
    elif txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    txt = _FRAC_RE.sub(r"\1", txt)
    try:
        dt = datetime.datetime.fromisoformat(txt)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()


def _is_project_cs_dir(parent: Path) -> bool:
    if (parent / ".cta").exists():
        return True
    if (parent / ".cs").exists():
        return parent != Path.home().resolve()
    return False


def resolve_owning_workspace(
    target_file: Path, fallback_workspace: Optional[Path] = None
) -> Tuple[Path, bool]:
    """Resolve nearest workspace bottom-up without crossing .git or hijacking ~/.cs."""
    target = Path(target_file).resolve()
    start = target if target.is_dir() else target.parent
    for parent in [start] + list(start.parents):
        if _is_project_cs_dir(parent):
            return parent, True
        if (parent / ".git").exists():
            return parent, False
    if fallback_workspace is not None:
        fb = Path(fallback_workspace).resolve()
        return fb, _is_project_cs_dir(fb)
    return start, False


def is_clearset_metadata_file(rel_path: str) -> bool:
    """Return True for ClearSet-generated metadata paths that should not log edits."""
    norm = rel_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    if norm.startswith(".cs/") or norm.startswith(".cta/") or norm in (".cs", ".cta"):
        return True
    return Path(norm).name in _META_FILENAMES


def _latest_checkpoint_epoch_db(cur: sqlite3.Cursor) -> Optional[float]:
    row = cur.execute("SELECT timestamp FROM checkpoints ORDER BY id DESC LIMIT 1").fetchone()
    return parse_utc_epoch(row[0]) if row and row[0] else None


def record_post_edit_activity(
    target_file: Path,
    source_workspace: Optional[Path] = None,
    tool_name: str = "edit",
    session_id: str = "post-edit-hook",
) -> Dict[str, Any]:
    """Record a coalesced POST_EDIT turn row in the target file's owning workspace."""
    target = Path(target_file).resolve()
    target_ws, is_init = resolve_owning_workspace(target, fallback_workspace=None)
    if not is_init:
        return {"recorded": False, "reason": "workspace_not_initialized", "workspace": str(target_ws)}

    try:
        rel_path = target.relative_to(target_ws).as_posix()
    except ValueError:
        return {"recorded": False, "reason": "outside_workspace", "workspace": str(target_ws)}

    if is_clearset_metadata_file(rel_path):
        return {"recorded": False, "reason": "metadata_ignored", "workspace": str(target_ws)}

    src_ws = Path(source_workspace).resolve() if source_workspace is not None else None
    cross_ws = bool(src_ws is not None and src_ws != target_ws)
    desc = f"Cross-workspace {tool_name} from {src_ws}: {rel_path}" if cross_ws else f"Edited {rel_path}"
    now_iso = utc_now_iso()
    now_ep = parse_utc_epoch(now_iso) or 0.0
    files_json = json.dumps([rel_path])
    turns_db = get_turns_db_path(target_ws)

    try:
        if not turns_db.exists():
            init_turns_db(turns_db)
        conn = sqlite3.connect(turns_db, timeout=1.0)
        try:
            cur = conn.cursor()
            has_tbl = cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='turn_actions'").fetchone()
            if not has_tbl:
                conn.close()
                init_turns_db(turns_db)
                conn = sqlite3.connect(turns_db, timeout=1.0)
                cur = conn.cursor()
            ckpt_ep = _latest_checkpoint_epoch_db(cur)
            row = cur.execute(
                "SELECT id, timestamp, output_summary FROM turn_actions "
                "WHERE action_type = 'POST_EDIT' AND files_touched = ? ORDER BY id DESC LIMIT 1",
                (files_json,),
            ).fetchone()
            coalesced = False
            if row:
                prev_ep = parse_utc_epoch(row[1]) or 0.0
                within_window = (now_ep - prev_ep) <= _POST_EDIT_DEBOUNCE_SEC
                after_ckpt = ckpt_ep is None or prev_ep > ckpt_ep
                if within_window and after_ckpt:
                    m = _EDITS_COUNT_RE.search(row[2] or "")
                    new_cnt = (int(m.group(1)) if m else 1) + 1
                    summary = f"edits={new_cnt}; source={src_ws or target_ws}"
                    cur.execute(
                        "UPDATE turn_actions SET timestamp=?, description=?, output_summary=? WHERE id=?",
                        (now_iso, desc, summary, int(row[0])),
                    )
                    coalesced = True
            if not coalesced:
                summary = f"edits=1; source={src_ws or target_ws}"
                cur.execute(
                    "INSERT INTO turn_actions (session_id, timestamp, milestone, phase, task, action_type, description, status, files_touched, output_summary) "
                    "VALUES (?, ?, 'LIVE', 'post-edit', 'hook', 'POST_EDIT', ?, 'RECORDED', ?, ?)",
                    (session_id, now_iso, desc, files_json, summary),
                )
            conn.commit()
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        return {"recorded": False, "reason": f"db_error: {exc}", "workspace": str(target_ws)}

    return {
        "recorded": True, "workspace": str(target_ws), "rel_path": rel_path,
        "cross_workspace": cross_ws, "coalesced": coalesced,
    }


def get_checkpoint_epoch(workspace: Path, resume_content: str = "") -> Optional[float]:
    """Determine UTC epoch of the latest checkpoint for workspace."""
    ws = Path(workspace).resolve()
    m = _CKPT_TS_RE.search(resume_content or "")
    if m:
        parsed = parse_utc_epoch(m.group(1).strip("`* "))
        if parsed is not None:
            return parsed
    turns_db = get_turns_db_path(ws)
    if turns_db.exists():
        try:
            conn = sqlite3.connect(turns_db, timeout=1.0)
            try:
                ep = _latest_checkpoint_epoch_db(conn.cursor())
                if ep is not None:
                    return ep
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    resume_file = ws / "RESUME HERE.md"
    if resume_file.exists():
        try:
            return resume_file.stat().st_mtime
        except OSError:
            pass
    return None


def get_uncheckpointed_edits(
    workspace: Path, since_epoch: Optional[float], limit: int = 10
) -> List[Dict[str, Any]]:
    """Return deduplicated POST_EDIT files recorded after since_epoch."""
    turns_db = get_turns_db_path(Path(workspace).resolve())
    if not turns_db.exists():
        return []
    try:
        conn = sqlite3.connect(turns_db, timeout=1.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT timestamp, description, files_touched, output_summary "
                "FROM turn_actions WHERE action_type = 'POST_EDIT' ORDER BY id DESC LIMIT 80"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []

    seen: set = set()
    out: List[Dict[str, Any]] = []
    for r in rows:
        ep = parse_utc_epoch(r["timestamp"])
        if since_epoch is not None and (ep is None or ep <= since_epoch + 1.0):
            continue
        try:
            files = json.loads(r["files_touched"] or "[]")
        except json.JSONDecodeError:
            files = []
        rel = files[0] if files else ""
        if not rel or rel in seen:
            continue
        seen.add(rel)
        out.append({
            "rel_path": rel, "timestamp": r["timestamp"],
            "description": r["description"], "summary": r["output_summary"],
        })
        if len(out) >= limit:
            break
    return out


def _porcelain_path(line: str) -> str:
    raw = line[3:].strip() if len(line) > 3 else line.strip()
    if " -> " in raw:
        raw = raw.split(" -> ", 1)[1].strip()
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        raw = raw[1:-1]
    return raw


def get_dirty_git_status(workspace: Path, limit: int = 15, timeout: float = 2.0) -> Dict[str, Any]:
    """Return compact porcelain git status ONLY when workspace itself is a git repo root."""
    ws = Path(workspace).resolve()
    if not (ws / ".git").exists():
        return {"is_git": False, "dirty_count": 0, "entries": [], "truncated": False}
    try:
        proc = subprocess.run(
            ["git", "-C", str(ws), "status", "--porcelain=v1", "--untracked-files=normal"],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"is_git": True, "dirty_count": 0, "entries": [], "truncated": False, "error": "git_timeout_or_error"}
    if proc.returncode != 0:
        return {"is_git": True, "dirty_count": 0, "entries": [], "truncated": False}
    lines = [
        ln.rstrip() for ln in proc.stdout.splitlines()
        if ln.strip() and not is_clearset_metadata_file(_porcelain_path(ln))
    ]
    return {
        "is_git": True, "dirty_count": len(lines),
        "entries": lines[:limit], "truncated": len(lines) > limit,
    }


def _resolve_hub_db_readonly(hub_db_path: Optional[Path]) -> Optional[Path]:
    if hub_db_path is not None:
        return Path(hub_db_path)
    if "CLEARSET_HUB_DB" in os.environ:
        raw = os.environ.get("CLEARSET_HUB_DB", "").strip()
        return Path(raw) if raw else None
    return Path.home() / ".cs" / "context_hub.db"


def get_newer_hub_threads(
    workspace: Path,
    since_epoch: Optional[float],
    limit: int = 3,
    hub_db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Query global hub read-only for sessions that edited this exact workspace after since_epoch."""
    if since_epoch is None:
        return []
    db_path = _resolve_hub_db_readonly(hub_db_path)
    if db_path is None or not db_path.exists():
        return []

    ws_str = str(Path(workspace).resolve())
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
        conn.row_factory = sqlite3.Row
        try:
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='thread_workspaces'"
            ).fetchone()
            if not has_tbl:
                return []
            rows = conn.execute(
                """
                SELECT tw.conversation_id, tw.edit_count, tw.last_edit_at, tw.last_edit_epoch,
                       tw.sample_files, tw.is_subagent, t.title, t.last_outcome
                FROM thread_workspaces tw
                LEFT JOIN threads t ON t.conversation_id = tw.conversation_id
                WHERE tw.workspace_path = ? AND tw.edit_count >= 1 AND tw.last_edit_epoch > ?
                ORDER BY tw.is_subagent ASC, tw.last_edit_epoch DESC
                LIMIT ?
                """,
                (ws_str, float(since_epoch) + _THREAD_SKEW_SEC, int(limit)),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []

    out: List[Dict[str, Any]] = []
    for r in rows:
        try:
            samples = json.loads(r["sample_files"] or "[]")
        except json.JSONDecodeError:
            samples = []
        cid = str(r["conversation_id"])
        out.append({
            "conversation_id": cid[:8], "full_id": cid,
            "title": (r["title"] or "Untitled session").strip(),
            "edit_count": int(r["edit_count"]), "last_edit_at": r["last_edit_at"],
            "sample_files": samples, "is_subagent": bool(r["is_subagent"]),
            "last_outcome": (r["last_outcome"] or "")[:140],
        })
    return out


def collect_workspace_continuity(
    workspace: Path, resume_content: str = "", hub_db_path: Optional[Path] = None
) -> Dict[str, Any]:
    """Collect verifiable workspace drift and cross-session provenance since last checkpoint."""
    ws = Path(workspace).resolve()
    ckpt_ep = get_checkpoint_epoch(ws, resume_content)
    dirty_git = get_dirty_git_status(ws)
    edits = get_uncheckpointed_edits(ws, since_epoch=ckpt_ep)
    threads = get_newer_hub_threads(ws, since_epoch=ckpt_ep, hub_db_path=hub_db_path)
    from .research_board import list_research_boards

    open_boards = list_research_boards(ws, include_all=False, status="open", limit=3, hub_db_path=hub_db_path)
    return {
        "checkpoint_epoch": ckpt_ep,
        "dirty_git": dirty_git,
        "uncheckpointed_edits": edits,
        "newer_threads": threads,
        "open_boards": open_boards,
    }


def format_continuity_block(data: Dict[str, Any]) -> str:
    """Format compact continuity provenance section; returns empty string when clean."""
    dirty = data.get("dirty_git", {})
    edits = data.get("uncheckpointed_edits", [])
    threads = data.get("newer_threads", [])
    open_boards = data.get("open_boards", [])
    if not dirty.get("dirty_count") and not edits and not threads and not open_boards:
        return ""

    lines = ["## Continuity Since Last Checkpoint (Historical Provenance)"]
    if dirty.get("dirty_count"):
        lines.append(f"- Uncommitted git changes ({dirty['dirty_count']}):")
        for entry in dirty.get("entries", []):
            lines.append(f"  - {entry}")
        if dirty.get("truncated"):
            rem = dirty["dirty_count"] - len(dirty.get("entries", []))
            lines.append(f"  - ... (+{rem} more)")
    if edits:
        lines.append(f"- Uncheckpointed post-edit hook activity ({len(edits)} files):")
        for ed in edits:
            lines.append(f"  - {ed['rel_path']} ({ed['description']}; {ed['summary']})")
    if threads:
        lines.append("- Newer sessions that edited this workspace (inspect via `cs hub thread <id>`):")
        for th in threads:
            tag = " [subagent]" if th["is_subagent"] else ""
            files_str = f" [{', '.join(th['sample_files'][:3])}]" if th["sample_files"] else ""
            lines.append(f"  - [{th['conversation_id']}]{tag} {th['title']} ({th['edit_count']} edits){files_str}")
    if open_boards:
        lines.append("- Active research debate boards (inspect via `cs-research board read <id>`):")
        for b in open_boards:
            lines.append(
                f"  - [board #{b['board_id']}] {b['query'][:90]} "
                f"({b['post_count']} posts, {b['open_challenges']} open challenges)"
            )
    return "\n".join(lines)
