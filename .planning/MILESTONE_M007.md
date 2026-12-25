# Milestone M007: ClearSet Deep Research Workflow & Zero-Dep Gemini Interactions Engine

## Goal
Deliver a Gemini-web-style Deep Research mode tightly integrated with ClearSet: autonomous multi-wave research via Antigravity `run_workflow` (web, Reddit, HN Algolia, official docs, arXiv, OpenAlex, and local `.cs/cs_docs.db` / `.cs/cs_codebase.db`) plus an up-to-date zero-dependency Gemini Interactions REST client (`deep-research-preview-04-2026` / `deep-research-max-preview-04-2026`), keeping outputs ephemeral in chat while persisting compact structured runs and negative constraints in `.cs/cs_turns.db` for `cs-planner`, `cs-swarm`, `cs-query`, and `cs-resume`.

## Viability Research Findings Folded Into Architecture
- Gemini Interactions API (June 8, 2026 migration): legacy `outputs[]` was removed; parse `steps[]` (`model_output` -> `content[]` text + `annotations[]` citations), use `agent_config` (`type="deep-research"`, `collaborative_planning`), drop shut-down `deep-research-pro-preview-12-2025`, and call `POST /v1beta/interactions/{id}/cancel` on client wall-clock timeout.
- Multi-agent research guardrails: parallel concurrency restricted strictly to read-only discovery; effort-scaled planning (`2`-`6` disjoint tracks); asymmetric model tiering (`flash` workers + `inherit` lead); calibrated `with_budget` token/time caps accounting for `cache_read_tokens`; URL deduplication and Wave 2 verification; single unified writer pass.
- Research-to-swarm handoff: preserve pinned versions and negative constraints ("why not X") inside `.cs/cs_turns.db` (`research_runs` table) and inject compact `research_context` into `cs-fetch swarm-packet`, while keeping `learnings_concerns` to a compact 1-line pointer so `RESUME HERE.md` never bloats.
- Zero-auth engineering sources: add Hacker News Algolia (`cs-research hn`) alongside arXiv, OpenAlex, and local docs; query Reddit strictly via `search_web` (`site:reddit.com`) rather than scraping blocked `.json` endpoints.

## Phases & Todos

### Phase 1: Zero-Dep Gemini Interactions REST & Research Store
- `clearset/gemini_research.py`: pure-`urllib` `/v1beta/interactions` client (`POST`, `GET` poll, `POST .../cancel`, `steps[]` + citation extraction, `collaborative_planning`, `previous_interaction_id`, optional DB logging and `--output`).
- `clearset/research_store.py`: `research_runs` table inside `.cs/cs_turns.db`, `record_research_run` (with 1-line `learnings_concerns` sync), `list_research_runs`, `get_research_run`, `get_swarm_research_context`, `gather_research_context`, and `search_hn` (HN Algolia).
- `clearset/research.py`, `clearset/fetch.py`, `clearset/mcp.py`, `clearset/__init__.py`: CLI subcommands (`hn`, `context`, `record`, `history`, `show`, updated `gemini-api`), `swarm-packet` research inheritance, and MCP tools (`cs_research_hn`, `cs_research_context`, `cs_research_record`, updated `cs_deep_research`).

### Phase 2: Native Multi-Wave Workflow & Cross-Skill Integration
- `skills/cs-research/deep_research_workflow.py`: reusable Antigravity `run_workflow` script (ClearSet context -> effort-scaled plan -> fault-tolerant Wave 1 parallel discovery -> Wave 2 gap verification -> unified writer synthesis -> `cs-research record` persistence).
- `skills/cs-research/SKILL.md`, `skills/cs-planner/SKILL.md`, `skills/cs-swarm/SKILL.md`, `skills/cs-query/SKILL.md`: end-to-end `Research -> Plan -> Discuss -> Swarm` workflow and cross-skill wiring.

### Phase 3: Verification, Sync & Release
- `tests/test_research.py`: unit tests covering REST polling, `steps[]` + annotations parsing, collaborative planning, timeout cancellation, `research_runs` + `swarm-packet` inheritance, `RESUME HERE.md` compactness, HN Algolia, new MCP tools, and top-level-await syntax validation of `deep_research_workflow.py`.
- Gates: `cs-gate` (`unittest`), `cs-audit` (`>= 95/100`), `ruff`, `./install.sh`, `cs-sync`, checkpoint, commit, and push.
