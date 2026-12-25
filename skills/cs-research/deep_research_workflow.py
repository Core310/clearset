"""
ClearSet Native Multi-Wave Deep Research & SQLite Debate Board Workflow (run_workflow).

Executes autonomous multi-wave research on ClearSet's portable SQLite debate board
(.cs/cs_turns.db or ~/.cs/global_research.db for uninitialized folders) so other main
agents across tmux sessions can observe live subagent activity and cross-talk via threads:
1) Gather local ClearSet context (+ active cross-workspace boards) & effort-scaled Research Plan
2) Open ClearSet Research Board (cs-research board start)
3) Round 1: Parallel stateful scouts search web/Reddit/HN/arXiv/OpenAlex/local -> post CLAIM/EVIDENCE
4) Round 2 (comparison/deep or debate="always"): Lead Skeptic reads board -> posts surgical CHALLENGEs
5) Round 3: ONLY challenged stateful scouts wake up -> counter-search -> post REBUTTAL or CONCESSION
6) Round 4: Single Unified Writer synthesizes ephemeral report -> cs-research board finalize

Expected Args dict:
  query (str, required): Research question or engineering topic
  workspace (str, optional): Target workspace path (defaults to primary workspace)
  mode (str, optional): "engineering" (default) | "literature" | "thesis" | "startup" | "general"
  debate (str, optional): "auto" (default: debate on comparison/deep) | "always" | "off"
  worker_model (str, optional): Model tier for parallel scouts (default "flash")
  lead_model (str, optional): Model tier for planner/skeptic/writer (default "inherit")
  max_tracks (int, optional): Max Round 1 parallel tracks (default 4)
  max_challenges (int, optional): Max Round 2 Skeptic challenges (default 3)
  max_seconds (int, optional): Wall-clock budget seconds (default 900)
  max_tokens (int, optional): Total token cap incl. cache reads (default 16000000)
  record_to_db (str|bool, optional): "auto" (default: persist run if .cs/.cta exists) | True | False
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
debate_mode = str(args.get("debate") or "auto").strip().lower()
worker_model = str(args.get("worker_model") or "flash")
lead_model = str(args.get("lead_model") or "inherit")
max_tracks = max(2, min(6, int(args.get("max_tracks", 4))))
max_challenges = max(0, min(4, int(args.get("max_challenges", 3))))
max_seconds = max(120, int(args.get("max_seconds", 900)))
max_tokens = int(args.get("max_tokens", 16_000_000))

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

SCOUT_SCHEMA = {
    "type": "object",
    "properties": {
        "track_id": {"type": "string"},
        "headline_claim": {"type": "string"},
        "findings": {"type": "array", "items": {"type": "string"}},
        "pinned_facts": {"type": "array", "items": {"type": "string"}},
        "constraints_and_gotchas": {"type": "array", "items": {"type": "string"}},
        "contradictions": {"type": "array", "items": {"type": "string"}},
        "sources": {"type": "array", "items": {"type": "string"}},
        "workspace_files": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "track_id",
        "headline_claim",
        "findings",
        "pinned_facts",
        "constraints_and_gotchas",
        "sources",
    ],
}

SKEPTIC_SCHEMA = {
    "type": "object",
    "properties": {
        "needs_rebuttal": {"type": "boolean"},
        "rationale": {"type": "string"},
        "challenges": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "to_agent": {"type": "string"},
                    "reply_to": {"type": "integer"},
                    "critique": {"type": "string"},
                    "verification_needed": {"type": "string"},
                    "sources": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["to_agent", "reply_to", "critique", "verification_needed"],
            },
        },
    },
    "required": ["needs_rebuttal", "rationale", "challenges"],
}

REBUTTAL_SCHEMA = {
    "type": "object",
    "properties": {
        "responses": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "reply_to": {"type": "integer"},
                    "stance": {"type": "string", "enum": ["REBUTTAL", "CONCESSION"]},
                    "response": {"type": "string"},
                    "sources": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["reply_to", "stance", "response", "sources"],
            },
        }
    },
    "required": ["responses"],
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

active_board_id = None


def _post_to_board(board_id, from_agent, kind, content, to_agent="ALL", round_num=1, reply_to=None, sources=None):
    if not board_id:
        return None
    payload = {
        "from_agent": from_agent,
        "to_agent": to_agent,
        "kind": kind,
        "round_num": round_num,
        "reply_to": reply_to,
        "content": content,
        "sources": sources or [],
    }
    return _run_cs_research(["board", "post", str(board_id), "--stdin-json"], stdin_payload=payload)


def _format_scout_post(data):
    parts = [data.get("headline_claim", "").strip()]
    if data.get("pinned_facts"):
        parts.append("Facts: " + " | ".join(data["pinned_facts"][:4]))
    if data.get("constraints_and_gotchas"):
        parts.append("Gotchas/Why-not: " + " | ".join(data["constraints_and_gotchas"][:4]))
    if data.get("contradictions"):
        parts.append("Contradictions: " + " | ".join(data["contradictions"][:2]))
    return "\n".join(p for p in parts if p)


async def execute_research(scope):
    global active_board_id

    phase("Workspace Context & Research Plan")
    local_ctx = _run_cs_research(["context", query, "--limit", "5"])
    log("Local ClearSet context:", json.dumps({
        "docs_indexed": local_ctx.get("docs_indexed"),
        "codebase_indexed": local_ctx.get("codebase_indexed"),
        "prior_runs": len(local_ctx.get("prior_research_runs", [])),
        "active_boards": len(local_ctx.get("active_boards", [])),
    }))

    mode_rules = MODE_GUIDANCE.get(mode, MODE_GUIDANCE["general"])
    plan_prompt = (
        f"You are the ClearSet Deep Research Planner (READ-ONLY; do not edit files).\n"
        f"Query: {query}\n"
        f"Mode: {mode} (raw={raw_mode}, clearset_initialized={has_clearset})\n"
        f"Max tracks allowed: {max_tracks}\n"
        f"Existing ClearSet workspace context (including active cross-session boards):\n"
        f"{json.dumps(local_ctx, indent=2)[:4500]}\n\n"
        f"Scale effort strictly to query complexity: 2 tracks ('focused') for quick lookups, "
        f"3 tracks ('comparison') for tradeoffs, 4-{max_tracks} ('deep') for architecture, literature, "
        f"or market strategy. Ensure tracks are disjoint (no duplicate searches).\n"
        f"Track guidance for mode '{mode}': {mode_rules}\n"
        f"Call finish with the structured research plan."
    )
    plan = await agent(plan_prompt, schema=PLAN_SCHEMA, role="Research Planner", type_name="self", model=lead_model)
    tracks = (plan.get("tracks") or [])[:max_tracks]
    effort_tier = str(plan.get("effort_tier") or "deep")
    log(f"Planned {len(tracks)} track(s) [{effort_tier}]: {[t['id'] for t in tracks]}")

    board_info = _run_cs_research(
        ["board", "start", query, "--mode", mode, "--agents", ",".join(t["id"] for t in tracks)]
    )
    board_id = board_info.get("board_id")
    active_board_id = board_id
    log("Opened ClearSet board:", json.dumps({
        "board_id": board_id, "db_path": board_info.get("db_path"), "workspace_scoped": board_info.get("workspace_scoped")
    }))

    # Create stateful scout handles so challenged scouts keep Round 1 context in Round 3.
    scout_handles = {
        t["id"]: agent(
            f"You are ClearSet research scout '{t['id']}' ({t['role']}). READ-ONLY: never edit workspace files.",
            role=t["role"][:32],
            type_name="self",
            model=worker_model,
        )
        for t in tracks
    }

    async def _run_round1_scout(track):
        tid = track["id"]
        _post_to_board(board_id, tid, "STATUS", f"Investigating track '{tid}': {track['focus']}", round_num=1)
        prompt = (
            f"Workspace: {workspace}\n"
            f"Overall topic: {query}\n"
            f"Assigned track ({tid}): {track['focus']}\n"
            f"Source strategy: {track['source_strategy']}\n"
            f"Seed queries: {json.dumps(track['queries'])}\n\n"
            f"Rules:\n"
            f"1. Search thoroughly online using search_web (use date bounds like after:2025-06-01 or 2026 "
            f"for fast-moving tech, and site:reddit.com for Reddit; never scrape old.reddit.com/.json directly).\n"
            f"2. Use zero-auth ClearSet CLI lookups via run_command when relevant: "
            f"`cs-research --workspace {workspace} hn \"...\"`, `arxiv`, `openalex`, `local`, `cs-fetch context`, "
            f"or `cs-research board list --all` to check findings from other active sessions.\n"
            f"3. Treat Reddit/forum claims as hypotheses; verify versions, APIs, and specs against primary docs, "
            f"GitHub releases, or registries.\n"
            f"4. Keep search thorough yet bounded (~6-8 targeted search/read calls), preserving verbatim numbers, "
            f"rejected approaches ('why not X'), contradictions, and concrete source URLs/paths.\n"
            f"5. Call finish with the required JSON schema."
        )
        try:
            res = await scout_handles[tid](prompt, schema=SCOUT_SCHEMA)
            post_res = _post_to_board(
                board_id,
                tid,
                "CLAIM",
                _format_scout_post(res),
                round_num=1,
                sources=res.get("sources") or [],
            )
            return {"ok": True, "track_id": tid, "post_id": (post_res or {}).get("post_id"), "data": res}
        except BudgetExceeded:
            raise
        except Exception as exc:
            _post_to_board(board_id, tid, "STATUS", f"Round 1 failed: {str(exc)[:200]}", round_num=1)
            log(f"Round 1 scout {tid} failed: {exc}")
            return {"ok": False, "track_id": tid, "error": str(exc)}

    phase("Round 1: Parallel Discovery -> ClearSet Board")
    round1 = await parallel(tracks, _run_round1_scout)

    should_debate = (
        debate_mode == "always"
        or (debate_mode == "auto" and effort_tier in {"comparison", "deep"})
    ) and max_challenges > 0

    rebuttal_count = 0
    if should_debate and board_id:
        phase("Round 2: Skeptic Cross-Examination -> ClearSet Board")
        board_snap = _run_cs_research(["board", "read", str(board_id)])
        skeptic_prompt = (
            f"You are the ClearSet Adversarial Research Skeptic (READ-ONLY; do not edit files).\n"
            f"Query: {query}\n"
            f"Current ClearSet Board #{board_id} (including any cross-session posts from other tmux agents):\n"
            f"{json.dumps(board_snap.get('posts', []), indent=2)[:20000]}\n\n"
            f"Audit all Round 1 claims critically. You may run up to 3-4 targeted search_web or local ClearSet "
            f"checks to test the weakest or most conflicting claims. Generate 0 to {max_challenges} surgical "
            f"challenges ONLY where evidence is weak, contradictory, unverified against primary docs, or stale. "
            f"Each challenge MUST cite exact target `to_agent` (matching the scout's from_agent) and integer "
            f"`reply_to` (exact post_id from the board). Set needs_rebuttal=false if claims are already airtight."
        )
        skeptic = await agent(skeptic_prompt, schema=SKEPTIC_SCHEMA, role="Adversarial Skeptic", type_name="self", model=lead_model)
        challenges = (skeptic.get("challenges") or [])[:max_challenges]
        posted_challenges = []
        if skeptic.get("needs_rebuttal") and challenges:
            for ch in challenges:
                p_ch = _post_to_board(
                    board_id,
                    "skeptic",
                    "CHALLENGE",
                    f"{ch['critique']} | Verify: {ch['verification_needed']}",
                    to_agent=ch["to_agent"],
                    round_num=2,
                    reply_to=ch["reply_to"],
                    sources=ch.get("sources") or [],
                )
                if p_ch and p_ch.get("post_id"):
                    posted_challenges.append(p_ch)
            log(f"Skeptic posted {len(posted_challenges)} challenge(s) to ClearSet board #{board_id}")
        else:
            log("Round 2 skeptic found no blocking challenges:", skeptic.get("rationale", "Claims verified"))

        # Round 3: Wake ONLY scouts that received unanswered challenges on the ClearSet board!
        challenged_agents = []
        for tid in scout_handles:
            inbox = _run_cs_research(["board", "read", str(board_id), "--for", tid])
            unanswered = inbox.get("unanswered_challenges") or []
            if unanswered:
                challenged_agents.append((tid, unanswered))

        if challenged_agents:
            phase("Round 3: Challenged Scout Rebuttals -> ClearSet Board")

            async def _run_rebuttal(item):
                tid, inbox_challenges = item
                reb_prompt = (
                    f"Peer cross-examination on ClearSet Board #{board_id}. You have unanswered CHALLENGE(s):\n"
                    f"{json.dumps(inbox_challenges, indent=2)}\n\n"
                    f"Run up to 3-4 targeted search_web or local verification checks against primary sources "
                    f"to either defend your claim with stronger evidence (stance='REBUTTAL') or revise/withdraw it "
                    f"(stance='CONCESSION'). Cite concrete source URLs/paths for each reply_to post_id and call finish."
                )
                try:
                    res = await scout_handles[tid](reb_prompt, schema=REBUTTAL_SCHEMA)
                    for resp in res.get("responses") or []:
                        _post_to_board(
                            board_id,
                            tid,
                            resp["stance"],
                            resp["response"],
                            to_agent="skeptic",
                            round_num=3,
                            reply_to=resp["reply_to"],
                            sources=resp.get("sources") or [],
                        )
                    return {"ok": True, "track_id": tid, "count": len(res.get("responses") or [])}
                except BudgetExceeded:
                    raise
                except Exception as exc:
                    log(f"Round 3 rebuttal for {tid} failed: {exc}")
                    return {"ok": False, "track_id": tid, "error": str(exc)}

            reb_results = await parallel(challenged_agents, _run_rebuttal)
            rebuttal_count = sum(int(r.get("count", 0)) for r in reb_results if r.get("ok"))
            log(f"Posted {rebuttal_count} Round 3 rebuttal/concession response(s) to board #{board_id}")

    phase("Round 4: Unified Synthesis & Board Finalize")
    final_board = _run_cs_research(["board", "read", str(board_id)]) if board_id else {"posts": []}
    verified_sources = []
    for p in final_board.get("posts") or []:
        for src in p.get("sources") or []:
            if src not in verified_sources:
                verified_sources.append(src)
    for pkt in round1:
        for src in (pkt.get("data") or {}).get("sources") or []:
            if src not in verified_sources:
                verified_sources.append(src)

    synth_prompt = (
        f"You are the single unified ClearSet Deep Research Writer (READ-ONLY; do not write files).\n"
        f"Query: {query}\n"
        f"Mode: {mode} | Effort: {effort_tier} | ClearSet Board: #{board_id}\n"
        f"Local workspace context:\n{json.dumps(local_ctx, indent=2)[:2500]}\n"
        f"Complete ClearSet Debate Board transcript:\n{json.dumps(final_board.get('posts', []), indent=2)[:24000]}\n"
        f"Unanswered challenges remaining:\n{json.dumps(final_board.get('unanswered_challenges', []), indent=2)[:2500]}\n"
        f"Verified source registry ({len(verified_sources)} unique):\n{json.dumps(verified_sources[:40], indent=2)}\n\n"
        f"Write a crisp, high-signal, citation-grounded report in report_markdown with:\n"
        f"- Direct answer / verdict\n"
        f"- Verified findings with exact versions and primary citations (ONLY cite URLs/paths in the verified source registry; never invent URLs)\n"
        f"- Debate outcomes (what survived cross-examination, what was overturned/revised, and any unresolved disputes)\n"
        f"- Community / Reddit practitioner caveats vs official docs\n"
        f"- Negative constraints, breaking gotchas, and rejected approaches ('why not X')\n"
        f"- Workspace fit & actionable next options (for ClearSet planning / /cs-swarm handoff)\n"
        f"Also populate compact summary (<= 220 chars, plain text), findings, constraints, sources, and files.\n"
        f"Style: plain markdown headings (## / ###), '-' bullets, no bold lead-ins, no emojis, no italics.\n"
        f"Call finish with the synthesis schema."
    )
    synthesis = await agent(synth_prompt, schema=SYNTHESIS_SCHEMA, role="Lead Synthesizer", type_name="self", model=lead_model)

    finalized = None
    if board_id:
        finalized = _run_cs_research(
            ["board", "finalize", str(board_id), "--stdin-json"],
            stdin_payload={
                "summary": synthesis["summary"],
                "findings": synthesis.get("findings", []),
                "constraints": synthesis.get("constraints", []),
                "sources": synthesis.get("sources") or verified_sources[:20],
                "files": synthesis.get("files", []),
                "backend": "board-workflow",
                "record_to_db": record_to_db,
            },
        )
        log("Finalized ClearSet board:", json.dumps(finalized))

    usage = tokens_used(scope)
    log("Workflow tokens:", json.dumps(usage))
    return {
        "query": query,
        "workspace": workspace,
        "board_id": board_id,
        "effort_tier": effort_tier,
        "debate_enabled": should_debate,
        "tracks_count": len(tracks),
        "rebuttal_count": rebuttal_count,
        "finalized": finalized,
        "usage": usage,
        "synthesis": synthesis,
    }


try:
    result = await with_budget(
        execute_research,
        max_tokens=max_tokens,
        max_agents=max_tracks + 4,
        max_seconds=max_seconds,
    )
except BudgetExceeded as exc:
    log(
        f"Budget exceeded ({exc}). Partial debate preserved on ClearSet board #{active_board_id}: "
        f"inspect via `cs-research --workspace {workspace} board render {active_board_id}`"
    )
    raise

print(json.dumps(result, indent=2))
