"""
Unit tests for ClearSet Deep Research & Academic Literature Discovery (clearset.research & MCP).
"""

import ast
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import clearset as cs
from clearset.engine import detect_language, infer_tags, parse_generic_file
from clearset.fetch import format_swarm_packet_text
from clearset.mcp import handle_tool_call, TOOLS
from clearset.research import _score_local_candidate


SAMPLE_ARXIV_ATOM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2504.12345v1</id>
    <published>2025-04-15T12:00:00Z</published>
    <title>Adversarial Facial Cloaking on Mobile Edge TPUs</title>
    <summary>We propose a 2D CNN generator quantized to int8 for zero-copy Edge TPU execution.</summary>
    <author><name>Alice Chen</name></author>
    <author><name>Bob Martinez</name></author>
    <link href="http://arxiv.org/pdf/2504.12345v1" rel="related" type="application/pdf" title="pdf"/>
  </entry>
</feed>
"""


SAMPLE_GEMINI_COMPLETED = {
    "id": "v1_test123",
    "status": "completed",
    "steps": [
        {"type": "thought", "content": "Checking primary docs"},
        {
            "type": "model_output",
            "content": [
                {
                    "type": "text",
                    "text": "Verified int8 QAT outperforms PTQ on depthwise CNNs.",
                    "annotations": [
                        {
                            "type": "url_citation",
                            "title": "AI Edge Docs",
                            "url": "https://ai.google.dev/edge",
                        }
                    ],
                }
            ],
        },
    ],
    "usage": {"total_tokens": 4200},
}


class TestClearSetResearch(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name)

        self.papers_dir = self.workspace / "papers"
        self.papers_dir.mkdir(parents=True, exist_ok=True)
        self.note_file = self.papers_dir / "litert_quantization_notes.md"
        self.note_file.write_text(
            "# LiteRT Quantization Notes\n"
            "Using ai-edge-quantizer for int8 PTQ on 2D CNN generators with AHardwareBuffer zero-copy.\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_parse_arxiv_atom_xml(self):
        papers = cs.parse_arxiv_atom_xml(SAMPLE_ARXIV_ATOM_XML)
        self.assertEqual(len(papers), 1)
        paper = papers[0]
        self.assertEqual(paper["arxiv_id"], "2504.12345v1")
        self.assertEqual(paper["year"], "2025")
        self.assertEqual(paper["authors"], ["Alice Chen", "Bob Martinez"])
        self.assertIn("Adversarial Facial Cloaking", paper["title"])
        self.assertIn("@article{chen2025250412", paper["bibtex"])

    def test_reconstruct_openalex_abstract_and_response(self):
        inverted = {
            "Quantized": [0],
            "adversarial": [1],
            "cloaking": [2],
            "on": [3],
            "NPU": [4],
            "hardware.": [5],
        }
        text = cs.reconstruct_openalex_abstract(inverted)
        self.assertEqual(text, "Quantized adversarial cloaking on NPU hardware.")

        payload = {
            "results": [
                {
                    "id": "https://openalex.org/W12345",
                    "doi": "https://doi.org/10.1000/test.2026",
                    "display_name": "Edge NPU Perturbation Synthesis",
                    "publication_year": 2026,
                    "cited_by_count": 42,
                    "authorships": [{"author": {"display_name": "Alice Chen"}}],
                    "open_access": {"oa_url": "https://example.org/paper.pdf"},
                    "abstract_inverted_index": inverted,
                }
            ]
        }
        works = cs.parse_openalex_response(payload)
        self.assertEqual(len(works), 1)
        self.assertEqual(works[0]["cited_by_count"], 42)
        self.assertEqual(works[0]["authors"], ["Alice Chen"])
        self.assertEqual(
            works[0]["abstract"], "Quantized adversarial cloaking on NPU hardware."
        )

    def test_local_papers_and_deep_research_synthesis(self):
        local_hits = cs.search_local_papers(
            self.workspace, "AHardwareBuffer int8 quantizer", max_results=5
        )
        self.assertGreaterEqual(len(local_hits), 1)
        self.assertIn("litert_quantization_notes.md", local_hits[0]["file"])

        out_md = self.workspace / "docs" / "synthesis.md"
        bundle = cs.run_local_deep_research(
            workspace=self.workspace,
            query="AHardwareBuffer int8 quantizer",
            max_results=5,
            include_arxiv=False,
            include_openalex=False,
            record_to_db=True,
            output_path=str(out_md),
        )
        self.assertIsNotNone(bundle["logged_learning_id"])
        self.assertTrue(out_md.exists())
        self.assertIn("ClearSet Deep Research Synthesis", bundle["markdown"])

        # Verify MCP tool handler integration
        tool_names = {t["name"] for t in TOOLS}
        self.assertIn("cs_research_arxiv", tool_names)
        self.assertIn("cs_research_openalex", tool_names)
        self.assertIn("cs_research_local", tool_names)
        self.assertIn("cs_deep_research", tool_names)

        mcp_res = handle_tool_call(
            "cs_deep_research",
            {
                "query": "AHardwareBuffer int8",
                "include_arxiv": False,
                "include_openalex": False,
                "workspace": str(self.workspace),
            },
        )
        self.assertGreaterEqual(len(mcp_res["local_papers"]), 1)

    def test_word_boundary_tags_and_kotlin_markdown_parsing(self):
        false_hit_tags = {
            t["tag_name"]
            for t in infer_tags(
                "papers/Customized Unauthorized Localized Models.md", [], "markdown"
            )
        }
        self.assertEqual(false_hit_tags, set())

        true_hit_tags = {
            t["tag_name"]
            for t in infer_tags("src/zed_camera/ros2_node.py", [], "python")
        }
        self.assertIn("robotics", true_hit_tags)

        self.assertEqual(detect_language(".kt"), "kotlin")
        kt_syms, _, _ = parse_generic_file(
            Path("ZeroCopyNpuPipeline.kt"),
            "class ZeroCopyNpuPipeline {\n  suspend fun runFrame(buf: Int): Boolean { return true }\n}\n",
            "kotlin",
        )
        self.assertEqual([s["name"] for s in kt_syms], ["ZeroCopyNpuPipeline", "runFrame"])

        md_syms, _, _ = parse_generic_file(
            Path("advcloak.md"),
            "---\nid: advcloak\nrole: defender\n---\n# AdvCloak\n## Loss Function\n",
            "markdown",
        )
        self.assertEqual([s["name"] for s in md_syms], ["advcloak", "AdvCloak", "Loss Function"])

    def test_markdown_frontmatter_lists_and_section_body_fts(self):
        sample_md = (
            "---\n"
            "id: advcloak\n"
            "role: defender\n"
            "tested_attackers:\n"
            "- arcface\n"
            "- aws_rekognition\n"
            "headline_metrics:\n"
            "  psr: 94.2%\n"
            "---\n"
            "# AdvCloak\n"
            "Overview text for AdvCloak.\n"
            "## How It Works\n"
            "Uses a feedforward generator trained with subspace perturbation loss.\n"
            "```bash\n"
            "# fake heading inside code fence\n"
            "echo run\n"
            "```\n"
            "## Borrowable Ideas\n"
            "Differentiable JPEG simulation plus interpolation smoothing.\n"
        )
        syms, _, file_doc = parse_generic_file(Path("advcloak.md"), sample_md, "markdown")
        by_name = {s["name"]: s for s in syms}
        self.assertEqual(
            [s["name"] for s in syms],
            ["advcloak", "AdvCloak", "How It Works", "Borrowable Ideas"],
        )
        self.assertIn("tested_attackers: arcface, aws_rekognition", by_name["advcloak"]["docstring"])
        self.assertIn("headline_metrics: psr: 94.2%", by_name["advcloak"]["docstring"])
        self.assertEqual(file_doc, by_name["advcloak"]["docstring"])
        self.assertEqual(by_name["How It Works"]["line_start"], 12)
        self.assertEqual(by_name["How It Works"]["line_end"], 17)
        self.assertIn("subspace perturbation loss", by_name["How It Works"]["docstring"])
        self.assertEqual(by_name["Borrowable Ideas"]["line_start"], 18)
        self.assertEqual(by_name["Borrowable Ideas"]["line_end"], 19)
        self.assertIn("interpolation smoothing", by_name["Borrowable Ideas"]["docstring"])

        # End-to-end sync + FTS5 lookup
        cs.init_turns_db(cs.get_turns_db_path(self.workspace))
        cs.init_codebase_db(cs.get_codebase_db_path(self.workspace))
        card = self.workspace / "advcloak.md"
        card.write_text(sample_md, encoding="utf-8")
        cs.map_codebase(self.workspace, incremental=False)

        fm_res = cs.query_codebase(self.workspace, fts="aws_rekognition")
        self.assertTrue(any(h["symbol_name"] == "advcloak" for h in fm_res))
        sec_res = cs.query_codebase(self.workspace, fts="interpolation")
        self.assertTrue(any(h["symbol_name"] == "Borrowable Ideas" for h in sec_res))

    def test_pdf_content_scanned_without_filename_match(self):
        dummy_pdf = self.papers_dir / "opaque_id_1234.pdf"
        dummy_pdf.write_bytes(b"%PDF-1.4\n")
        with mock.patch(
            "clearset.research._extract_pdf_snippet",
            return_value="Differentiable Haar wavelet cloaking survives JPEG compression.",
        ):
            hit = _score_local_candidate(
                dummy_pdf, "papers/opaque_id_1234.pdf", ["wavelet", "jpeg"]
            )
        self.assertIsNotNone(hit)
        self.assertGreaterEqual(hit["score"], 2)

    def test_gemini_interactions_rest_steps_polling_and_persistence(self):
        calls = []

        def fake_req(method, url, api_key, payload=None, timeout=30):
            calls.append((method, url, payload))
            if method == "POST" and url.endswith("/v1beta/interactions"):
                return {"id": "interactions/v1_test123", "status": "in_progress"}
            if method == "GET" and len(calls) == 2:
                return {"id": "v1_test123", "status": "in_progress"}
            return SAMPLE_GEMINI_COMPLETED

        with mock.patch("clearset.gemini_research._interactions_request", side_effect=fake_req):
            with mock.patch("clearset.gemini_research.time.sleep"):
                res = cs.run_gemini_deep_research(
                    prompt="Compare int8 PTQ vs QAT",
                    options={"api_key": "fake-key", "workspace": self.workspace, "record_to_db": True},
                    poll_interval=1,
                    timeout=30,
                )

        self.assertEqual(res["status"], "COMPLETED")
        self.assertIn("Verified int8 QAT", res["report"])
        self.assertEqual(res["citations"][0]["url"], "https://ai.google.dev/edge")
        self.assertEqual(calls[0][2]["agent_config"]["type"], "deep-research")
        self.assertTrue(calls[1][1].endswith("/v1beta/interactions/v1_test123"))
        self.assertIsNotNone(res.get("research_run_id"))
        self.assertIsNone(res.get("output_file"))
        saved = cs.get_research_run(self.workspace, res["research_run_id"])
        self.assertIn("https://ai.google.dev/edge", saved["sources"])

    def test_gemini_collaborative_planning_timeout_cancel_and_missing_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            unavail = cs.run_gemini_deep_research("topic")
        self.assertEqual(unavail["status"], "UNAVAILABLE")
        self.assertEqual(cs.normalize_interaction_id("interactions/v1_xyz"), "v1_xyz")

        # Collaborative planning turn returning requires_action -> PLAN_READY
        def fake_plan_req(method, url, api_key, payload=None, timeout=30):
            if method == "POST":
                self.assertTrue(payload["agent_config"]["collaborative_planning"])
                self.assertEqual(payload["previous_interaction_id"], "v1_prev")
                return {"id": "v1_plan", "status": "in_progress"}
            return {
                "id": "v1_plan",
                "status": "requires_action",
                "steps": [{"type": "model_output", "content": [{"type": "text", "text": "Plan step 1"}]}],
            }

        with mock.patch("clearset.gemini_research._interactions_request", side_effect=fake_plan_req):
            with mock.patch("clearset.gemini_research.time.sleep"):
                plan_res = cs.run_gemini_deep_research(
                    "Refine plan",
                    collaborative_planning=True,
                    options={"api_key": "fake-key", "previous_interaction_id": "v1_prev"},
                )
        self.assertEqual(plan_res["status"], "PLAN_READY")
        self.assertEqual(plan_res["report"], "Plan step 1")

        # Timeout triggers POST .../cancel
        cancelled_urls = []

        def fake_timeout_req(method, url, api_key, payload=None, timeout=30):
            if method == "POST" and url.endswith("/cancel"):
                cancelled_urls.append(url)
                return {"status": "cancelled"}
            if method == "POST":
                return {"id": "v1_hang", "status": "in_progress"}
            return {"id": "v1_hang", "status": "in_progress"}

        with mock.patch("clearset.gemini_research._interactions_request", side_effect=fake_timeout_req):
            with mock.patch("clearset.gemini_research.time.sleep"):
                with mock.patch("clearset.gemini_research.time.time", side_effect=[0.0, 0.5, 99.0]):
                    to_res = cs.run_gemini_deep_research(
                        "Long query", timeout=10, options={"api_key": "fake-key"}
                    )
        self.assertEqual(to_res["status"], "TIMEOUT")
        self.assertTrue(to_res["cancelled"])
        self.assertTrue(any(u.endswith("/v1_hang/cancel") for u in cancelled_urls))

    def test_research_store_context_swarm_packet_and_resume_compactness(self):
        cs.init_turns_db(cs.get_turns_db_path(self.workspace))
        cs.init_codebase_db(cs.get_codebase_db_path(self.workspace))
        cs.map_codebase(self.workspace, incremental=False)

        rec = cs.record_research_run(
            workspace=self.workspace,
            query="Gemini Interactions API schema",
            summary="Use steps[] instead of removed outputs[] and cancel on timeout.",
            backend="workflow",
            details={
                "findings": ["June 8 2026 removed outputs[]"],
                "constraints": ["Do not use deep-research-pro-preview-12-2025 (shut down Oct 2026)"],
                "sources": ["https://ai.google.dev/gemini-api/docs/interactions"],
                "files": ["clearset/gemini_research.py"],
            },
        )
        self.assertGreater(rec["run_id"], 0)
        self.assertIsNotNone(rec["learning_id"])

        runs = cs.list_research_runs(self.workspace, limit=5)
        self.assertEqual(len(runs), 1)
        self.assertIn("Do not use deep-research-pro-preview-12-2025", runs[0]["constraints"][0])

        ctx = cs.gather_research_context(self.workspace, "litert", limit=5)
        self.assertTrue(ctx["codebase_indexed"])
        self.assertGreaterEqual(len(ctx["codebase_symbols"]), 1)
        self.assertEqual(len(ctx["prior_research_runs"]), 1)

        # Verify swarm-packet automatically inherits research_context
        cs.swarm_dispatch(
            workspace=self.workspace,
            session_id="test-sess",
            milestone="M007",
            phase="01",
            topology="scatter_gather",
            tasks_data=[{"task_id": "t-1", "title": "Implement client", "role": "coder", "target_files": ["a.py"]}],
        )
        pkt = cs.fetch_swarm_packet_data(self.workspace, "t-1")
        self.assertEqual(len(pkt["research_context"]), 1)
        pkt_txt = format_swarm_packet_text(pkt)
        self.assertIn("Verified Research Context", pkt_txt)
        self.assertIn("Do not use deep-research-pro-preview-12-2025", pkt_txt)

        # Verify RESUME HERE.md stays compact (1-line pointer only)
        resume_file = cs.create_checkpoint(self.workspace, "M007", "01", "1.1", "Next")
        resume_txt = resume_file.read_text(encoding="utf-8")
        self.assertIn(f"cs-research show {rec['run_id']}", resume_txt)
        self.assertNotIn("Do not use deep-research-pro-preview-12-2025", resume_txt)

    def test_hn_algolia_and_new_mcp_tools(self):
        fake_hn = json.dumps(
            {
                "hits": [
                    {
                        "objectID": "42001",
                        "title": "SQLite FTS5 Hybrid Search Notes",
                        "url": "https://example.com/fts5",
                        "author": "pg",
                        "points": 215,
                        "num_comments": 88,
                        "created_at": "2026-10-01T12:00:00Z",
                    }
                ]
            }
        ).encode("utf-8")

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch("urllib.request.urlopen", return_value=FakeResp(fake_hn)):
            hits = cs.search_hn("sqlite fts5", max_results=3)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["points"], 215)
        self.assertEqual(hits[0]["hn_url"], "https://news.ycombinator.com/item?id=42001")

        tool_names = {t["name"] for t in TOOLS}
        for expected in ("cs_research_hn", "cs_research_context", "cs_research_record"):
            self.assertIn(expected, tool_names)

        rec_res = handle_tool_call(
            "cs_research_record",
            {
                "workspace": str(self.workspace),
                "query": "MCP test query",
                "summary": "Compact summary",
                "constraints": ["Avoid blocking calls"],
            },
        )
        self.assertGreater(rec_res["run_id"], 0)
        ctx_res = handle_tool_call(
            "cs_research_context", {"workspace": str(self.workspace), "query": "MCP test"}
        )
        self.assertEqual(len(ctx_res["prior_research_runs"]), 1)

    def test_deep_research_workflow_script_compiles_with_top_level_await(self):
        wf_path = Path(__file__).resolve().parents[1] / "skills" / "cs-research" / "deep_research_workflow.py"
        self.assertTrue(wf_path.exists())
        src = wf_path.read_text(encoding="utf-8")
        compile(src, str(wf_path), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        for token in ("with_budget", "BudgetExceeded", "parallel", "cs-research", "record", "startup", "thesis", "has_clearset"):
            self.assertIn(token, src)

    def test_cli_preserves_leading_workspace_flag(self):
        from clearset.research import _build_parser

        parsed = _build_parser().parse_args(["--workspace", "/tmp/my_repo", "context", "yolo"])
        self.assertEqual(parsed.workspace, "/tmp/my_repo")
        self.assertEqual(parsed.cmd, "context")
        parsed_rec = _build_parser().parse_args(["--workspace", "/tmp/my_repo", "record", "--stdin-json"])
        self.assertEqual(parsed_rec.workspace, "/tmp/my_repo")
        parsed_trailing = _build_parser().parse_args(["history", "--workspace", "/tmp/other_repo"])
        self.assertEqual(parsed_trailing.workspace, "/tmp/other_repo")


if __name__ == "__main__":
    unittest.main()
