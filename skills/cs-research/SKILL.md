---
name: cs-research
description: Autonomous multi-wave Deep Research engine with ClearSet's cross-session SQLite Debate Board (parallel web/Reddit/HN/docs/academic scouts + adversarial Skeptic cross-examination + stateful rebuttals + zero-dep Gemini Interactions REST API). Proactively recommend or invoke whenever the user asks for deep research, thesis/literature reviews, paper/dataset/training feasibility (e.g., francis), startup/market/competitor analysis, or multi-source technical tradeoffs—works inside and outside ClearSet repos, shares live subagent board state across tmux sessions, keeps briefings ephemeral in chat, persists structured runs into cs_turns.db when initialized, and feeds directly into cs-planner and cs-swarm.
---

# ClearSet Deep Research & Cross-Session Debate Board Skill (cs-research)

Execute autonomous multi-wave deep research on ClearSet's portable SQLite Debate Board (`.cs/cs_turns.db` or `~/.cs/global_research.db` for uninitialized folders), letting main agents across tmux sessions observe live subagent work and cross-talk via threads, then transition cleanly into ClearSet planning, discussion, and `/cs-swarm` implementation.

## 1. Architecture

- ClearSet Cross-Session Debate Board (`clearset/research_board.py`, zero third-party deps): WAL-enabled SQLite tables (`research_boards`, `research_board_posts`) store live `STATUS`, `CLAIM`, `EVIDENCE`, `CHALLENGE`, `REBUTTAL`, `CONCESSION`, `NOTE`, and `VERDICT` threads. Any tmux session can inspect all active/recent boards via `cs-research board list --all` (discovered via `~/.cs/context_hub.db`) and cross-talk into another session's board via `--project <name>`.
- Native Multi-Wave Debate Workflow (`skills/cs-research/deep_research_workflow.py` via `run_workflow`): supports `engineering`, `literature`/`thesis`, `startup`, and `general` modes with `debate="auto"` (default: enables Round 2 Skeptic + Round 3 Challenged Scout Rebuttal on `comparison`/`deep` tasks, skipping only trivial `focused` lookups; override with `debate="always"` or `"off"`). Every Round 1-3 post lands in SQLite immediately so partial work survives timeouts or `BudgetExceeded`.
- Zero-Dep Gemini Interactions REST API (optional, requires `GEMINI_API_KEY`): pure-`urllib` client for `POST /v1beta/interactions` and `GET /v1beta/interactions/{id}` supporting `deep-research-preview-04-2026` (default) and `deep-research-max-preview-04-2026`, `steps[]` + inline citation extraction, multi-turn `collaborative_planning`, and automatic timeout cancellation.
- Ephemeral-in-Chat + Clean Workspace Persistence: reports stay ephemeral in chat (no workspace markdown clutter unless `--output` is passed), while `board finalize` persists findings, negative constraints ("why not X"), and surviving unanswered challenges into `.cs/cs_turns.db` (`research_runs` + compact `$1$`-line `learnings_concerns`).

## 2. End-to-End ClearSet Workflow (Research -> Debate -> Plan -> Discuss -> Swarm)

1. Run Deep Research autonomously via `run_workflow`:
   ```python
   run_workflow(
       ScriptPath="/home/arika/.gemini/config/skills/cs-research/deep_research_workflow.py",
       Description="ClearSet Deep Research: <topic>",
       Args={
           "query": "<topic or engineering question>",
           "workspace": "<workspace_path>",
           "mode": "engineering",  # "engineering" | "literature" | "thesis" | "startup" | "general"
           "debate": "auto",       # "auto" (debate on comparison/deep) | "always" | "off"
           "record_to_db": "auto", # "auto" (only if .cs/.cta exists) | True | False
       },
   )
   ```
   (Use `cs-research gemini-api "<prompt>"` instead when the user explicitly asks for Google's Gemini Interactions Deep Research API and `GEMINI_API_KEY` is configured.)
2. Present the ephemeral cited synthesis in chat and note the ClearSet `board_id` (`cs-research board render <id>`) and recorded `research_run_id` (`cs-research show <id>`).
3. If the task is an engineering/build request:
   - Transition directly to `/cs-planner`: draft `MILESTONE -> Phases -> Tasks` grounded in the debate outcomes, pinned versions, and negative constraints.
   - Discuss assumptions and tradeoffs with the user and wait for confirmation (unless autonomous execution was authorized).
   - Dispatch implementation via `/cs-swarm` (`cs swarm-dispatch`): workers calling `cs-fetch swarm-packet <task_id>` automatically inherit compact `research_context` from `.cs/cs_turns.db`.

## 3. CLI Commands (`cs-research`)

```bash
# Check live subagent research boards across ALL active tmux sessions / workspaces
cs-research board list --all
cs-research board list --all --status open

# Inspect or cross-talk into another session's active board by ClearSet project name
cs-research board read 1 --project thesis
cs-research board render 1 --project thesis
cs-research board post 1 --project thesis --from startup-17 --to ALL --kind NOTE --content "Gate 2 buyer check..."

# Run a standalone board directly from any agent or CLI
cs-research board start "Compare FTS5 vs hybrid int8 retrieval" --mode engineering --agents docs,community,skeptic
cs-research board post 1 --from docs --kind CLAIM --content "FTS5 covers 90% of symbol queries" --source "https://..."
cs-research board post 1 --from skeptic --to docs --kind CHALLENGE --reply-to 1 --round 2 --content "Check synonym recall"
cs-research board read 1 --for docs
cs-research board finalize 1 --summary "Use FTS5 default with opt-in int8 RRF"

# Pre-research snapshot, history, and zero-auth source lookups
cs-research context "websocket reconnect backoff" --workspace .
cs-research history --limit 10
cs-research show 1
cs-research hn "sqlite fts5 hybrid search" --limit 5
cs-research arxiv "adversarial patch quantization" --limit 5
cs-research openalex "mobile NPU neural network quantization" --limit 5
cs-research local "AHardwareBuffer" --workspace ~/D/gh/thesis
cs-research gemini-api "Compare int8 PTQ vs QAT degradation" --agent deep-research-preview-04-2026
```

## 4. MCP Tools (`cs-mcp`)

- `cs_research_board_start`, `cs_research_board_post`, `cs_research_board_read`, `cs_research_board_list`, `cs_research_board_finalize`: portable SQLite debate board tools with `project` cross-workspace routing and `include_all` cross-tmux visibility.
- `cs_research_context`, `cs_research_record`, `cs_research_hn`, `cs_research_local`, `cs_research_openalex`, `cs_research_arxiv`, `cs_deep_research`: workspace snapshot, structured recording, zero-auth literature/HN discovery, and zero-dep Gemini Interactions REST.

## 5. Integration With Other ClearSet Skills

- `cs-resume` & `continuity.py`: automatically surfaces any currently `open` research boards in the workspace when resuming so main agents immediately see in-flight subagent activity.
- `cs-planner`: checks `cs-research history`, `cs-research board list --all`, and `cs-research board render <id>` before writing specs.
- `cs-swarm`: `cs-fetch swarm-packet <task_id>` automatically includes finalized `research_context` (summary + negative constraints + unresolved challenges).
- `cs-query`: `cs-fetch turns` surfaces the compact `$1$`-line `deep-research` learning pointer; `cs-research show <id>` and `cs-research board render <id>` load full details on demand.
- `cs-docs`: `cs-research context` searches `.cs/cs_docs.db` automatically before dispatching scouts.
