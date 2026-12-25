"""
ClearSet Native Multi-Wave Deep Research Workflow (for Antigravity run_workflow).

Executes autonomous multi-wave research grounded in ClearSet workspace state:
1) Gather local ClearSet context (cs_docs.db, cs_codebase.db, prior cs_turns.db runs)
2) Effort-scaled Research Plan (lead model) -> 2..max_tracks disjoint discovery angles
3) Wave 1 Parallel Discovery (fast worker tier, fault-tolerant parallel + with_budget)
4) Wave 2 Gap Analysis & Verification (lead reviewer -> 0..max_wave2 verification workers)
5) Single-Writer Unified Synthesis + compact persistence to .cs/cs_turns.db (no file clutter)

Expected Args dict:
  query (str, required): Research question or engineering topic
  workspace (str, optional): Target workspace path (defaults to primary workspace)
  mode (str, optional): "engineering" (default) | "literature" | "thesis" | "startup" | "general"
  worker_model (str, optional): Model tier for parallel workers (default "flash")
  lead_model (str, optional): Model tier for planner/reviewer/writer (default "inherit")
  max_tracks (int, optional): Max Wave 1 parallel tracks (default 4)
  max_wave2 (int, optional): Max Wave 2 verification workers (default 2)
  max_seconds (int, optional): Wall-clock budget seconds (default 600)
  max_tokens (int, optional): Total token cap incl. cache reads (default 12000000)
  record_to_db (str|bool, optional): "auto" (default: persist only if .cs/ or .cta/ exists) | True | False
"""

import json
import subprocess
from pathlib import Path

query = str(args.get("query") or "").strip()
if not query:
    raise ValueError("Deep Research workflow requires args['query'].")

default_ws = str(WORKSPACES[0]) if WORKSPACES else "."
workspace = str(args.get("workspace") or default_ws)
raw_mode = str(args.get("mode") or "engineering").strip().lower()
mode = "literature" if raw_mode == "thesis" else raw_mode
worker_model = str(args.get("worker_model") or "flash")
lead_model = str(args.get("lead_model") or "inherit")
max_tracks = max(2, min(6, int(args.get("max_tracks", 4))))
max_wave2 = max(0, min(4, int(args.get("max_wave2", 2))))
max_seconds = max(60, int(args.get("max_seconds", 600)))
max_tokens = int(args.get("max_tokens", 12_000_000))

ws_path = Path(workspace).resolve()
has_clearset = (ws_path / ".cs").exists() or (ws_path / ".cta").exists()
raw_record = args.get("record_to_db", "auto")
if isinstance(raw_record, bool):
    record_to_db = raw_record
elif str(raw_record).strip().lower() in {"false", "0", "no", "off"}:
    record_to_db = False
elif str(raw_record).strip().lower() in {"true", "1", "yes", "on"}:
    record_to_db = True
else:
    record_to_db = has_clearset

MODE_GUIDANCE = {
    "engineering": (
        "Include: (a) official docs/primary specs/releases/changelogs, "
        "(b) practitioner feedback via Reddit (site:reddit.com) and Hacker News (cs-research hn), "
        "(c) failure modes/benchmarks/alternatives, and (d) local workspace codebase/docs checks."
    ),
    "literature": (
        "Include: (a) local workspace PDFs/papers/notes via cs-research local / cs docs search, "
        "(b) citation-ranked OpenAlex works (cs-research openalex) and recent arXiv preprints (cs-research arxiv), "
        "(c) official codebases/datasets/benchmarks and reproducibility caveats, and "
        "(d) practitioner/researcher feedback via Reddit/HN/GitHub issues on training or replication feasibility."
    ),
    "startup": (
        "Include: (a) direct & adjacent competitor teardown (features, pricing pages, positioning, funding/traction), "
        "(b) real buyer/user pain points and churn complaints via Reddit (site:reddit.com) and HN (cs-research hn), "
        "(c) distribution/GTM channels, unit economics, and build-vs-buy moat risks, and "
        "(d) regulatory, platform-dependency, or technical bottlenecks that kill similar startups."
    ),
    "general": (
        "Include: (a) primary authoritative sources and current specs/data, "
        "(b) real-world community/practitioner experience via Reddit (site:reddit.com) and HN, and "
        "(c) counterarguments, edge cases, and failure modes."
    ),
}


