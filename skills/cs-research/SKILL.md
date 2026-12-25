---
name: cs-research
description: Autonomous multi-wave Deep Research engine (Antigravity run_workflow parallel web/Reddit/HN/docs/academic agents + zero-dep Gemini Interactions REST API). Proactively recommend or invoke whenever the user asks for deep research, thesis/literature reviews, paper/dataset/training feasibility (e.g., francis), startup/market/competitor analysis, or multi-source technical tradeoffs—works both inside and outside ClearSet repos, keeps briefings ephemeral in chat, persists structured runs into cs_turns.db when initialized, and feeds into cs-planner and cs-swarm.
---

# ClearSet Deep Research Skill (cs-research)

Execute autonomous multi-wave deep research grounded in the active ClearSet workspace, then seamlessly transition into ClearSet spec planning, user discussion, and `/cs-swarm` implementation.

## 1. Hybrid Architecture

- Native Antigravity Multi-Wave Workflow (default, zero extra API key): runs `skills/cs-research/deep_research_workflow.py` via `run_workflow`. Supports four tailored modes (`engineering`, `literature`/`thesis`, `startup`, `general`): inspects local workspace state when initialized (`cs-research context`), plans `$2$`-`$6$` disjoint tracks scaled to complexity, fans out parallel `flash` workers across web, Reddit (`site:reddit.com`), HN Algolia (`cs-research hn`), official docs, arXiv, OpenAlex, and local `.cs/cs_docs.db`, runs a Wave 2 verification/gap-fill pass, and synthesizes a single unified cited briefing.
- Zero-Dep Gemini Interactions REST API (optional, requires `GEMINI_API_KEY`): pure-`urllib` client for `POST /v1beta/interactions` and `GET /v1beta/interactions/{id}` supporting `deep-research-preview-04-2026` (default) and `deep-research-max-preview-04-2026`, `steps[]` + inline citation extraction, multi-turn `collaborative_planning` via `previous_interaction_id`, and automatic timeout cancellation.
- Ephemeral-in-Chat + Clean Workspace Persistence: reports stay ephemeral in chat (no markdown clutter written to disk unless `--output` is requested). With `record_to_db="auto"` (default), structured findings, negative constraints ("why not X"), and verified sources persist into `.cs/cs_turns.db` (`research_runs` table + compact `$1$`-line `learnings_concerns` row so `RESUME HERE.md` never bloats) whenever `.cs/` or `.cta/` exists, without creating `.cs/` in casual uninitialized folders unless `record_to_db=true` is explicitly passed.

## 2. End-to-End ClearSet Workflow (Research -> Plan -> Discuss -> Swarm)

1. Run Deep Research autonomously via `run_workflow`:
   ```python
   run_workflow(
       ScriptPath="/home/arika/.gemini/config/skills/cs-research/deep_research_workflow.py",
       Description="ClearSet Deep Research: <topic>",
       Args={
           "query": "<topic or engineering question>",
           "workspace": "<workspace_path>",
           "mode": "engineering",  # "engineering" | "literature" | "thesis" | "startup" | "general"
           "record_to_db": "auto",  # "auto" (only if .cs/.cta exists) | True | False
       },
   )
   ```
   (Use `cs-research gemini-api "<prompt>"` instead when the user explicitly asks for Google's Gemini Interactions Deep Research backend and `GEMINI_API_KEY` is configured.)
2. Present the ephemeral cited synthesis in chat and note the recorded `research_runs` ID (`cs-research show <id>`).
3. If the task is an engineering/build request:
   - Transition directly to `/cs-planner`: draft `MILESTONE -> Phases -> Tasks` referencing real symbols from `cs-fetch context` and grounded in the new research run's pinned versions and negative constraints.
   - Discuss key assumptions, tradeoffs, and edge cases with the user and wait for confirmation (unless autonomous execution was authorized).
   - Dispatch implementation via `/cs-swarm` (`cs swarm-dispatch`): workers running `cs-fetch swarm-packet <task_id>` automatically receive compact `research_context` (summary + constraints/gotchas) from `.cs/cs_turns.db` without re-running web queries.

## 3. CLI Commands (`cs-research`)

```bash
# Pre-research workspace snapshot (cs_docs.db + cs_codebase.db + prior research_runs)
cs-research context "websocket reconnect backoff" --workspace .

# Record an ephemeral synthesis into .cs/cs_turns.db (research_runs + 1-line learning)
cs-research record "websocket backoff" --summary "Use decorrelated jitter..." --constraint "Avoid fixed intervals" --source "https://..."

# Inspect saved research runs across sessions or after /clear
cs-research history --limit 10
cs-research show 1

# Zero-auth source discovery (returns structured JSON)
cs-research hn "sqlite fts5 hybrid search" --limit 5
cs-research arxiv "adversarial patch quantization" --limit 5
cs-research openalex "mobile NPU neural network quantization" --limit 5
cs-research local "AHardwareBuffer" --workspace ~/D/media/courses/thesis

# Single-pass local + OpenAlex + arXiv academic bundle
cs-research deep "2D CNN adversarial facial cloaking Edge TPU" --limit 5 --workspace .

# Zero-dep Gemini Interactions REST API (requires GEMINI_API_KEY)
cs-research gemini-api "Compare int8 PTQ vs QAT degradation" --agent deep-research-preview-04-2026
cs-research gemini-api "Compare int8 PTQ vs QAT degradation" --plan-first
cs-research gemini-api "Approve and execute plan" --continue-id "<interaction_id>"
```

## 4. MCP Tools (`cs-mcp`)

- `cs_research_context`: Compact workspace snapshot across `.cs/cs_docs.db`, `.cs/cs_codebase.db`, and prior `research_runs`.
- `cs_research_record`: Persist structured research summary, findings, negative constraints, and sources into `.cs/cs_turns.db`.
- `cs_research_hn`: Query zero-auth Hacker News Algolia API for practitioner discussions.
- `cs_research_local`: Search local workspace `.cs/cs_docs.db`, PDFs, Markdown notes, and BibTeX.
- `cs_research_openalex`: Query OpenAlex works endpoint for citation-ranked literature.
- `cs_research_arxiv`: Query arXiv Atom API and emit structured BibTeX entries.
- `cs_deep_research`: Run local+OpenAlex+arXiv synthesis or zero-dep Gemini Interactions REST API (`use_gemini_api=true`).

## 5. Integration With Other ClearSet Skills

- `cs-planner`: Pulls `cs-research history` / `cs-research show <id>` before writing specs so negative constraints and pinned versions shape tasks.
- `cs-swarm`: `cs-fetch swarm-packet <task_id>` automatically includes compact `research_context` from the latest `research_runs` rows.
- `cs-query`: `cs-fetch turns` surfaces the compact `$1$`-line `deep-research` learning pointer; `cs-research show <id>` loads full constraints and citations on demand.
- `cs-clear` & `cs-resume`: `RESUME HERE.md` keeps only the compact `$1$`-line pointer (`<= 280` chars) so session resumes stay fast and lean.
- `cs-docs`: `cs-research context` searches `.cs/cs_docs.db` automatically before dispatching web workers.
