"""
Unit tests for ClearSet Deep Research & Academic Literature Discovery (clearset.research & MCP).
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import clearset as cs
from clearset.engine import detect_language, infer_tags, parse_generic_file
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


if __name__ == "__main__":
    unittest.main()