def _run_cs_research(cmd_args, stdin_payload=None):
    try:
        proc = subprocess.run(
            ["cs-research", "--workspace", workspace] + cmd_args,
            input=json.dumps(stdin_payload) if stdin_payload is not None else None,
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return json.loads(proc.stdout)
        return {"error": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:300]}
    except Exception as exc:
        return {"error": str(exc)}


PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "research_brief": {"type": "string"},
        "effort_tier": {"type": "string", "enum": ["focused", "comparison", "deep"]},
        "tracks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "role": {"type": "string"},
                    "focus": {"type": "string"},
                    "source_strategy": {"type": "string"},
                    "queries": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id", "role", "focus", "source_strategy", "queries"],
            },
        },
    },
    "required": ["research_brief", "effort_tier", "tracks"],
}

WORKER_SCHEMA = {
    "type": "object",
    "properties": {
        "track_id": {"type": "string"},
        "findings": {"type": "array", "items": {"type": "string"}},
        "pinned_facts": {"type": "array", "items": {"type": "string"}},
        "constraints_and_gotchas": {"type": "array", "items": {"type": "string"}},
        "contradictions": {"type": "array", "items": {"type": "string"}},
        "gaps": {"type": "array", "items": {"type": "string"}},
        "sources": {"type": "array", "items": {"type": "string"}},
        "workspace_files": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "track_id",
        "findings",
        "pinned_facts",
        "constraints_and_gotchas",
        "contradictions",
        "gaps",
        "sources",
    ],
}

GAP_SCHEMA = {
    "type": "object",
    "properties": {
        "needs_wave2": {"type": "boolean"},
        "rationale": {"type": "string"},
        "followups": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "role": {"type": "string"},
                    "question": {"type": "string"},
                    "verification_target": {"type": "string"},
                },
                "required": ["id", "role", "question", "verification_target"],
            },
        },
    },
    "required": ["needs_wave2", "rationale", "followups"],
}

SYNTHESIS_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "report_markdown": {"type": "string"},
        "findings": {"type": "array", "items": {"type": "string"}},
        "constraints": {"type": "array", "items": {"type": "string"}},
        "sources": {"type": "array", "items": {"type": "string"}},
        "files": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "report_markdown", "findings", "constraints", "sources", "files"],
}


async def _run_discovery_worker(track):
    prompt = (
        f"READ-ONLY RESEARCH WORKER (do NOT edit or create any files).\n"
        f"Workspace: {workspace}\n"
        f"Overall topic: {query}\n"
        f"Assigned track ({track['id']}): {track['focus']}\n"
        f"Source strategy: {track['source_strategy']}\n"
        f"Seed queries: {json.dumps(track['queries'])}\n\n"
        f"Rules:\n"
        f"1. Use search_web (with date bounds like after:2025-06-01 or 2026 for fast-moving tech, "
        f"and site:reddit.com for Reddit discussions; NEVER scrape old.reddit.com or .json directly).\n"
        f"2. When relevant, run zero-auth CLI lookups via run_command: "
        f"`cs-research --workspace {workspace} hn \"...\"`, `arxiv`, `openalex`, `local`, or `cs-fetch context \"...\"`.\n"
        f"3. Treat Reddit/forum posts as hypotheses; cross-check exact API signatures, flags, and breaking "
        f"changes against official docs, GitHub releases, or registries (PyPI/npm).\n"
        f"4. Compress aggressively: preserve verbatim version numbers, exact error codes, rejected approaches "
        f"('why not X'), contradictions, and concrete source URLs/paths; strip boilerplate.\n"
        f"5. Budget discipline: run at most 4-5 targeted search/read tool calls, then immediately call finish "
        f"with the required JSON schema (do not loop indefinitely)."
    )
    try:
        res = await agent(prompt, schema=WORKER_SCHEMA, role=track["role"][:32], type_name="self", model=worker_model)
        return {"ok": True, "track_id": track["id"], "data": res}
    except BudgetExceeded:
        raise
    except Exception as exc:
        log(f"Wave 1 worker {track['id']} failed: {exc}")
        return {"ok": False, "track_id": track["id"], "error": str(exc)}


