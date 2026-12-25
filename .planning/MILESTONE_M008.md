# Milestone M008: ClearSet Cross-Session Research Debate Board & Subagent Visibility

## Goal
Build a portable, zero-dependency SQLite agent-to-agent debate board directly inside ClearSet (`.cs/cs_turns.db` with `~/.cs/global_research.db` fallback for uninitialized folders) so parallel subagents debate claims on ClearSet's board and main agents across tmux sessions can observe live subagent activity and cross-talk via threads—without relying on Antigravity's proprietary `swarm` tool or Chromium/Playwright overhead.

## Architecture & Guardrails
- `clearset/research_board.py` (`<420` lines, zero pip deps): WAL + `busy_timeout=5000` `research_boards` and `research_board_posts` tables (`STATUS`, `CLAIM`, `EVIDENCE`, `CHALLENGE`, `REBUTTAL`, `CONCESSION`, `NOTE`, `VERDICT`), unanswered-challenge inbox computation (`--for <agent>`), `latest_by_agent` live subagent tracking, cross-workspace discovery (`list --all` scanning active `~/.cs/context_hub.db` projects + `~/.cs/global_research.db` read-only with zero dual-write sync bugs), `--project <name>` routing, Markdown `render`, and `finalize` (preserving unresolved challenges into `research_runs` constraints and syncing compact 1-line `learnings_concerns` for `cs-fetch swarm-packet`).
- `clearset/research_board_cli.py`: clean subparser registration and dict-dispatched `cs-research board <start|post|read|list|render|finalize>` CLI keeping `clearset/research.py` under 500 lines.
- Cross-module wiring:
  - `clearset/research_store.py`: `gather_research_context` surfaces `active_boards` across workspaces.
  - `clearset/continuity.py`: `collect_workspace_continuity` and `format_continuity_block` surface currently `open` workspace boards on `cs resume` (silent when finalized/clean).
  - `clearset/mcp.py`: exposes `cs_research_board_start`, `cs_research_board_post`, `cs_research_board_read`, `cs_research_board_list`, `cs_research_board_finalize` (`35` total MCP tools).
- `skills/cs-research/deep_research_workflow.py` + ClearSet skills:
  - Effort-scaled ClearSet board debate (`debate="auto"` on `comparison`/`deep`, `"always"`, or `"off"`), comfortable internet search budgets (`6-8` search calls/scout, `max_tokens=16_000_000`, `max_seconds=900`), Round 1 stateful scouts posting `STATUS`/`CLAIM` -> Round 2 adversarial Skeptic posting surgical `CHALLENGE`s -> Round 3 waking ONLY challenged stateful scouts for `REBUTTAL`/`CONCESSION` -> Round 4 unified writer + `board finalize`, with full partial-debate durability in SQLite on `BudgetExceeded`.
