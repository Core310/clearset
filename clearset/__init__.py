"""
ClearSet (cs): Deterministic Context Resets, SQLite Blackboard State & Token-Budgeted Retrieval for AI Coding Agents.

https://github.com/Core310/clearset
"""

from clearset.engine import (
    find_workspace,
    get_cs_dir,
    get_codebase_db_path,
    get_turns_db_path,
    init_turns_db,
    init_codebase_db,
    map_codebase,
    query_codebase,
    log_turn_action,
    log_learning_or_concern,
    create_checkpoint,
    clear_workspace,
    load_resume_state,
    parse_continue_here,
    get_latest_checkpoint,
    CONTINUE_FILE,
    RESUME_FILE,
    swarm_dispatch,
    swarm_claim,
    swarm_report,
    swarm_post_message,
    swarm_status,
)

from clearset.fetch import (
    fetch_symbol_data,
    fetch_outline_data,
    fetch_context_data,
    fetch_call_graph_data,
    fetch_turn_history_data,
    fetch_file_slice_data,
    fetch_swarm_packet_data,
)

from clearset.sync import sync_codebase_state
from clearset.gate import run_verification_gate
from clearset.hook import run_post_edit_hook, validate_file_syntax
from clearset.audit import audit_document, evaluate_text, audit_code, audit_target, CodeAuditor
from clearset.stagger import stagger_assignment, CommitStaggerEngine
from clearset.gemini_research import (
    DEFAULT_GEMINI_AGENT,
    MAX_GEMINI_AGENT,
    cancel_gemini_interaction,
    extract_interaction_output,
    normalize_interaction_id,
    run_gemini_deep_research,
)
from clearset.research_store import (
    gather_research_context,
    get_research_run,
    get_swarm_research_context,
    list_research_runs,
    record_research_run,
    search_hn,
)
from clearset.research_board import (
    start_research_board,
    post_board_message,
    read_research_board,
    list_research_boards,
    render_research_board,
    finalize_research_board,
    resolve_project_workspace,
)
from clearset.research import (
    parse_arxiv_atom_xml,
    search_arxiv,
    reconstruct_openalex_abstract,
    parse_openalex_response,
    search_openalex,
    search_local_papers,
    run_local_deep_research,
    format_research_markdown,
)
from clearset.style import (
    record_style_rule,
    record_accepted_sample,
    record_revision_diff,
    format_style_prompt,
    get_style_summary,
    get_learned_voice_signals,
    get_learned_avoid_patterns,
    get_style_history,
    infer_domain,
    forget_style_rule,
)
from clearset.hub import (
    get_hub_db_path,
    init_hub_db,
    sync_hub,
    hub_resume,
    hub_search,
    hub_thread,
    hub_keep,
    hub_manage_project,
)
from clearset.hub_cli import format_hub_brief
from clearset.docs import (
    get_docs_db_path,
    init_docs_db,
    index_documents,
    search_documents,
    read_document,
    docs_status,
)
from clearset.docs_cli import format_docs_search
from clearset.vectors import (
    embed_workspace_chunks,
    quantize_int8,
    dequantize_int8,
    reciprocal_rank_fusion,
    resolve_embedder,
    vector_search,
)
from clearset.continuity import (
    collect_workspace_continuity,
    format_continuity_block,
    parse_utc_epoch,
    record_post_edit_activity,
    resolve_owning_workspace,
)

__version__ = "1.3.0"
__all__ = [
    # Style Memory
    "record_style_rule",
    "record_accepted_sample",
    "record_revision_diff",
    "format_style_prompt",
    "get_style_summary",
    "get_learned_voice_signals",
    "get_learned_avoid_patterns",
    "get_style_history",
    "infer_domain",
    "forget_style_rule",
    # Research & Academic Discovery
    "DEFAULT_GEMINI_AGENT",
    "MAX_GEMINI_AGENT",
    "cancel_gemini_interaction",
    "extract_interaction_output",
    "gather_research_context",
    "get_research_run",
    "get_swarm_research_context",
    "list_research_runs",
    "normalize_interaction_id",
    "parse_arxiv_atom_xml",
    "search_arxiv",
    "search_hn",
    "reconstruct_openalex_abstract",
    "parse_openalex_response",
    "search_openalex",
    "search_local_papers",
    "record_research_run",
    "start_research_board",
    "post_board_message",
    "read_research_board",
    "list_research_boards",
    "render_research_board",
    "finalize_research_board",
    "resolve_project_workspace",
    "run_gemini_deep_research",
    "run_local_deep_research",
    "format_research_markdown",
    # Hook
    "run_post_edit_hook",
    "validate_file_syntax",
    # Audit & Stagger
    "audit_document",
    "evaluate_text",
    "audit_code",
    "audit_target",
    "CodeAuditor",
    "stagger_assignment",
    "CommitStaggerEngine",
    # Retrieval
    "fetch_symbol_data",
    "fetch_outline_data",
    "fetch_context_data",
    "fetch_call_graph_data",
    "fetch_turn_history_data",
    "fetch_file_slice_data",
    "fetch_swarm_packet_data",
    # Sync & Gate
    "sync_codebase_state",
    "run_verification_gate",
    # Engine & State
    "find_workspace",
    "get_cs_dir",
    "get_codebase_db_path",
    "get_turns_db_path",
    "init_turns_db",
    "init_codebase_db",
    "map_codebase",
    "query_codebase",
    "log_turn_action",
    "log_learning_or_concern",
    "create_checkpoint",
    "clear_workspace",
    "load_resume_state",
    "parse_continue_here",
    "get_latest_checkpoint",
    "CONTINUE_FILE",
    "RESUME_FILE",
    # Swarm Blackboard
    "swarm_dispatch",
    "swarm_claim",
    "swarm_report",
    "swarm_post_message",
    "swarm_status",
    # Global Hub
    "get_hub_db_path",
    "init_hub_db",
    "sync_hub",
    "hub_resume",
    "hub_search",
    "hub_thread",
    "hub_keep",
    "hub_manage_project",
    "format_hub_brief",
    # Per-Workspace Docs
    "get_docs_db_path",
    "init_docs_db",
    "index_documents",
    "search_documents",
    "read_document",
    "docs_status",
    "format_docs_search",
    # Optional Embeddings & Hybrid Search
    "embed_workspace_chunks",
    "quantize_int8",
    "dequantize_int8",
    "reciprocal_rank_fusion",
    "resolve_embedder",
    "vector_search",
    # Cross-Workspace Continuity
    "collect_workspace_continuity",
    "format_continuity_block",
    "parse_utc_epoch",
    "record_post_edit_activity",
    "resolve_owning_workspace",
]
