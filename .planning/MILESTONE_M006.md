# Milestone M006: Cross-Workspace Continuity & Provenance

## Goal
Ensure a fresh agent resuming any ClearSet workspace sees verifiable local git drift, cross-workspace post-edit hook activity, and newer Antigravity sessions that actually edited files in that workspace—without `/cs-resume` FTS poisoning, nested-repo leakage, or `turn_actions` flooding.

## Architecture & Guardrails
- New module `clearset/continuity.py` (<400 lines):
  - `parse_utc_epoch`: normalizes legacy `+00:00Z`, `Z`, arbitrary offsets, and 9-digit nanoseconds.
  - `resolve_owning_workspace`: single bottom-up pass checking project `.cs`/`.cta` (excluding `Path.home() / ".cs"` global config dir) and stopping at `.git` boundaries before outer `.cs` parents.
  - `is_clearset_metadata_file`: strips `./` prefix cleanly (not `lstrip("./")`) so `.cs/*`, `.cta/*`, `.continue-here`, `RESUME HERE.md`, and YAML guides are always ignored.
  - `record_post_edit_activity`: coalesces `POST_EDIT` rows per file within a 15-minute window after the latest checkpoint, logs cross-workspace source origin, fails open on `(sqlite3.Error, OSError)` with 1s timeout, and never auto-initializes `.cs/` in uninitialized directories.
  - `get_dirty_git_status`: gated strictly on `(workspace / ".git").exists()`, filters out ClearSet metadata files, timeout=2s.
  - `get_newer_hub_threads`: read-only SQLite URI query (`mode=ro`) on `thread_workspaces` by exact `workspace_path`, `edit_count >= 1`, `last_edit_epoch > since_epoch + 5.0`, honoring `CLEARSET_HUB_DB=""`.
- Hub provenance (`clearset/hub_sync.py` + minimal hooks in `clearset/hub.py`, keeping `hub.py` <500 lines):
  - Extracts JSON-quoted `Path`/`TargetFile` args from `edit_file`/`write_file`/`write_to_file`/`replace_file_content`/`multi_replace_file_content` tool calls in `transcript.jsonl` into indexed `thread_workspaces` with `thread_workspaces_v2` backfill.
- Hook & Resume wiring (`clearset/hook.py`, `clearset/engine.py`):
  - Live `cs-hook --no-sync` passes `workspacePaths` only as `source_workspace` (never overriding target workspace), preserves strict `{}` stdout contract, and records edits even when `--no-sync` is active.
  - `engine.py` fixes all remaining `+00:00Z` timestamps, includes `timestamp` in `get_latest_checkpoint`, excludes `POST_EDIT` from general `LIMIT 3` / `LIMIT 5` recent action lists, and appends `## Continuity Since Last Checkpoint` on `load_resume_state` only when changes exist.
