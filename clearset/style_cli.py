#!/usr/bin/env python3
"""
Baseline draft cache and CLI dispatcher for ClearSet Global Style Memory (`cs style` / `cs-style`).
"""

import argparse
import datetime
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from clearset.style import (
    forget_style_rule,
    format_style_prompt,
    get_style_history,
    get_style_summary,
    infer_domain,
    rebuild_domain_profile,
    record_accepted_sample,
    record_revision_diff,
    record_style_rule,
)

BASELINES_FILENAME = "style_baselines.json"
PROSE_EXTENSIONS = {".md", ".txt", ".tex"}
IGNORED_BASENAMES = {"RESUME HERE.md", ".continue-here", "CHANGELOG.md"}


def _current_git_head(workspace: Path) -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=workspace, capture_output=True, text=True
        )
        return res.stdout.strip() if res.returncode == 0 else "no-git"
    except OSError:
        return "no-git"


def cache_draft_baseline(workspace: Path, file_path: Path, text: str) -> None:
    """Store first-seen draft baseline per git HEAD so later edits yield clean diffs."""
    if file_path.name in IGNORED_BASENAMES or file_path.suffix.lower() not in PROSE_EXTENSIONS:
        return
    cs_dir = workspace / ".cs"
    if not cs_dir.exists():
        return
    cache_path = cs_dir / BASELINES_FILENAME
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    except (OSError, json.JSONDecodeError):
        data = {}

    rel = os.path.relpath(file_path.resolve(), workspace.resolve())
    head = _current_git_head(workspace)
    existing = data.get(rel)
    if existing and existing.get("git_head") == head:
        return

    now = datetime.datetime.now(datetime.timezone.utc).isoformat() + "Z"
    data[rel] = {"baseline_text": text, "git_head": head, "captured_at": now}
    cache_path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def flush_workspace_style_diffs(
    workspace: Path, db_path: Optional[Path] = None
) -> List[Dict[str, Any]]:
    """Record changed prose drafts relative to cached baselines and consume entries."""
    cache_path = workspace / ".cs" / BASELINES_FILENAME
    if not cache_path.exists():
        return []
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []

    results: List[Dict[str, Any]] = []
    remaining: Dict[str, Any] = {}
    for rel, entry in data.items():
        target = workspace / rel
        if not target.exists():
            continue
        current_text = target.read_text(encoding="utf-8", errors="ignore")
        baseline = entry.get("baseline_text", "")
        if current_text.strip() != baseline.strip():
            dom = infer_domain(workspace, rel)
            results.append(
                record_revision_diff(
                    baseline, current_text, domain=dom, file_path=str(target), db_path=db_path
                )
            )
        else:
            remaining[rel] = entry

    cache_path.write_text(json.dumps(remaining, indent=2), encoding="utf-8")
    return results


def attach_style_actions(style_sub: Any) -> None:
    """Register learn, accept, diff, show, prompt, rebuild, and forget actions."""
    p_learn = style_sub.add_parser("learn", help="Record an explicit writing preference rule")
    p_learn.add_argument("--rule", required=True, help="Imperative style rule text")
    p_learn.add_argument("--domain", help="Domain tag (defaults to workspace domain)")
    p_learn.add_argument(
        "--category",
        default="preference",
        choices=["preference", "banned", "formatting", "tone", "structure"],
    )
    p_learn.add_argument("--pin", action="store_true", help="Promote immediately to active")
    p_learn.add_argument("--json", action="store_true")

    p_accept = style_sub.add_parser("accept", help="Learn from an accepted human-edited file")
    p_accept.add_argument("file", help="Path to finalized file")
    p_accept.add_argument("--before", help="Optional initial draft path to diff against")
    p_accept.add_argument("--domain", help="Domain tag")
    p_accept.add_argument("--json", action="store_true")

    p_diff = style_sub.add_parser("diff", help="Learn from a before/after file revision pair")
    p_diff.add_argument("before_file", help="Initial draft file")
    p_diff.add_argument("after_file", help="Final edited file")
    p_diff.add_argument("--domain", help="Domain tag")
    p_diff.add_argument("--json", action="store_true")

    p_show = style_sub.add_parser("show", help="Show learned rules and domain metrics")
    p_show.add_argument("--domain", help="Domain tag")
    p_show.add_argument("--all", action="store_true", help="Include candidate rules")
    p_show.add_argument("--json", action="store_true")

    p_prompt = style_sub.add_parser("prompt", help="Emit compact learned style prompt block")
    p_prompt.add_argument("--domain", help="Domain tag")
    p_prompt.add_argument("--max-rules", type=int, default=10)
    p_prompt.add_argument("--exemplars", type=int, default=2)
    p_prompt.add_argument("--json", action="store_true")

    p_rebuild = style_sub.add_parser("rebuild", help="Rebuild domain metrics from samples")
    p_rebuild.add_argument("--domain", help="Domain tag")
    p_rebuild.add_argument("--json", action="store_true")

    p_forget = style_sub.add_parser("forget", help="Archive a rule by ID or key")
    p_forget.add_argument("target", help="Numeric rule ID or rule text/key")
    p_forget.add_argument("--domain", help="Optional domain scope")
    p_forget.add_argument("--json", action="store_true")

    p_hist = style_sub.add_parser("history", help="Show rule lifecycle edit history")
    p_hist.add_argument("--domain", help="Optional domain filter")
    p_hist.add_argument("--limit", type=int, default=20)
    p_hist.add_argument("--json", action="store_true")


