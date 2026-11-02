#!/usr/bin/env python3
"""
ClearSet Gate (`cs-gate`): Deterministic Test Gate & Automated Turn Auditor.
Executes test/verification commands, captures exit codes and logs, and
automatically logs the audit result to cs_turns.db.
"""

import argparse
import datetime
import json
import shlex
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from clearset.engine import (
    find_workspace,
    get_cs_dir,
    get_turns_db_path,
    log_turn_action,
)


def get_consecutive_gate_failures(workspace: Path) -> int:
    """Count recent consecutive verification gate failures from cs_turns.db."""
    turns_db = get_turns_db_path(workspace)
    if not turns_db.exists():
        cs_dir = get_cs_dir(workspace)
        turns_db = cs_dir / "cta_turns.db"
    if not turns_db.exists():
        return 0

    try:
        conn = sqlite3.connect(turns_db)
        cur = conn.cursor()
        cur.execute(
            """
            SELECT status FROM turn_actions
            WHERE action_type = 'VERIFICATION'
            ORDER BY id DESC LIMIT 10
            """
        )
        rows = cur.fetchall()
        conn.close()
        consecutive = 0
        for (status,) in rows:
            if status == "FAILED":
                consecutive += 1
            else:
                break
        return consecutive
    except Exception:
        return 0


def perform_safe_rollback(workspace: Path, files: Optional[List[str]] = None) -> Optional[str]:
    """Saves a diff backup to .cs/rollback_backups and /trash, then restores git worktree."""
    git_dir = workspace / ".git"
    if not git_dir.exists():
        return None

    # 1. Capture uncommitted diff
    diff_cmd = ["git", "diff"]
    if files:
        diff_cmd += ["--"] + files
    diff_res = subprocess.run(diff_cmd, cwd=workspace, capture_output=True, text=True)
    diff_text = diff_res.stdout.strip()

    if not diff_text:
        return None

    # 2. Save diff backup safely
    timestamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_dir = workspace / ".cs" / "rollback_backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_file = backup_dir / f"failure_rollback_{timestamp}.diff"
    backup_file.write_text(diff_text, encoding="utf-8")

    # Also backup to /trash if available per user rules
    trash_dir = Path("/home/arika/trash/rollback_diffs")
    try:
        trash_dir.mkdir(parents=True, exist_ok=True)
        (trash_dir / f"failure_rollback_{timestamp}.diff").write_text(diff_text, encoding="utf-8")
    except OSError:
        pass

    # 3. Restore files
    restore_cmd = ["git", "checkout", "--"] + (files if files else ["."])
    subprocess.run(restore_cmd, cwd=workspace, capture_output=True, text=True)

    return str(backup_file)


def run_verification_gate(
    workspace: Path,
    command_str: str,
    milestone: str = "M001",
    phase: str = "01",
    task: str = "verification",
    files: Optional[List[str]] = None,
    record_to_db: bool = True,
    timeout_seconds: int = 120,
    auto_rollback: bool = False,
    max_consecutive_failures: int = 2,
) -> Dict[str, Any]:
    cmd_parts = shlex.split(command_str)
    try:
        proc = subprocess.run(
            cmd_parts,
            cwd=workspace,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout_seconds,
        )
        exit_code = proc.returncode
        stdout_output = proc.stdout.strip()
        stderr_output = proc.stderr.strip()
    except subprocess.TimeoutExpired:
        exit_code = 124
        stdout_output = ""
        stderr_output = f"Command timed out after {timeout_seconds} seconds."
    except Exception as e:
        exit_code = 1
        stdout_output = ""
        stderr_output = f"Execution error: {str(e)}"

    passed = (exit_code == 0)
    status_str = "PASSED" if passed else "FAILED"
    summary_text = stdout_output.splitlines()[-1] if stdout_output else (stderr_output.splitlines()[-1] if stderr_output else "")

    consecutive_failures = 0
    if not passed:
        prev_failures = get_consecutive_gate_failures(workspace)
        consecutive_failures = prev_failures + 1

    action_id = None
    if record_to_db:
        turns_db = get_turns_db_path(workspace)
        if turns_db.exists():
            desc = f"Gate check: `{command_str}` -> {status_str} (exit {exit_code})"
            action_id = log_turn_action(
                workspace=workspace,
                session_id="active-session",
                milestone=milestone,
                phase=phase,
                task=task,
                action_type="VERIFICATION",
                description=desc,
                status=status_str,
                files=files or [],
                summary=summary_text,
            )

    rollback_triggered = False
    rollback_backup = None
    if not passed and auto_rollback and consecutive_failures >= max_consecutive_failures:
        rollback_backup = perform_safe_rollback(workspace, files=files)
        if rollback_backup:
            rollback_triggered = True

    return {
        "status": status_str,
        "exit_code": exit_code,
        "passed": passed,
        "command": command_str,
        "summary": summary_text,
        "stdout": stdout_output,
        "stderr": stderr_output,
        "logged_action_id": action_id,
        "consecutive_failures": consecutive_failures,
        "rollback_triggered": rollback_triggered,
        "rollback_backup": rollback_backup,
    }


def main():
    parser = argparse.ArgumentParser(
        description="ClearSet Gate (`cs-gate`): Deterministic Test Runner & SQLite Audit Gate"
    )
    parser.add_argument("command", help="Command to execute (e.g., 'pytest tests/' or 'ruff check .')")
    parser.add_argument("--workspace", "-w", default=".", help="Workspace root path")
    parser.add_argument("--milestone", "-m", default="M001", help="Milestone identifier")
    parser.add_argument("--phase", "-p", default="01", help="Phase identifier")
    parser.add_argument("--task", "-t", default="verification", help="Task identifier")
    parser.add_argument("--files", nargs="*", default=[], help="Associated target files")
    parser.add_argument("--no-db", action="store_true", help="Do not write audit entry to cs_turns.db")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    parser.add_argument("--auto-rollback", action="store_true", help="Automatically revert uncommitted changes if gate fails consecutively")
    parser.add_argument("--max-failures", type=int, default=2, help="Consecutive failure threshold to trigger rollback (default: 2)")

    args = parser.parse_args()
    workspace = find_workspace(Path(args.workspace).resolve())

    res = run_verification_gate(
        workspace=workspace,
        command_str=args.command,
        milestone=args.milestone,
        phase=args.phase,
        task=args.task,
        files=args.files,
        record_to_db=not args.no_db,
        auto_rollback=args.auto_rollback,
        max_consecutive_failures=args.max_failures,
    )

    if args.json:
        print(json.dumps(res, indent=2))
    else:
        status_label = "[PASSED]" if res["passed"] else "[FAILED]"
        print(f"ClearSet Gate: {status_label} (Exit Code: {res['exit_code']})")
        print(f"Command: {res['command']}")
        if res["logged_action_id"]:
            print(f"Audit recorded to cs_turns.db with ID: #{res['logged_action_id']}")
        if res.get("rollback_triggered"):
            print(f"\n[FAST ROLLBACK TRIGGERED]: {res['consecutive_failures']} consecutive gate failures detected.")
            print(f"Uncommitted changes reverted. Diff backup saved to: {res['rollback_backup']}")
        elif res.get("consecutive_failures", 0) > 0 and not res["passed"]:
            print(f"Consecutive Failures: {res['consecutive_failures']} (Rollback threshold: {args.max_failures})")
        if res["stdout"]:
            print(f"\n--- Output ---\n{res['stdout'][:500]}")
        if res["stderr"]:
            print(f"\n--- Stderr ---\n{res['stderr'][:500]}")

    sys.exit(res["exit_code"])


if __name__ == "__main__":
    main()
