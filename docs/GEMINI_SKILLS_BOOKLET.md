# Gemini Skill Booklet: Comprehensive Operational Manual

## 1. Architectural Architecture and Framework Hierarchy

The agent environment is structured into decoupled operational layers to ensure token economy, execution determinism, and persistent continuity across context resets.

```mermaid
flowchart TD
    User["Developer Prompt / Ingress"] --> Antigravity["Antigravity / Gemini CLI Runtime"]
    Antigravity --> Dispatcher{"Task Domain Dispatcher"}
    
    Dispatcher -->|"Software Engineering"| ClearSet["ClearSet Substrate (cs)"]
    Dispatcher -->|"Coursework & Defense"| CTA["CTA Academic Overlay (cta)"]
    Dispatcher -->|"Lifecycle Planning"| GSD["GSD Framework (gsd-*)"]
    Dispatcher -->|"Audits & Health"| Sentinels["Domain Sentinels & Subagents"]

    ClearSet --> CSDB[(".cs/cs_codebase.db (AST Index)")]
    ClearSet --> CSTurns[(".cs/cs_turns.db (Turn & Swarm Ledger)")]
    ClearSet --> CSResume["RESUME HERE.md (Session Continuity)"]

    CTA --> CanvasAPI["Canvas REST API (OAuth)"]
    CTA --> Stylometric["AI Defense & Alignment Gates"]

    GSD --> PlanningDir[(".planning/ (Roadmaps, State, Specs)")]
```

---

## 2. ClearSet Core Engineering Skills (19 Skills)

ClearSet is the domain-agnostic software engineering substrate. It offloads repository AST indexing, turn tracking, and deterministic gates to local SQLite databases.

### cs-init
- **Role**: Workspace and database initializer.
- **Purpose**: Creates `.cs/` workspace directories, initializes `cs_turns.db` and `cs_codebase.db`, parses repository files via Python AST, and generates `cs_codebase_index.yml`.
- **CLI**: `cs init [--json]`
- **Inputs**: None or `--workspace <path>`
- **Gate**: SQLite tables created and AST indexing populated.
- **Example**: `cs init --json`

### cs-sync
- **Role**: Incremental AST auto-synchronizer.
- **Purpose**: Detects working directory edits via incremental git diffs, updates modified file symbols in SQLite, prunes deleted symbols, and refreshes YAML guides in milliseconds.
- **CLI**: `cs-sync [--json]`
- **Inputs**: `--workspace <path>`, `--json`
- **Gate**: Working directory git blob hashes match `file_hashes` table in `cs_codebase.db`.
- **Example**: `cs-sync`

### cs-gate
- **Role**: Deterministic test runner with failure tracking and auto-rollback.
- **Purpose**: Executes compilation, linting, or unit test suites via isolated subprocess, captures return codes, and records immutable audit records to `cs_turns.db`. Features automated git rollback with diff backups on consecutive failures.
- **CLI**: `cs-gate <command> [--auto-rollback] [--max-failures N] [--milestone M] [--phase P] [--task T]`
- **Inputs**: Command string, optional rollback flags, milestone/phase/task identifiers.
- **Gate**: Return code $0$ from test command.
- **Example**: `cs-gate "python3 -m unittest discover -s tests" --auto-rollback --max-failures 2`

### cs-hook
- **Role**: Post-edit syntax linter and automatic AST indexer.
- **Purpose**: Intercepts file writes to deterministically validate syntax (Python AST, JSON, YAML, Bash) and synchronizes codebase state before test runners are invoked.
- **CLI**: `cs-hook <file> [--no-sync] [--json]`
- **Inputs**: Target file path via argument or stdin JSON payload from Antigravity lifecycle hooks.
- **Gate**: Syntax parser reports $0$ errors.
- **Example**: `cs-hook src/engine.py`

