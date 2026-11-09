---
name: cs-research
description: Discovery-first academic literature engine and Gemini Deep Research agent (deep-research-max-preview-04-2026). Synthesizes local PDFs/notes, OpenAlex citation graphs, and arXiv BibTeX preprints into SQLite blackboard state (cs_turns.db).
---

# ClearSet Deep Research & Academic Literature Skill (cs-research)

Execute discovery-first academic literature retrieval and multi-step research synthesis using ClearSet (`cs-research` CLI and `cs-mcp` tools).

## 1. Dual-Backend Architecture

- **Discovery**: Queries local workspace PDFs (via `pdftotext`), Markdown notes, OpenAlex REST API (`abstract_inverted_index` reconstruction and citation counts), and arXiv Atom XML API (structured metadata and BibTeX generation) with zero third-party Python dependencies.
- **Autonomous**: Invokes Google Gen AI SDK Interactions API (`deep-research-max-preview-04-2026` or `deep-research-preview-04-2026`) in background polling mode when `GEMINI_API_KEY` is configured, supporting collaborative pre-planning before full synthesis.
- **Blackboard**: Logs all synthesized literature findings directly into `.cs/cs_turns.db` (`learnings_concerns` table with `category='deep-research'`) so parallel `/cs-swarm` workers can retrieve verified citations without re-running web queries.

## 2. CLI Commands

```bash
# Combined discovery-first synthesis (local corpus + OpenAlex + arXiv) logged to cs_turns.db
cs-research deep "2D CNN adversarial facial cloaking Edge TPU" --limit 5 --workspace .

# Write cited Markdown report with BibTeX block to file
cs-research deep "quantization-aware training int8 adversarial transferability" --output docs/lit_review.md

# Query individual academic sources as structured JSON
cs-research arxiv "adversarial patch quantization" --limit 5
cs-research openalex "mobile NPU neural network quantization" --limit 5
cs-research local "AHardwareBuffer" --workspace ~/D/media/courses/thesis

# Run Google Gemini Deep Research Interactions API (requires GEMINI_API_KEY)
cs-research gemini-api "Compare int8 PTQ vs QAT degradation on depthwise separable 2D CNN generators" --plan-first
```

## 3. MCP Tools (cs-mcp)

- **cs_research_local**: Scans workspace `papers/`, Markdown notes, and PDF headers/pages for matching keywords.
- **cs_research_openalex**: Queries OpenAlex works endpoint for citation-ranked papers, DOIs, and reconstructed abstracts.
- **cs_research_arxiv**: Queries arXiv Atom API and returns structured preprints with ready-to-cite BibTeX entries.
- **cs_deep_research**: Runs end-to-end multi-source synthesis (`use_gemini_api=false` for local+OpenAlex+arXiv, or `use_gemini_api=true` for `deep-research-max-preview-04-2026`) and records a `LEARNING` row in `cs_turns.db`.

## 4. Swarm Divergent Research Protocol

1. Dispatch a `divergent_research` swarm run via `cs swarm-dispatch --topology divergent_research`.
2. Assign Worker $1$ to local corpus and PDF extraction (`cs-research local`), Worker $2$ to citation-weighted OpenAlex discovery (`cs-research openalex`), and Worker $3$ to recent arXiv preprints (`cs-research arxiv`).
3. Post structured citation packets to the swarm bus (`cs swarm-post-msg --type CONTRACT`) and persist the merged synthesis via `cs-research deep --output`.
