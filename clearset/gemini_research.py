"""
Zero-dependency REST client for the Google Gemini Interactions API (/v1beta/interactions)
supporting Deep Research agents (deep-research-preview-04-2026 / deep-research-max-preview-04-2026),
native collaborative planning via previous_interaction_id, steps[] extraction, and timeout cancellation.
"""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .research_store import record_research_run

INTERACTIONS_API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
DEFAULT_GEMINI_AGENT = "deep-research-preview-04-2026"
MAX_GEMINI_AGENT = "deep-research-max-preview-04-2026"
_TERMINAL_OK = {"completed", "succeeded", "done"}
_TERMINAL_ERR = {"failed", "cancelled", "canceled", "error", "incomplete"}
_PAUSED_STATES = {"requires_action"}


def normalize_interaction_id(interaction_id: str) -> str:
    """Normalize an interaction ID for GET /v1beta/interactions/{id} without double prefixing."""
    cleaned = str(interaction_id or "").strip()
    if cleaned.startswith("interactions/"):
        cleaned = cleaned[len("interactions/") :]
    return urllib.parse.quote(cleaned, safe="")


def _interactions_request(
    method: str,
    url: str,
    api_key: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: int = 30,
) -> Dict[str, Any]:
    """Execute a JSON HTTP request against the Gemini Interactions REST API."""
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
        "User-Agent": "ClearSet-Research-Agent/1.4",
    }
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"Interactions API HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Interactions API network error: {exc.reason}") from exc


def _collect_block_text_and_citations(
    block: Any, texts: List[str], citations: List[Dict[str, Any]]
) -> None:
    if isinstance(block, str):
        if block.strip():
            texts.append(block)
        return
    if not isinstance(block, dict):
        return
    text_val = block.get("text")
    if isinstance(text_val, str) and text_val.strip():
        texts.append(text_val)
    for ann in block.get("annotations") or []:
        if isinstance(ann, dict):
            url = ann.get("url") or (ann.get("url_citation") or {}).get("url") or ""
            title = ann.get("title") or (ann.get("url_citation") or {}).get("title") or ""
            if url or title:
                citations.append({"title": str(title), "url": str(url), "type": str(ann.get("type", "citation"))})


def _extract_from_steps(steps: List[Any]) -> Tuple[str, List[Dict[str, Any]], List[str]]:
    model_texts: List[str] = []
    citations: List[Dict[str, Any]] = []
    thoughts: List[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        step_type = str(step.get("type") or step.get("stepType") or "").lower()
        thought = step.get("thought")
        if isinstance(thought, str) and thought.strip():
            thoughts.append(thought.strip())
        if step_type == "thought":
            content = step.get("content")
            if isinstance(content, str) and content.strip():
                thoughts.append(content.strip())
            continue
        if step_type and step_type not in {"model_output", "model_generation", "output"}:
            continue
        content = step.get("content")
        if isinstance(content, list):
            for block in content:
                _collect_block_text_and_citations(block, model_texts, citations)
        elif isinstance(content, dict):
            for part in content.get("parts") or []:
                _collect_block_text_and_citations(part, model_texts, citations)
        elif isinstance(content, str) and content.strip():
            model_texts.append(content)
    return "\n\n".join(model_texts).strip(), citations, thoughts


def extract_interaction_output(payload: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]], List[str]]:
    """Extract final report text, citations, and thoughts from a 2026 Interactions payload."""
    steps = payload.get("steps")
    if isinstance(steps, list) and steps:
        text, citations, thoughts = _extract_from_steps(steps)
        if text:
            return text, citations, thoughts
    direct_out = payload.get("output")
    if isinstance(direct_out, str) and direct_out.strip():
        return direct_out.strip(), [], []
    legacy_outputs = payload.get("outputs")
    if isinstance(legacy_outputs, list) and legacy_outputs:
        texts: List[str] = []
        citations: List[Dict[str, Any]] = []
        for item in legacy_outputs:
            _collect_block_text_and_citations(item, texts, citations)
        if texts:
            return "\n\n".join(texts).strip(), citations, []
    return "", [], []


def cancel_gemini_interaction(interaction_id: str, api_key: str) -> bool:
    """Best-effort cancellation for timed-out background interactions to stop runaway billing."""
    norm_id = normalize_interaction_id(interaction_id)
    if not norm_id:
        return False
    try:
        _interactions_request("POST", f"{INTERACTIONS_API_URL}/{norm_id}/cancel", api_key, payload={}, timeout=15)
        return True
    except RuntimeError:
        return False