### cs-cleanup
- **Role**: AST bloat sentinel, dead symbol scanner, and ruff styler.
- **Purpose**: Grug-principled codebase hygiene. Identifies files exceeding $500$ lines, extracts top candidate classes/functions for modular decomposition, scans for uncalled AST symbols, and applies deterministic formatting via ruff.
- **CLI**: `cs-cleanup {scan|bloat|apply|style} [--max-lines 500] [--fail-on-bloat]`
- **Inputs**: Action subcommand, line thresholds, selective apply keys (`C,D`).
- **Gate**: Zero syntax errors; all files under line threshold when `--fail-on-bloat` is set.
- **Example**: `cs-cleanup bloat --max-lines 500`

### cs-audit
- **Role**: Deterministic code quality grader and AI stylometric defense auditor.
- **Purpose**: Inspects source files for syntax validity, AST bloat (>500 lines), dead symbols, cyclomatic depth, and bare exception handling. For documents, audits burstiness and perplexity heuristics against synthetic text.
- **CLI**: `cs audit <target> [--verify] [--json] [--no-db]`
- **Inputs**: Target file path.
- **Gate**: Composite code score $\ge 70/100$; AI risk $< 60\%$ for prose deliverables.
- **Example**: `cs audit src/server.py --verify`

### cs-notebook
- **Role**: Jupyter notebook lifecycle auditor and numerical alignment gate.
- **Purpose**: Validates sequential cell execution counts, absence of error tracebacks, and exact character-for-character numerical alignment between code cell outputs and markdown explanation text.
- **CLI**: `cs audit <notebook.ipynb> [--verify] [--json]`
- **Inputs**: `.ipynb` file path.
- **Gate**: Zero runtime errors, $100\%$ numerical citation match rate, AI risk $< 60\%$.
- **Example**: `cs audit assignments/Project_2.ipynb --verify`

### cs-query
- **Role**: Token-budgeted SQLite RAG and call graph retriever.
- **Purpose**: Retrieves targeted function signatures, class outlines, and call graphs without dumping entire source files into context.
- **CLI**: `cs-fetch {symbol|outline|slice|callers|context} <args> [--json]`
- **Inputs**: Target symbol, file path, line range, or search string.
- **Gate**: Structured JSON or plaintext slice emitted from local SQLite index.
- **Example**: `cs-fetch outline src/engine.py`

### cs-planner
- **Role**: Spec-driven hierarchical planning engine.
- **Purpose**: Deconstructs projects into Milestones, Phases, and Tasks. Records architectural decisions and open issues into `cs_turns.db`.
- **CLI**: `cs log-learning --kind {decision|learning|issue} --category <cat> --title <title> --details <text>`
- **Inputs**: Typed learning metadata and structured plans.
- **Gate**: Checkpoint state logged to database.
- **Example**: `cs log-learning --kind decision --category architecture --title "SQLite State" --details "Use SQLite blackboard"`

### cs-executor
- **Role**: Spec-driven task execution agent.
- **Purpose**: Executes designated plan tasks, verifies changes against deterministic gates, records turn logs to `cs_turns.db`, and records touched files.
- **CLI**: `cs log-action --type {EXECUTION|VERIFICATION|CHECKPOINT} --desc <desc> --status {SUCCESS|FAILED}`
- **Inputs**: Execution metadata, target files, exit statuses.
- **Gate**: Verified exit code $0$ on task validation command.
- **Example**: `cs log-action --type EXECUTION --desc "Implemented auth middleware" --status SUCCESS --files src/auth.py`

### cs-clear
- **Role**: Atomic context reset generator and state checkpointer.
- **Purpose**: Synchronizes incremental diffs, updates `cs_codebase.db`, commits session state to `cs_turns.db`, writes `RESUME HERE.md`, and prepares context to be cleared safely via `/clear`.
- **CLI**: `cs clear [--next <todo>] [--milestone M] [--phase P] [--task T]`
- **Inputs**: Next immediate task description.
- **Gate**: `RESUME HERE.md` and `.continue-here` written to disk with non-empty execution pointers.
- **Example**: `cs clear --next "Implement token refresh endpoint"`

