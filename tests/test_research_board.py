"""
Unit tests for ClearSet Cross-Session Research Debate Board (Milestone M008):
SQLite WAL threaded debate, unanswered challenge tracking, cross-tmux hub discovery,
--project routing, global fallback without .cs/ clutter, continuity surfacing, MCP/CLI,
concurrent WAL writes, and deep_research_workflow.py board debate hooks.
"""

import ast
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import clearset as cs
from clearset.continuity import collect_workspace_continuity, format_continuity_block
from clearset.fetch import format_swarm_packet_text
from clearset.hub import init_hub_db
from clearset.mcp import TOOLS, handle_tool_call
from clearset.research import _build_parser
from clearset.research_board import GLOBAL_BOARDS_DB_ENV


class TestClearSetResearchBoard(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.ws_a = self.root / "proj_alpha"
        self.ws_b = self.root / "proj_beta"
        self.scratch = self.root / "scratch_uninit"
        for d in (self.ws_a, self.ws_b, self.scratch):
            d.mkdir(parents=True, exist_ok=True)
        cs.init_turns_db(cs.get_turns_db_path(self.ws_a))
        cs.init_turns_db(cs.get_turns_db_path(self.ws_b))
        self.hub_db = self.root / "context_hub.db"
        self.global_db = self.root / "global_research.db"
        init_hub_db(self.hub_db)
        conn = sqlite3.connect(self.hub_db)
        for p in (self.ws_a, self.ws_b):
            conn.execute(
                "INSERT INTO projects (path, name, status, updated_at) VALUES (?, ?, 'active', '2026-12-25T00:00:00Z')",
                (str(p.resolve()), p.name),
            )
        conn.commit()
        conn.close()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_board_lifecycle_challenges_rebuttals_and_swarm_packet_handoff(self):
        started = cs.start_research_board(
            self.ws_a, "Compare FTS5 vs int8 RRF", mode="engineering", participants=["docs", "community"]
        )
        bid = started["board_id"]
        self.assertTrue(started["workspace_scoped"])

        p1 = cs.post_board_message(
            self.ws_a, bid, "docs", "CLAIM", "FTS5 covers exact symbol lookups.",
            {"round_num": 1, "sources": ["https://sqlite.org/fts5.html"]},
        )
        p2 = cs.post_board_message(
            self.ws_a, bid, "community", "CLAIM", "Reddit reports synonym recall misses.",
            {"round_num": 1, "sources": ["https://reddit.com/r/LocalLLaMA/example"]},
        )
        ch1 = cs.post_board_message(
            self.ws_a, bid, "skeptic", "CHALLENGE", "Verify FTS5 porter stemmer behavior.",
            {"to_agent": "docs", "round_num": 2, "reply_to": p1["post_id"]},
        )
        cs.post_board_message(
            self.ws_a, bid, "skeptic", "CHALLENGE", "Need primary benchmark for synonym gap.",
            {"to_agent": "community", "round_num": 2, "reply_to": p2["post_id"]},
        )

        docs_inbox = cs.read_research_board(self.ws_a, bid, {"for_agent": "docs"})
        self.assertEqual(len(docs_inbox["unanswered_challenges"]), 1)
        self.assertEqual(docs_inbox["unanswered_challenges"][0]["post_id"], ch1["post_id"])
        self.assertIn("skeptic", docs_inbox["latest_by_agent"])

        cs.post_board_message(
            self.ws_a, bid, "docs", "REBUTTAL", "Porter tokenizer handles inflection; verified in docs.",
            {"to_agent": "skeptic", "round_num": 3, "reply_to": ch1["post_id"], "sources": ["https://sqlite.org/fts5.html#tokenizers"]},
        )
        rendered = cs.render_research_board(self.ws_a, bid)
        self.assertIn("CHALLENGE", rendered)
        self.assertIn("REBUTTAL", rendered)

        fin = cs.finalize_research_board(
            self.ws_a, bid, "Use FTS5 default with opt-in int8 hybrid RRF.",
            {"findings": ["FTS5 porter works cleanly"], "constraints": ["Avoid sqlite-vec AVX2 SIGILL"]},
        )
        self.assertEqual(fin["status"], "finalized")
        self.assertEqual(fin["unresolved_challenges"], 1)
        self.assertIsNotNone(fin["research_run_id"])

        cs.swarm_dispatch(
            self.ws_a, "s1", "M008", "01", "scatter_gather",
            [{"task_id": "t-b1", "title": "Wire board", "role": "coder", "target_files": ["x.py"]}],
        )
        pkt = cs.fetch_swarm_packet_data(self.ws_a, "t-b1")
        pkt_text = format_swarm_packet_text(pkt)
        self.assertIn("Avoid sqlite-vec AVX2 SIGILL", pkt_text)
        self.assertIn("Unresolved challenge", pkt_text)

        bin_fetch = Path(__file__).resolve().parents[1] / "bin" / "cs_fetch.py"
        proc = subprocess.run(
            [sys.executable, str(bin_fetch), "--workspace", str(self.ws_a), "swarm-packet", "t-b1"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Verified Research Context", proc.stdout)
        self.assertIn("Avoid sqlite-vec AVX2 SIGILL", proc.stdout)

    def test_cross_session_discovery_project_routing_and_global_fallback(self):
        env = {"CLEARSET_HUB_DB": str(self.hub_db), GLOBAL_BOARDS_DB_ENV: str(self.global_db)}
        with mock.patch.dict(os.environ, env):
            b_a = cs.start_research_board(self.ws_a, "Alpha topic", mode="thesis")
            cs.start_research_board(self.ws_b, "Beta topic", mode="startup")
            b_s = cs.start_research_board(self.scratch, "Scratch topic", mode="general")

            self.assertFalse(b_s["workspace_scoped"])
            self.assertFalse((self.scratch / ".cs").exists())

            all_boards = cs.list_research_boards(self.ws_b, include_all=True, status="open")
            queries = {b["query"] for b in all_boards}
            self.assertEqual(queries, {"Alpha topic", "Beta topic", "Scratch topic"})

            resolved = cs.resolve_project_workspace("proj_alpha", self.ws_b)
            self.assertEqual(resolved, self.ws_a.resolve())
            cs.post_board_message(
                resolved, b_a["board_id"], "beta-main", "NOTE", "Cross-tmux insight from beta."
            )
            alpha_read = cs.read_research_board(self.ws_a, b_a["board_id"])
            self.assertTrue(any(p["from_agent"] == "beta-main" for p in alpha_read["posts"]))

            ctx = cs.gather_research_context(self.ws_b, "topic", limit=5)
            self.assertGreaterEqual(len(ctx["active_boards"]), 2)

    def test_continuity_surfaces_open_boards_and_clears_when_finalized(self):
        env = {"CLEARSET_HUB_DB": str(self.hub_db), GLOBAL_BOARDS_DB_ENV: str(self.global_db)}
        with mock.patch.dict(os.environ, env):
            started = cs.start_research_board(self.ws_a, "Open board visibility test")
            cs.post_board_message(self.ws_a, started["board_id"], "scout-1", "STATUS", "Searching online")
            cont = collect_workspace_continuity(self.ws_a, hub_db_path=self.hub_db)
            self.assertEqual(len(cont["open_boards"]), 1)
            block = format_continuity_block(cont)
            self.assertIn("Active research debate boards", block)

            cs.finalize_research_board(self.ws_a, started["board_id"], "Done")
            cont_after = collect_workspace_continuity(self.ws_a, hub_db_path=self.hub_db)
            self.assertEqual(cont_after["open_boards"], [])
            self.assertEqual(format_continuity_block(cont_after), "")

    def test_mcp_cli_concurrent_wal_and_workflow_debate_hooks(self):
        tool_names = {t["name"] for t in TOOLS}
        for name in (
            "cs_research_board_start",
            "cs_research_board_post",
            "cs_research_board_read",
            "cs_research_board_list",
            "cs_research_board_finalize",
        ):
            self.assertIn(name, tool_names)

        env = {"CLEARSET_HUB_DB": str(self.hub_db), GLOBAL_BOARDS_DB_ENV: str(self.global_db)}
        with mock.patch.dict(os.environ, env):
            st = handle_tool_call(
                "cs_research_board_start",
                {"workspace": str(self.ws_a), "query": "Concurrent WAL debate", "participants": ["a", "b"]},
            )
            bid = st["board_id"]
            errors = []

            def worker(idx):
                try:
                    cs.post_board_message(self.ws_a, bid, f"scout-{idx}", "EVIDENCE", f"Finding {idx}")
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            self.assertEqual(errors, [])

            listed = handle_tool_call(
                "cs_research_board_list", {"workspace": str(self.ws_b), "include_all": True}
            )
            self.assertTrue(any(b["board_id"] == bid and b["post_count"] == 6 for b in listed))
            read_via_proj = handle_tool_call(
                "cs_research_board_read", {"workspace": str(self.ws_b), "project": "proj_alpha", "board_id": bid}
            )
            self.assertEqual(read_via_proj["total_posts"], 6)
            fin = handle_tool_call(
                "cs_research_board_finalize",
                {"workspace": str(self.ws_b), "project": "proj_alpha", "board_id": bid, "summary": "All 6 converged"},
            )
            self.assertEqual(fin["status"], "finalized")

        parsed = _build_parser().parse_args(
            ["--workspace", str(self.ws_b), "board", "read", "1", "--project", "proj_alpha", "--for", "docs"]
        )
        self.assertEqual(parsed.cmd, "board")
        self.assertEqual(parsed.board_cmd, "read")
        self.assertEqual(parsed.project, "proj_alpha")
        self.assertEqual(parsed.for_agent, "docs")

        wf_path = Path(__file__).resolve().parents[1] / "skills" / "cs-research" / "deep_research_workflow.py"
        src = wf_path.read_text(encoding="utf-8")
        compile(src, str(wf_path), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        for token in ("board", "CHALLENGE", "REBUTTAL", "CONCESSION", "finalize", "unanswered_challenges", "BudgetExceeded"):
            self.assertIn(token, src)


if __name__ == "__main__":
    unittest.main()
