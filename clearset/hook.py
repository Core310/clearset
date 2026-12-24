#!/usr/bin/env python3
"""
ClearSet Post-Edit Hook Engine (`cs hook` / `cs-hook`)
Provides deterministic post-edit syntax validation and automatic AST database synchronization.
Zero external dependencies (pure Python standard library).
"""

import sys
import os
import ast
import json
import argparse
import py_compile
import subprocess
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

from clearset.continuity import record_post_edit_activity, resolve_owning_workspace
from clearset.engine import find_workspace, get_cs_dir
from clearset.sync import sync_codebase_state


def validate_file_syntax(target_file: Path) -> List[Dict[str, Any]]:
    """Validates file syntax deterministically using standard library parsers."""
    errors: List[Dict[str, Any]] = []
    if not target_file.exists():
        return [{"line": 1, "column": 1, "message": f"File does not exist: {target_file}", "source": "filesystem"}]

    suffix = target_file.suffix.lower()

    if suffix == ".py":
        try:
            with open(target_file, "r", encoding="utf-8") as f:
                source = f.read()
            ast.parse(source, filename=str(target_file))
        except SyntaxError as e:
            errors.append({
                "line": e.lineno or 1,
                "column": e.offset or 1,
                "message": f"SyntaxError: {e.msg}",
                "text": e.text.strip() if e.text else "",
                "source": "ast",
            })
        except Exception as e:
            errors.append({
                "line": 1,
                "column": 1,
                "message": f"Python Parse Error: {str(e)}",
                "source": "python",
            })

    elif suffix == ".json":
        try:
            with open(target_file, "r", encoding="utf-8") as f:
                json.load(f)
        except json.JSONDecodeError as e:
            errors.append({
                "line": e.lineno,
                "column": e.colno,
                "message": f"JSONDecodeError: {e.msg}",
                "source": "json",
            })

    elif suffix in (".yml", ".yaml"):
        try:
            import yaml
            with open(target_file, "r", encoding="utf-8") as f:
                yaml.safe_load(f)
        except ImportError:
            pass
        except Exception as e:
            line_no = getattr(e, "problem_mark", None).line + 1 if hasattr(e, "problem_mark") and getattr(e, "problem_mark", None) else 1
            col_no = getattr(e, "problem_mark", None).column + 1 if hasattr(e, "problem_mark") and getattr(e, "problem_mark", None) else 1
            errors.append({
                "line": line_no,
                "column": col_no,
                "message": f"YAMLError: {str(e)}",
                "source": "yaml",
            })

    elif suffix in (".sh", ".bash"):
        try:
            res = subprocess.run(
                ["bash", "-n", str(target_file)],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode != 0:
                err_msg = res.stderr.strip() or "Bash syntax error"
                errors.append({
                    "line": 1,
                    "column": 1,
                    "message": err_msg,
                    "source": "bash",
                })
        except (subprocess.SubprocessError, FileNotFoundError):
            pass

    return errors


def run_post_edit_hook(
    file_path: str,
    workspace: Optional[Path] = None,
    auto_sync: bool = True,
    source_workspace: Optional[Path] = None,
    tool_name: str = "edit",
) -> Dict[str, Any]:
    """Runs post-edit hook: validates file syntax, records edit activity, and optionally syncs AST."""
    target = Path(file_path).resolve()
    target_ws, _ = resolve_owning_workspace(target, fallback_workspace=workspace)

    # 1. Syntax & lint checks
    errors = validate_file_syntax(target)
    syntax_passed = len(errors) == 0

    # 2. Record coalesced edit provenance regardless of auto_sync (live hooks pass --no-sync)
    activity = record_post_edit_activity(
        target, source_workspace=source_workspace or workspace, tool_name=tool_name
    )

    # 3. Automated codebase sync if valid syntax
    sync_result: Optional[Dict[str, Any]] = None
    if auto_sync and syntax_passed and ((target_ws / ".cs").exists() or (target_ws / ".cta").exists() or (target_ws / ".git").exists()):
        try:
            sync_result = sync_codebase_state(target_ws)
        except Exception as e:
            sync_result = {"status": "error", "error": str(e)}

    status = "PASSED" if syntax_passed else "FAILED"

    return {
        "status": status,
        "file": str(target),
        "workspace": str(target_ws),
        "passed": syntax_passed,
        "errors": errors,
        "synced": sync_result is not None and sync_result.get("status") == "synced",
        "sync_result": sync_result,
        "activity": activity,
    }


def _parse_hook_stdin() -> Tuple[Optional[str], Optional[Path], str, bool]:
    """Read Antigravity PostToolUse JSON payload from stdin when piped."""
    if sys.stdin.isatty():
        return None, None, "edit", False
    try:
        stdin_data = sys.stdin.read().strip()
    except OSError:
        return None, None, "edit", False
    if not stdin_data:
        return None, None, "edit", False
    try:
        payload = json.loads(stdin_data)
    except json.JSONDecodeError:
        return stdin_data, None, "edit", False
    if not isinstance(payload, dict):
        return None, None, "edit", False
    tool_call = payload.get("toolCall", {}) or {}
    tool_name = str(tool_call.get("name") or payload.get("toolName") or payload.get("tool_name") or "edit")
    tool_args = tool_call.get("args", {}) or payload.get("args", {}) or {}
    target_file = next(
        (tool_args.get(k) for k in ("Path", "path", "TargetFile", "file_path", "filepath", "file") if tool_args.get(k)),
        None,
    )
    ws_paths = payload.get("workspacePaths", []) or []
    source_ws = Path(ws_paths[0]).resolve() if ws_paths else None
    return target_file, source_ws, tool_name, True


def _print_syntax_errors(res: Dict[str, Any]) -> None:
    print(f"[POST-EDIT HOOK ERROR]: {res['file']} has syntax errors:", file=sys.stderr)
    for err in res["errors"]:
        line, col, msg = err.get("line", 1), err.get("column", 1), err.get("message", "Error")
        print(f"  Line {line}, Col {col}: {msg}", file=sys.stderr)
        if err.get("text"):
            print(f"    {err['text']}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(
        description="ClearSet Post-Edit Hook (`cs hook post-edit`): Automatic AST Sync & Syntax Linter"
    )
    parser.add_argument("file", nargs="?", default=None, help="Path to edited file (reads stdin if omitted)")
    parser.add_argument("--workspace", "-w", help="Workspace root path")
    parser.add_argument("--no-sync", action="store_true", help="Skip automatic AST sync")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    args = parser.parse_args()

    target_file = args.file
    ws = Path(args.workspace).resolve() if args.workspace else None
    source_ws: Optional[Path] = None
    tool_name, from_hook = "edit", False
    if not target_file or target_file == "-":
        target_file, source_ws, tool_name, from_hook = _parse_hook_stdin()

    if not target_file:
        if from_hook or not sys.stdin.isatty():
            print(json.dumps({}))
            sys.exit(0)
        parser.print_help()
        sys.exit(1)

    res = run_post_edit_hook(
        file_path=target_file, workspace=ws, auto_sync=not args.no_sync,
        source_workspace=source_ws, tool_name=tool_name,
    )
    if from_hook:
        if not res["passed"]:
            _print_syntax_errors(res)
        print(json.dumps({}))
        sys.exit(0 if res["passed"] else 1)

    if args.json:
        print(json.dumps(res, indent=2))
    elif res["passed"]:
        sync_info = f" (AST synced: {res['sync_result'].get('stats', {})})" if res["synced"] else ""
        print(f"[POST-EDIT HOOK]: {res['file']} syntax valid{sync_info}")
    else:
        _print_syntax_errors(res)
    sys.exit(0 if res["passed"] else 1)


if __name__ == "__main__":
    main()