### cs-resume
- **Role**: Fast session restoration agent.
- **Purpose**: Rehydrates project context immediately upon a fresh session or after `/clear` by reading `RESUME HERE.md` and querying `cs_turns.db` without reading full repository files.
- **CLI**: `cs resume [--json]`
- **Inputs**: None or `--workspace <path>`.
- **Gate**: Active milestone, phase, sub-phase, and next action displayed to user.
- **Example**: `cs resume`

### cs-swarm
- **Role**: Blackboard-gated multi-agent swarm coordinator.
- **Purpose**: Coordinates parallel subagent execution using SQLite tables (`swarm_runs`, `swarm_tasks`, `swarm_messages`). Allocates isolated git worktrees, enforces independent test gates, and prevents transcript bloat.
- **CLI**: `cs {swarm-dispatch|swarm-claim|swarm-report|swarm-status|swarm-post-msg}`
- **Inputs**: Task definitions JSON, worker identifier, completion exit codes.
- **Gate**: All claimed tasks report status `PASSED` with exit code $0$.
- **Example**: `cs swarm-status`

### cs-mapper
- **Role**: Codebase RAG scanner and dependency grapher.
- **Purpose**: Traverses the file tree, parses AST symbols, builds cross-file call graphs, and populates `cs_codebase.db` and `cs_directory_structure.yml`.
- **CLI**: `cs map [--incremental]`
- **Inputs**: Optional `--incremental` flag for git diff updates.
- **Gate**: Database symbols table synchronized with current repository commit.
- **Example**: `cs map --incremental`

### cs-stagger
- **Role**: Proof-of-work human commit timeline engine.
- **Purpose**: Formats git commit histories with natural human daytime cadence (11:00 AM - 11:00 PM), distributed commit intervals, and verified author/committer timestamps.
- **CLI**: `cs-stagger [--plan|--execute] [--days N] [--author <name>]`
- **Inputs**: Target commit range, date bounds, author strings.
- **Gate**: Git commit tree verified with monotonically increasing timestamps.
- **Example**: `cs-stagger --plan --days 3`

### canvas-submit
- **Role**: Unified Canvas assignment submission engine and gatekeeper.
- **Purpose**: Validates deliverable files against code/notebook audit gates and numerical consistency checks before executing the three-step Canvas REST API file upload handshake.
- **CLI**: `canvas-submit {submit|inspect|list} <file> [--course-id C] [--assignment-id A]`
- **Inputs**: Deliverable file, Canvas Course ID, Assignment ID.
- **Gate**: Pre-submission gate passes with composite score $\ge 70/100$, followed by HTTP $200$ confirmation receipt.
- **Example**: `canvas-submit submit assignments/Project_2.ipynb --course-id 492323 --assignment-id 3738237`

### cs-research
- **Role**: Discovery-first academic literature engine and Gemini Deep Research agent.
- **Purpose**: Queries local workspace PDFs (via `pdftotext`), OpenAlex citation graphs, and arXiv Atom XML preprints, or dispatches Google Gen AI SDK `deep-research-max-preview-04-2026` background interactions, logging synthesized findings into `cs_turns.db`.
- **CLI**: `cs-research {deep|arxiv|openalex|local|gemini-api} <query> [--limit N] [--output <file>]`
- **Inputs**: Research query or topic prompt, optional source flags and output path.
- **Gate**: Structured citations, BibTeX entries, and `LEARNING` row persisted in `cs_turns.db`.
- **Example**: `cs-research deep "2D CNN adversarial facial cloaking Edge TPU" --limit 5`

