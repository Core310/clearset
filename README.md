# ClearSet (`cs`)

Lightweight CLI and Python package for AI coding agents to index codebases into SQLite and maintain execution state across context resets.

---

## Overview

AI agents working in large repositories burn context tokens reading entire files and lose continuity when clearing context windows. ClearSet offloads codebase structure and session state into local SQLite databases:

1. **Token-Budgeted Retrieval**: Read function signatures, class outlines, or specific line ranges instead of loading full source files.
2. **Persistent Turn Ledger (`cs_turns.db`)**: Every command, code change, architectural decision, and test result is recorded locally.
3. **Context Resumption (`RESUME HERE.md`)**: Agents can run `/clear` at any time; `cs resume` rehydrates the active milestone, phase, task, and pending issues from disk.
4. **Subagent Task Blackboard**: Subagents claim tasks from SQLite. Each agent runs its verification gate locally and reports back with exit codes, avoiding transcript bloat.

ClearSet has **zero third-party dependencies** and runs on Python standard library modules (`sqlite3`, `ast`, `subprocess`, `argparse`, `pathlib`).

---

## Architecture

```
                       +-------------------------+
                       |     AI Coding Agent     |
                       | (AGY / Hermes / Claude) |
                       +------------+------------+
                                    | CLI / MCP / Python
                                    v
       +--------------------------------------------------------+
       |                    ClearSet Core (`cs`)                |
       +-------+--------------------+-------------------+-------+
               |                    |                   |
               v                    v                   v
    +----------------------+ +---------------+ +----------------------+
    |  .cs/cs_codebase.db  | | RESUME HERE.md| |   .cs/cs_turns.db    |
    |  - AST Symbols       | | - Active M/P/T| | - Turn Actions Log   |
    |  - Call Graph / Deps | | - Next Todo   | | - Architectural Decs |
    |  - Full-Text Search  | | - Checkpoint  | | - Swarm Task Ledger  |
    +----------------------+ +---------------+ +----------------------+
```

---

## Installation

Clone the repository and run the local installer:

```bash
git clone https://github.com/Core310/clearset.git ~/.local/share/clearset
~/.local/share/clearset/install.sh
```

This installs eleven CLI wrappers into `~/.local/bin/`:
- `cs` — Core lifecycle engine (init, map, query, plan, swarm, checkpoint, clear, resume, style)
- `cs-fetch` — Token-budgeted code, symbol, and outline retriever
- `cs-sync` — Git-diff AST auto-synchronizer
- `cs-gate` — Deterministic test runner, failure tracking, and fast git auto-rollback
- `cs-cleanup` — AST dead symbol scanner, bloat sentinel with target extraction, and ruff styler
- `cs-hook` — Post-edit syntax validator (Python, JSON, YAML, Bash) and AST auto-sync hook
- `cs-audit` — Code quality grader and Jupyter notebook execution & numerical alignment gate
- `cs-stagger` — Proof-of-work human commit timeline engine
- `cs-research` — Discovery-first academic literature engine and Gemini Deep Research agent
- `cs-style` — Cross-workspace writing style memory (`~/.cs/style_memory.db`)
- `cs-mcp` — Model Context Protocol (MCP) JSON-RPC stdio server

Legacy symlinks (`cta`, `cta-fetch`, `cta-gate`, `cta-cleanup`, `cta-hook`, `cta-audit`, `cta-stagger`, `cta-research`, `cta-style`) are also created for backward compatibility.

---

## Command Line Reference

### 1. Workspace Initialization
In any repository root:

```bash
cs init
```
Parses the repository with Python's AST parser, writes symbols into `.cs/cs_codebase.db`, and generates `cs_codebase_index.yml`. Add `--json` for machine-readable output.

### 2. Token-Budgeted Fetch (`cs-fetch`)
Retrieve specific code snippets without dumping entire files into the prompt:

```bash
# Get exact signature, line range, and docstring
cs-fetch symbol authenticate_user

# Get file outline (classes and functions with line numbers)
cs-fetch outline src/auth/service.py

# Read a specific slice of lines
cs-fetch slice src/auth/service.py 45 60

# Search symbols and docstrings via SQLite FTS
cs-fetch context "jwt validation"
```
Pass `--json` to any fetch command to get structured JSON payloads.

### 3. State Synchronization (`cs-sync`)
Keeps `.cs/cs_codebase.db` synchronized after code changes:

```bash
cs-sync --json
```
Uses `git diff` against the last mapped commit to re-parse only modified files, prune deleted symbols, and update index files.

### 4. Verification Gate & Auto-Rollback (`cs-gate`)
Runs compiler, linter, or test commands, captures return codes, and records the run in `cs_turns.db`:

```bash
# Standard verification gate
cs-gate "pytest tests/" --milestone "M001" --phase "01" --task "1.1"

# Verification gate with fast auto-rollback on 2 consecutive failures
cs-gate "pytest tests/" --auto-rollback --max-failures 2
```
When consecutive failures hit the threshold, `cs-gate` safely backs up the uncommitted diff to `.cs/rollback_backups/` and rolls back dirty changes via `git checkout -- .` to prevent prompt and patch spiraling.