def _poll_interaction(
    interaction_id: str,
    api_key: str,
    agent: str,
    poll_interval: int,
    timeout: int,
) -> Dict[str, Any]:
    norm_id = normalize_interaction_id(interaction_id)
    poll_url = f"{INTERACTIONS_API_URL}/{norm_id}"
    start_ts = time.time()
    while time.time() - start_ts < timeout:
        current = _interactions_request("GET", poll_url, api_key, timeout=30)
        state = str(current.get("status", "")).lower()
        usage = current.get("usage") or current.get("usageMetadata") or {}
        if state in _TERMINAL_OK or state in _PAUSED_STATES:
            report, citations, thoughts = extract_interaction_output(current)
            return {
                "status": "PLAN_READY" if state in _PAUSED_STATES else "COMPLETED",
                "raw_status": state,
                "agent": agent,
                "interaction_id": interaction_id,
                "report": report,
                "citations": citations,
                "thoughts": thoughts[-5:],
                "usage": usage,
            }
        if state in _TERMINAL_ERR:
            err = current.get("error") or state
            return {
                "status": "FAILED",
                "raw_status": state,
                "agent": agent,
                "interaction_id": interaction_id,
                "reason": str(err),
                "usage": usage,
            }
        time.sleep(max(1, int(poll_interval)))
    cancelled = cancel_gemini_interaction(interaction_id, api_key)
    return {
        "status": "TIMEOUT",
        "agent": agent,
        "interaction_id": interaction_id,
        "cancelled": cancelled,
        "reason": f"Timeout exceeded after {timeout}s",
    }


def _persist_gemini_result(
    prompt: str, result: Dict[str, Any], options: Dict[str, Any]
) -> None:
    report = result.get("report", "")
    output_path = options.get("output_path")
    workspace_raw = options.get("workspace")
    workspace = Path(workspace_raw).resolve() if workspace_raw else None
    if output_path and report:
        out_file = Path(output_path)
        if not out_file.is_absolute() and workspace is not None:
            out_file = workspace / out_file
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(report, encoding="utf-8")
        result["output_file"] = str(out_file)
    if workspace is not None and options.get("record_to_db", True) and report:
        summary = " ".join(report.splitlines()[:4]).strip()[:260]
        urls = [c["url"] for c in result.get("citations", []) if c.get("url")][:12]
        recorded = record_research_run(
            workspace=workspace,
            query=prompt,
            summary=summary or f"Gemini Deep Research completed ({result.get('agent')})",
            backend=f"gemini:{result.get('agent')}",
            details={"sources": urls, "findings": [summary] if summary else []},
        )
        result["research_run_id"] = recorded["run_id"]
        result["logged_learning_id"] = recorded["learning_id"]


def run_gemini_deep_research(
    prompt: str,
    agent: str = DEFAULT_GEMINI_AGENT,
    collaborative_planning: bool = False,
    poll_interval: int = 10,
    timeout: int = 1200,
    options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Execute Gemini Deep Research via the zero-dep /v1beta/interactions REST API."""
    opts = options or {}
    api_key = opts.get("api_key") or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        return {"status": "UNAVAILABLE", "agent": agent, "reason": "GEMINI_API_KEY not set in environment."}

    agent_config: Dict[str, Any] = {
        "type": "deep-research",
        "thinking_summaries": str(opts.get("thinking_summaries", "auto")),
        "visualization": str(opts.get("visualization", "off")),
        "collaborative_planning": bool(collaborative_planning),
    }
    payload: Dict[str, Any] = {
        "input": prompt,
        "agent": agent,
        "background": True,
        "store": True,
        "agent_config": agent_config,
    }
    if opts.get("previous_interaction_id"):
        payload["previous_interaction_id"] = str(opts["previous_interaction_id"])
    if opts.get("tools"):
        payload["tools"] = opts["tools"]

    try:
        created = _interactions_request("POST", INTERACTIONS_API_URL, api_key, payload=payload, timeout=30)
        interaction_id = str(created.get("id") or "")
        if not interaction_id:
            return {"status": "ERROR", "agent": agent, "reason": f"Missing interaction id: {created}"}
        result = _poll_interaction(interaction_id, api_key, agent, poll_interval, timeout)
    except RuntimeError as exc:
        return {"status": "ERROR", "agent": agent, "reason": str(exc)}

    if collaborative_planning and result.get("status") == "COMPLETED":
        result["status"] = "PLAN_READY"
    if result.get("status") == "COMPLETED":
        _persist_gemini_result(prompt, result, opts)
    return result