### cs-litert
- **Role**: Google AI Edge LiteRT conversion, quantization, and NPU benchmarking workflow.
- **Purpose**: Guides PyTorch-to-LiteRT (`ai-edge-torch`) static-shape conversion, accuracy-safe `int8` / `fp16` calibration (`ai-edge-quantizer`), Edge TPU single-subgraph operator compliance, and Android `AHardwareBuffer` zero-copy latency profiling.
- **CLI**: Invoked via `/cs-litert` skill playbook and verified via `cs-gate`.
- **Inputs**: PyTorch `nn.Module`, calibration dataset, target `.tflite` / `.litert` artifact.
- **Gate**: $0$ CPU fallback partitions on NPU delegate and Cosine Similarity $\ge 0.99$ post-quantization.
- **Example**: `cs-gate "python3 scripts/verify_litert_int8.py"`

### cs-style
- **Role**: Cross-workspace writing style memory and revision diff learner.
- **Purpose**: Stores domain-scoped writing preferences, accepted excerpts, and rule edit history in `~/.cs/style_memory.db`, promoting recurring rules across sessions and domains while keeping single-document artifacts isolated.
- **CLI**: `cs style {learn|accept|diff|show|prompt|rebuild|forget|history}`
- **Inputs**: Rule strings, finalized `.md`/`.txt`/`.tex`/`.ipynb` deliverables, or `before`/`after` file pairs.
- **Gate**: Rules require $\ge 2$ confirmations or `--pin` before promotion; `cs audit` evaluates learned domain signals and avoided phrases.
- **Example**: `cs style prompt --domain aiethics`

---

## 3. CTA Academic Overlay Skills (18 Aliases)

CTA provides personal academic adaptations, Canvas integrations, and proof-of-work generators mapped directly onto the ClearSet core engine:

| CTA Alias | ClearSet Target | Special Academic Directives |
| :--- | :--- | :--- |
| `cta-init` | `cs-init` | Sets up academic course folders and homework scaffolds |
| `cta-sync` | `cs-sync` | Syncs LaTeX, Python, and Jupyter notebook symbols |
| `cta-gate` | `cs-gate` | Evaluates grading rubrics and autograder scripts |
| `cta-audit` | `cs-audit` | Enforces stylometric human fingerprint and banned word checks |
| `cta-notebook` | `cs-notebook` | Enforces 100% numerical alignment between markdown and code |
| `cta-submit` | `canvas-submit` | Pre-submission verification and Canvas file upload |
| `cta-cleanup` | `cs-cleanup` | Strips LaTeX auxiliary files, cache clutter, and bloated scripts |
| `cta-clear` | `cs-clear` | Checkpoints homework state and active assignment prompts |
| `cta-resume` | `cs-resume` | Rehydrates assignment rubric, current problem, and next todo |
| `cta-planner` | `cs-planner` | Breaks homework sets into question-by-question phases |
| `cta-executor` | `cs-executor` | Solves problems adhering to course lecture reduction rules |
| `cta-query` | `cs-query` | Retrieves formulas, theorem definitions, and lecture notes |
| `cta-mapper` | `cs-mapper` | Maps course lecture note directories and textbook references |
| `cta-stagger` | `cs-stagger` | Staggers homework problem commits across realistic study hours |
| `cta-swarm` | `cs-swarm` | Coordinates parallel problem-solving subagents on homework sets |
| `cta-research` | `cs-research` | Synthesizes thesis/coursework literature from local PDFs, OpenAlex, and arXiv |
| `cta-litert` | `cs-litert` | Enforces thesis Track A on-device 2D CNN LiteRT and Edge TPU invariants |
| `cta-style` | `cs-style` | Loads and updates domain-scoped student writing style in `~/.cs/style_memory.db` |

---

## 4. Get Shit Done (GSD) Framework Skills (18 Skills)

GSD provides structured, phase-oriented software development workflows. It enforces a strict research-first, plan-checked, test-verified execution progression.