### 5. Bloat Sentinel & Refactoring Extraction (`cs-cleanup`)
Flags bloated files (>500 lines) and extracts top refactoring candidates using Python AST:

```bash
# Scan and identify candidate classes/functions for extraction
cs-cleanup bloat --max-lines 500

# Enforce bloat as a deterministic gate (exit code 1 if bloat found)
cs-cleanup scan --fail-on-bloat
```

### 6. Post-Edit Syntax Hook (`cs-hook`)
Validates syntax immediately after file modifications (Python AST, JSON, YAML, Bash) and automatically syncs the codebase AST index:

```bash
cs-hook src/server.py --json
```

### 7. Code Quality & Notebook Audit (`cs-audit`)
Adversarial code auditor inspecting syntax, dead symbols, nesting depth, and Jupyter notebook cell execution & numerical alignment:

```bash
# Code quality audit
cs audit src/engine.py --verify

# Notebook execution hygiene and numerical alignment audit
cs audit assignments/Project_2.ipynb --verify
```

### 8. Checkpoint, Clear & Resume
Before clearing the context window:

```bash
# Atomic single-shot clear (syncs diffs, checkpoints state, emits RESUME HERE.md)
cs clear --next "Implement token refresh route"

# Or manual checkpoint
cs checkpoint --milestone "M001" --phase "01" --task "1.2" --next "Implement token refresh route"
```

After clearing context (`/clear`):

```bash
cs resume
```
Restores the active milestone, phase, task, recent actions, and open issues in milliseconds.

### 9. Incremental Writing Style Memory (`cs-style`)
Learns domain-scoped writing preferences, accepted samples, and revision diffs across projects in `~/.cs/style_memory.db`:

```bash
# Load active rules, targets, and excerpts for the current workspace domain
cs style prompt

# Record a preference (promotes from candidate to active after >= 2 confirmations, or with --pin)
cs style learn --rule "Keep section headers concise (2-3 words max)" --category formatting

# Learn from finalized human-edited files or before/after revision pairs
cs style accept submission.md --before initial_draft.md
cs style diff initial_draft.md submission.md

# Inspect lifecycle events (created, promoted, superseded, archived)
cs style history --limit 20
```

---

## Python API

ClearSet can be imported directly in Python scripts:

```python
import clearset as cs

workspace = cs.find_workspace(Path.cwd())

# Fetch code slices and symbols
symbols = cs.fetch_symbol_data(workspace, "handle_request")
outline = cs.fetch_outline_data(workspace, "src/server.py")

# Synchronize database after edits
stats = cs.sync_codebase_state(workspace)

# Run verification gate
gate_res = cs.run_verification_gate(
    workspace=workspace,
    command_str="pytest tests/",
    milestone="M001",
    phase="01",
    task="1.1",
)
```

---

## Model Context Protocol (MCP)

ClearSet includes a stdio MCP server (`cs-mcp`) exposing tools for agents running in Cursor, Claude Desktop, or Windsurf.

Example `mcpServers` configuration:

```json
{
  "mcpServers": {
    "clearset": {
      "command": "cs-mcp",
      "args": []
    }
  }
}
```

Exposed MCP tools (`35` tools):
- `cs_fetch_symbol` — Retrieve exact function or class signatures
- `cs_fetch_outline` — Retrieve high-level file outline
- `cs_fetch_slice` — Read an exact line range from a target file
- `cs_fetch_context` — Full-text and tag search over codebase
- `cs_fetch_callers` — Trace callers and dependencies
- `cs_fetch_turns` — Retrieve recent session actions and open concerns
- `cs_sync_codebase` — Run incremental git diff AST synchronization
- `cs_run_gate` — Execute deterministic test/lint gate
- `cs_checkpoint` — Write persistent checkpoint to `RESUME HERE.md` and `cs_turns.db`
- `cs_resume` — Restore active execution state in milliseconds
- `cs_log_turn` — Record an execution, refactor, or fix action to `cs_turns.db`
- `cs_research_arxiv` — Search arXiv Atom API and generate BibTeX entries
- `cs_research_openalex` — Query OpenAlex citation-ranked works and reconstruct inverted abstracts
- `cs_research_hn` — Query zero-auth Hacker News Algolia API for practitioner discussions
- `cs_research_local` — Scan local workspace `.cs/cs_docs.db`, PDFs (`pdftotext`), Markdown notes, and BibTeX files
- `cs_research_context` — Collect pre-research workspace snapshot across docs, codebase AST, and prior research runs
- `cs_research_record` — Persist ephemeral Deep Research summaries, constraints, and sources into `.cs/cs_turns.db`
- `cs_research_board_start`, `cs_research_board_post`, `cs_research_board_read`, `cs_research_board_list`, `cs_research_board_finalize` — Cross-session SQLite research debate board tools with `--project` routing and cross-tmux discovery
- `cs_deep_research` — Run local+OpenAlex+arXiv synthesis or zero-dep Gemini Interactions REST Deep Research (`deep-research-preview-04-2026` / `deep-research-max-preview-04-2026`)
- `cs_style_learn` — Record an explicit writing style preference into global ClearSet style memory (`~/.cs/style_memory.db`)
- `cs_style_prompt` — Retrieve domain-scoped learned rules, stylometric targets, and accepted excerpts
- `cs_style_accept` — Learn style signals and revision rules from an accepted file or before/after diff
- `cs_hub_resume`, `cs_hub_search`, `cs_hub_thread`, `cs_hub_keep`, `cs_hub_project` — Cross-workspace global context hub tools
- `cs_docs_index`, `cs_docs_search`, `cs_docs_read`, `cs_docs_status` — Per-workspace document FTS5/hybrid retrieval tools