async def _run_verify_worker(item):
    prompt = (
        f"READ-ONLY VERIFICATION WORKER (do NOT edit or create any files).\n"
        f"Workspace: {workspace}\n"
        f"Overall topic: {query}\n"
        f"Verification gap ({item['id']}): {item['question']}\n"
        f"Primary target to verify against: {item['verification_target']}\n\n"
        f"Verify the exact facts, versions, breaking changes, or contradictions using search_web "
        f"and/or local ClearSet read tools (at most 3-4 targeted tool calls). Cite concrete primary URLs or "
        f"workspace file paths and immediately call finish."
    )
    try:
        res = await agent(prompt, schema=WORKER_SCHEMA, role=item["role"][:32], type_name="self", model=worker_model)
        return {"ok": True, "track_id": item["id"], "data": res}
    except BudgetExceeded:
        raise
    except Exception as exc:
        log(f"Wave 2 verifier {item['id']} failed: {exc}")
        return {"ok": False, "track_id": item["id"], "error": str(exc)}


def _dedupe_sources(packets):
    seen = []
    for pkt in packets:
        if not pkt.get("ok"):
            continue
        for src in (pkt.get("data") or {}).get("sources", []):
            s = str(src).strip()
            if s and s not in seen:
                seen.append(s)
    return seen