### Phase Research and Architecture
- **gsd-project-researcher**: Investigates ecosystem libraries, tools, and technical constraints before roadmap definition. Produces `.planning/research/` artifacts.
- **gsd-research-synthesizer**: Synthesizes findings from parallel research subagents into unified architecture summaries (`SUMMARY.md`).
- **gsd-roadmapper**: Breaks complex projects into milestone roadmaps with strict requirement coverage, dependencies, and phase success criteria.
- **gsd-phase-researcher**: Conducts deep technical spikes for an individual phase, producing `RESEARCH.md` consumed by planning agents.
- **gsd-assumptions-analyzer**: Surfaces implicit codebase assumptions and technical risks before planning code changes.
- **gsd-advisor-researcher**: Analyzes gray-area technical decisions and outputs comparison tables with trade-off rationale.

### Planning and Verification
- **gsd-planner**: Creates executable phase plans (`PLAN.md`) featuring task breakdowns, dependency graphs, and goal-backward validation criteria.
- **gsd-plan-checker**: Audits phase plans prior to execution to verify that completing the tasks guarantees phase goal achievement.
- **gsd-codebase-mapper**: Explores repository architecture and produces structured analysis artifacts for technical domains.

### Execution and Quality Assurance
- **gsd-executor**: Executes phase plans with atomic commits, deviation monitoring, test-gate verification, and state checkpointing.
- **gsd-verifier**: Conducts goal-backward post-execution analysis to verify the codebase delivers what the phase promised (`VERIFICATION.md`).
- **gsd-integration-checker**: Validates cross-phase workflows and verifies end-to-end user paths.
- **gsd-nyquist-auditor**: Identifies test coverage gaps and generates synthetic test cases to enforce stability invariants.
- **gsd-debugger**: Conducts scientific root-cause investigations on test failures and manages debug checkpoints.

### Frontend and Interface Review
- **gsd-ui-researcher**: Creates `UI-SPEC.md` design contracts covering token palettes, typography, spacing, and interaction states.
- **gsd-ui-checker**: Audits UI specifications against design system contracts and quality dimensions.
- **gsd-ui-auditor**: Performs retroactive visual audits on implemented frontend code, producing scored reviews (`UI-REVIEW.md`).
- **gsd-user-profiler**: Analyzes session interactions across behavioral dimensions to calibrate collaboration style.

---

## 5. Domain Sentinels and Specialized Agents (6 Skills & Agents)

- **codebase-to-course**: Translates production repositories and engineering codebases into academic deliverables, capstone reports, and Canvas submissions adhering to student writing DNA.
- **cleanup**: Standard maintenance agent for purging dead code, removing temporary scratch files, and organizing directories.
- **syntax-auditor**: Specialized online auditor verifying code syntax, parameter usage, and library APIs against official web documentation.
- **security-auditor**: Autonomous host, container, and infrastructure security scanner auditing Docker, Vaultwarden, and Linux configurations.
- **dbms_grader**: Strict academic grader and TA for CS/DSAI-4513 Database Management (Dr. Le Gruenwald). Audits reduction rules, relational calculus, SQL queries, and homework rubrics.
- **gptzero_auditor**: Adversarial writing detector that audits coursework against AI detection heuristics (burstiness, perplexity variance, banned discourse markers) and refines text to authentic student voice.

---

## 6. Global Behavioral Directives and Operational Rules

- **Deterministic Gates**: Verbal self-reports are disallowed. Code changes require empirical verification via test runners (`cs-gate`) with exit code $0$.
- **Fast Rollback**: When test gates fail twice consecutively, agents revert uncommitted working changes via git to prevent patch spiraling, after preserving diffs to `.cs/rollback_backups/`.
- **Modularity Sentinel**: Files exceeding $500$ lines must be flagged by `cs-cleanup bloat` and refactored into modular components.
- **Anti-Glaze Directive**: Sycophancy, flattery, and conversational filler are rejected. User prompts are treated as hypotheses to stress-test.
- **Calibrated Epistemic Scale**: Distinguish explicitly between empirically verified solutions (exit code $0$) and unexecuted theoretical solutions.
- **Context Resumption Protocol**: State is preserved across context resets using `cs clear` and restored instantly using `cs resume`.