Machine-readable JSON schema is available in [`clearset.manifest.json`](clearset.manifest.json), and the full operational manual is located in [`docs/GEMINI_SKILLS_BOOKLET.md`](docs/GEMINI_SKILLS_BOOKLET.md).

---

## Multi-Agent Blackboard Coordination (`cs-swarm`)

For multi-agent workflows, ClearSet uses a central SQLite blackboard to prevent transcript bloat:

```bash
# 1. Enqueue tasks into SQLite
cs swarm-dispatch \
  --milestone "M001" --phase "02" --topology "scatter_gather" \
  --tasks-json '[
    {"task_id": "t-1", "title": "Add Auth API", "role": "coder", "target_files": ["api/auth.py"], "verification_cmd": "pytest tests/test_auth.py"},
    {"task_id": "t-2", "title": "Add CLI Wrapper", "role": "coder", "target_files": ["cli/main.py"], "verification_cmd": "python3 cli/main.py --help"}
  ]'

# 2. Worker claims task
cs swarm-claim --worker-id "worker-1"

# 3. Worker fetches targeted context packet (<300 tokens)
cs-fetch swarm-packet "t-1"

# 4. Worker reports exit code
cs swarm-report --task-id "t-1" --status "PASSED" --exit-code 0
```

---

## ClearSet Skills

The repository includes 18 agent skills:

| Skill | Role | Key Command |
| :--- | :--- | :--- |
| **`cs-init`** | Workspace & database initializer | `cs init --json` |
| **`cs-sync`** | Deterministic git-diff AST auto-synchronizer | `cs-sync --json` |
| **`cs-gate`** | Deterministic test runner with auto-rollback | `cs-gate "pytest tests/" --auto-rollback` |
| **`cs-mapper`** | Incremental AST symbol extraction & relationship grapher | `cs map --incremental` |
| **`cs-query`** | Token-budgeted SQLite RAG & call-graph retriever | `cs-fetch symbol`, `outline`, `slice` |
| **`cs-planner`** | Spec-driven hierarchy engine (Milestones -> Phases -> Tasks) | `cs log-learning --kind decision` |
| **`cs-executor`** | Task execution with test gates and turn logging | `cs log-action --status SUCCESS` |
| **`cs-clear`** | State checkpointing and context reset generator | `cs clear` |
| **`cs-resume`** | Instant session restoration after `/clear` | `cs resume` |
| **`cs-swarm`** | Blackboard-gated multi-agent coordinator | `cs swarm-dispatch`, `cs swarm-claim` |
| **`cs-cleanup`** | AST dead symbol scanner & bloat refactor extractor | `cs-cleanup scan`, `bloat` |
| **`cs-hook`** | Post-edit syntax linter & automatic AST index synchronizer | `cs-hook <file>` |
| **`cs-audit`** | Deterministic code quality grader & AI stylometric gate | `cs audit <file> --verify` |
| **`cs-notebook`**| Jupyter notebook execution & numerical alignment gate | `cs audit <notebook.ipynb> --verify` |
| **`cs-stagger`** | Proof-of-work human commit timeline engine | `cs-stagger --plan` |
| **`cs-research`** | Multi-wave Deep Research, cross-session SQLite debate board (`cs-research board`), HN/arXiv/OpenAlex & Gemini Interactions REST | `cs-research board list --all`, `cs-research context`, `cs-research history` |
| **`cs-litert`** | Google AI Edge LiteRT conversion, quantization & Edge TPU NPU gate | `cs-gate "python3 scripts/verify_litert_int8.py"` |
| **`cs-style`** | Global cross-workspace writing style memory & diff learner | `cs style prompt`, `cs style learn` |

---

## Testing

Run the full unit test suite ($55$ tests across core engine, worktrees, rollback gates, docs/vectors, continuity, deep research, cross-session debate boards, and style memory) with Python standard library `unittest`:

```bash
python3 -m unittest discover -s tests -v
```

---

## License

MIT License. See [LICENSE](LICENSE) for details.