async def execute_research(scope):
    phase("Workspace Context & Research Plan")
    local_ctx = _run_cs_research(["context", query, "--limit", "5"])
    log("Local ClearSet context:", json.dumps({
        "docs_indexed": local_ctx.get("docs_indexed"),
        "codebase_indexed": local_ctx.get("codebase_indexed"),
        "prior_runs": len(local_ctx.get("prior_research_runs", [])),
    }))

    mode_rules = MODE_GUIDANCE.get(mode, MODE_GUIDANCE["general"])
    plan_prompt = (
        f"You are the ClearSet Deep Research Planner (READ-ONLY; do not edit files).\n"
        f"Query: {query}\n"
        f"Mode: {mode} (raw={raw_mode}, clearset_initialized={has_clearset})\n"
        f"Max tracks allowed: {max_tracks}\n"
        f"Existing ClearSet workspace context:\n{json.dumps(local_ctx, indent=2)[:4000]}\n\n"
        f"Scale effort strictly to query complexity: 2 tracks for focused lookups, 3-4 for comparisons, "
        f"4-{max_tracks} for complex architecture, literature, or market topics. Ensure tracks are disjoint "
        f"(no duplicate searches). Track guidance for mode '{mode}': {mode_rules}\n"
        f"Call finish with the structured research plan."
    )
    plan = await agent(plan_prompt, schema=PLAN_SCHEMA, role="Research Planner", type_name="self", model=lead_model)
    tracks = (plan.get("tracks") or [])[:max_tracks]
    log(f"Planned {len(tracks)} track(s) [{plan.get('effort_tier')}]: {[t['id'] for t in tracks]}")

    phase("Wave 1: Parallel Discovery")
    wave1 = await parallel(tracks, _run_discovery_worker)

    wave2 = []
    if max_wave2 > 0:
        phase("Wave 2: Gap Analysis & Verification")
        gap_prompt = (
            f"You are the ClearSet Research Verifier (READ-ONLY; do not edit files).\n"
            f"Original query: {query}\n"
            f"Wave 1 packets:\n{json.dumps(wave1, indent=2)[:18000]}\n\n"
            f"Audit Wave 1 for: (1) unresolved contradictions, (2) Reddit/forum claims lacking primary-doc "
            f"verification, (3) potentially stale API/version details, or (4) missing workspace constraints.\n"
            f"Generate 0 to {max_wave2} sharp follow-up verification tasks only if concrete gaps remain; "
            f"set needs_wave2=false if Wave 1 already verified everything cleanly."
        )
        gap_plan = await agent(gap_prompt, schema=GAP_SCHEMA, role="Gap Verifier", type_name="self", model=lead_model)
        followups = (gap_plan.get("followups") or [])[:max_wave2]
        if gap_plan.get("needs_wave2") and followups:
            log(f"Running {len(followups)} Wave 2 verification worker(s): {gap_plan.get('rationale', '')}")
            wave2 = await parallel(followups, _run_verify_worker)
        else:
            log("Wave 2 skipped:", gap_plan.get("rationale", "No critical gaps"))

    phase("Unified Synthesis & ClearSet Persist")
    all_packets = wave1 + wave2
    verified_sources = _dedupe_sources(all_packets)

    synth_prompt = (
        f"You are the single unified ClearSet Deep Research Writer (READ-ONLY; do not write files).\n"
        f"Query: {query}\n"
        f"Mode: {mode}\n"
        f"Local workspace context:\n{json.dumps(local_ctx, indent=2)[:3000]}\n"
        f"Evidence packets (Wave 1 + Wave 2):\n{json.dumps(all_packets, indent=2)[:24000]}\n"
        f"Verified source registry ({len(verified_sources)} unique):\n{json.dumps(verified_sources[:40], indent=2)}\n\n"
        f"Write a crisp, high-signal, citation-grounded report in report_markdown with:\n"
        f"- Direct answer / verdict\n"
        f"- Verified findings with exact version numbers and primary citations (ONLY cite URLs/paths present in the verified source registry; never invent URLs)\n"
        f"- Community / Reddit practitioner caveats vs official docs\n"
        f"- Negative constraints, breaking gotchas, and rejected approaches ('why not X')\n"
        f"- Workspace fit & actionable next options (for ClearSet planning / swarm handoff)\n"
        f"Also populate compact summary (<= 220 chars, plain text), findings, constraints, sources, and files.\n"
        f"Style: plain markdown headings (## / ###), '-' bullets, no bold lead-ins, no emojis, no italics.\n"
        f"Call finish with the synthesis schema."
    )
    synthesis = await agent(synth_prompt, schema=SYNTHESIS_SCHEMA, role="Lead Synthesizer", type_name="self", model=lead_model)

    recorded = None
    if record_to_db:
        recorded = _run_cs_research(
            ["record", "--stdin-json"],
            stdin_payload={
                "query": query,
                "summary": synthesis["summary"],
                "backend": "workflow",
                "findings": synthesis.get("findings", []),
                "constraints": synthesis.get("constraints", []),
                "sources": synthesis.get("sources") or verified_sources[:20],
                "files": synthesis.get("files", []),
            },
        )
        log("Persisted to cs_turns.db:", json.dumps(recorded))

    usage = tokens_used(scope)
    log("Workflow tokens:", json.dumps(usage))
    return {
        "query": query,
        "workspace": workspace,
        "effort_tier": plan.get("effort_tier"),
        "tracks_count": len(tracks),
        "wave2_count": len(wave2),
        "recorded": recorded,
        "usage": usage,
        "synthesis": synthesis,
    }


result = await with_budget(
    execute_research,
    max_tokens=max_tokens,
    max_agents=max_tracks + max_wave2 + 4,
    max_seconds=max_seconds,
)
print(json.dumps(result, indent=2))