def register_style_subparser(subparsers: Any) -> None:
    """Attach `cs style` subcommand group to `cs` engine CLI."""
    p_style = subparsers.add_parser(
        "style", help="Learn, inspect, and apply cross-project writing style memory"
    )
    style_sub = p_style.add_subparsers(dest="style_command", help="Style actions")
    attach_style_actions(style_sub)


def _cmd_learn(args: Any, workspace: Path, domain: str, use_json: bool) -> None:
    res = record_style_rule(args.rule, domain=domain, category=args.category, pin=args.pin)
    msg = f"Recorded [{res['status']}] ({res['domain']}): {res['rule_text']} (evidence={res['evidence_count']})"
    print(json.dumps(res, indent=2) if use_json else msg)


def _read_sample_text(path: Path) -> str:
    """Read plain prose from .md/.txt or strip markup for .tex/.ipynb/.pdf."""
    if path.suffix.lower() in {".tex", ".ipynb", ".pdf"}:
        from clearset.audit import read_content

        return read_content(str(path))
    return path.read_text(encoding="utf-8")


def _cmd_accept(args: Any, workspace: Path, domain: str, use_json: bool) -> None:
    target = Path(args.file)
    dom = getattr(args, "domain", None) or infer_domain(workspace, str(target))
    before_txt = _read_sample_text(Path(args.before)) if args.before else None
    res = record_accepted_sample(
        _read_sample_text(target), domain=dom, file_path=str(target.resolve()), before_text=before_txt
    )
    msg = f"Accepted sample in '{dom}' ({len(res.get('inferred_rules', []))} rules updated)."
    print(json.dumps(res, indent=2) if use_json else msg)


def _cmd_diff(args: Any, workspace: Path, domain: str, use_json: bool) -> None:
    b_path, a_path = Path(args.before_file), Path(args.after_file)
    dom = getattr(args, "domain", None) or infer_domain(workspace, str(a_path))
    res = record_revision_diff(
        _read_sample_text(b_path), _read_sample_text(a_path), domain=dom, file_path=str(a_path.resolve())
    )
    msg = f"Recorded diff in '{dom}' ({len(res.get('inferred_rules', []))} rules inferred)."
    print(json.dumps(res, indent=2) if use_json else msg)


def _cmd_show(args: Any, workspace: Path, domain: str, use_json: bool) -> None:
    res = get_style_summary(domain=domain, include_candidates=args.all)
    print(json.dumps(res, indent=2) if use_json else format_style_prompt(domain=domain))


def _cmd_prompt(args: Any, workspace: Path, domain: str, use_json: bool) -> None:
    txt = format_style_prompt(domain=domain, max_rules=args.max_rules, exemplars=args.exemplars)
    print(json.dumps({"domain": domain, "prompt": txt}, indent=2) if use_json else txt)


def _cmd_rebuild(args: Any, workspace: Path, domain: str, use_json: bool) -> None:
    res = rebuild_domain_profile(domain=domain)
    msg = f"Rebuilt '{domain}' profile from {res.get('sample_count', 0)} samples."
    print(json.dumps(res, indent=2) if use_json else msg)


def _cmd_forget(args: Any, workspace: Path, domain: str, use_json: bool) -> None:
    ok = forget_style_rule(args.target, domain=getattr(args, "domain", None))
    print(json.dumps({"archived": ok}, indent=2) if use_json else ("Rule archived." if ok else "Rule not found."))


def _cmd_history(args: Any, workspace: Path, domain: str, use_json: bool) -> None:
    events = get_style_history(domain=getattr(args, "domain", None), limit=args.limit)
    if use_json:
        print(json.dumps(events, indent=2))
        return
    if not events:
        print("No style events recorded yet.")
        return
    for ev in events:
        print(f"[{ev['id']}] {ev['event_type']} ({ev['domain']}): {ev['details']} @ {ev['created_at']}")


_STYLE_HANDLERS = {
    "learn": _cmd_learn,
    "accept": _cmd_accept,
    "diff": _cmd_diff,
    "show": _cmd_show,
    "prompt": _cmd_prompt,
    "rebuild": _cmd_rebuild,
    "forget": _cmd_forget,
    "history": _cmd_history,
}


def handle_style_cli(args: Any, workspace: Path) -> None:
    """Execute parsed `cs style` command."""
    cmd = getattr(args, "style_command", None)
    handler = _STYLE_HANDLERS.get(cmd)
    if handler is None:
        print("Usage: cs style {learn,accept,diff,show,prompt,rebuild,forget,history}")
        return
    domain = getattr(args, "domain", None) or infer_domain(workspace)
    use_json = getattr(args, "json", False)
    handler(args, workspace, domain, use_json)


def main() -> None:
    parser = argparse.ArgumentParser(description="ClearSet Global Style Memory (`cs-style`)")
    parser.add_argument("--workspace", "-w", default=".", help="Workspace root path")
    style_sub = parser.add_subparsers(dest="style_command", help="Style actions")
    attach_style_actions(style_sub)
    parsed = parser.parse_args(sys.argv[1:])
    handle_style_cli(parsed, Path(parsed.workspace).resolve())


if __name__ == "__main__":
    main()
