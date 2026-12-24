import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from clearset.docs import (
    chunk_sections,
    docs_status,
    get_docs_db_path,
    index_documents,
    init_docs_db,
    read_document,
    search_documents,
)


def _write_docx(path: Path, paragraphs: list) -> None:
    p_xml = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{p_xml}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", xml)


def _write_pptx(path: Path, slides: list) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for idx, text in enumerate(slides, start=1):
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                f"<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{text}</a:t></a:r></a:p>"
                "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
            )
            zf.writestr(f"ppt/slides/slide{idx}.xml", xml)


class TestDocs(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name)
        (self.ws / ".cs").mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_chunk_sections_overlap_and_bounds(self):
        long_text = ("alpha beta gamma delta epsilon. " * 140).strip()
        chunks = chunk_sections(
            [{"page_start": 3, "page_end": 3, "heading": "Page 3", "text": long_text}],
            max_chunk_chars=600,
            overlap=100,
        )
        self.assertGreater(len(chunks), 3)
        self.assertTrue(all(c["page_start"] == 3 and c["page_end"] == 3 for c in chunks))
        self.assertTrue(all(len(c["content"]) <= 600 for c in chunks))

    def test_index_markdown_docx_pptx_ipynb_and_fts_integrity(self):
        notes = self.ws / "notes"
        notes.mkdir()
        (notes / "defense.md").write_text(
            "# Overview\nIntro text.\n```python\n# not a heading\nx = 1\n```\n"
            "## Spectral Cloaking\nHaar wavelet perturbation preserves perceptual similarity.\n",
            encoding="utf-8",
        )
        _write_docx(notes / "proposal.docx", ["Adversarial privacy protection for mobile uploads."])
        _write_pptx(notes / "deck.pptx", ["Slide one intro", "Differential JPEG compression ablation"])
        (notes / "exp.ipynb").write_text(
            json.dumps({"cells": [{"cell_type": "markdown", "source": ["Notebook LPIPS evaluation"]}]}),
            encoding="utf-8",
        )
        (notes / "bad.docx").write_bytes(b"not-a-zip")

        res = index_documents(self.ws)
        self.assertEqual(res["indexed"], 4)
        self.assertEqual(res["failed"], 1)
        self.assertGreaterEqual(res["total_chunks"], 5)

        # Second pass skips unchanged files via mtime_ns + size_bytes (all 5 including bad.docx)
        res2 = index_documents(self.ws)
        self.assertEqual(res2["indexed"], 0)
        self.assertEqual(res2["skipped"], 5)

        # Search across docx, pptx, md, ipynb
        md_hits = search_documents(self.ws, "Haar wavelet")
        self.assertEqual(md_hits["results"][0]["rel_path"], "notes/defense.md")
        self.assertEqual(md_hits["results"][0]["heading"], "Spectral Cloaking")

        pptx_hits = search_documents(self.ws, "ablation", ext="pptx")
        self.assertEqual(len(pptx_hits["results"]), 1)
        self.assertEqual(pptx_hits["results"][0]["page_start"], 2)

        docx_hits = search_documents(self.ws, "mobile uploads", path_prefix="notes/")
        self.assertEqual(docx_hits["results"][0]["rel_path"], "notes/proposal.docx")

        # Update + prune keeps FTS5 consistent
        (notes / "proposal.docx").unlink()
        (notes / "defense.md").write_text("# Overview\nUpdated spectral cloak details.\n", encoding="utf-8")
        res3 = index_documents(self.ws)
        self.assertEqual(res3["indexed"], 1)
        self.assertEqual(res3["pruned"], 1)

        conn = init_docs_db(get_docs_db_path(self.ws))
        try:
            conn.execute("INSERT INTO doc_chunks_fts(doc_chunks_fts) VALUES('integrity-check')")
        finally:
            conn.close()

    def test_pdf_pages_timeout_and_empty_text(self):
        (self.ws / "paper.pdf").write_bytes(b"%PDF-1.4\n")
        (self.ws / "slow.pdf").write_bytes(b"%PDF-1.4\n")
        (self.ws / "scan.pdf").write_bytes(b"%PDF-1.4\n")

        def fake_run(cmd, **_kwargs):
            target = Path(cmd[1]).name
            if target == "paper.pdf":
                return subprocess.CompletedProcess(cmd, 0, stdout="First page abstract.\f\fThird page Fourier proof.\f", stderr="")
            if target == "slow.pdf":
                raise subprocess.TimeoutExpired(cmd, 5)
            return subprocess.CompletedProcess(cmd, 0, stdout="\f\f", stderr="")

        with mock.patch("clearset.doc_extract.shutil.which", return_value="/usr/bin/pdftotext"), mock.patch(
            "clearset.doc_extract.subprocess.run", side_effect=fake_run
        ):
            res = index_documents(self.ws, pdf_timeout=5)

        self.assertEqual(res["indexed"], 1)
        self.assertEqual(res["timeout"], 1)
        self.assertEqual(res["empty_text"], 1)

        hits = search_documents(self.ws, "Fourier proof")
        self.assertEqual(len(hits["results"]), 1)
        self.assertEqual(hits["results"][0]["page_start"], 3)

        page_read = read_document(self.ws, "paper.pdf", page_start=3, page_end=3)
        self.assertIn("Fourier proof", page_read["content"])
        self.assertNotIn("First page", page_read["content"])

        bad_read = read_document(self.ws, "../etc/passwd")
        self.assertIn("error", bad_read)

        stat = docs_status(self.ws)
        self.assertEqual(stat["total_docs"], 3)
        self.assertEqual(stat["by_status"]["timeout"], 1)
        self.assertEqual(stat["by_status"]["empty_text"], 1)

    def test_malformed_notebook_encrypted_docx_chunk_validation_and_cli(self):
        import io
        import sys
        from contextlib import redirect_stdout
        from clearset.docs_cli import main as docs_main
        from clearset.engine import main as cs_main

        (self.ws / "null_cells.ipynb").write_text('{"cells": null}', encoding="utf-8")
        enc_docx = self.ws / "encrypted.docx"
        with zipfile.ZipFile(enc_docx, "w") as zf:
            zf.writestr("word/document.xml", "<w:document/>")
            info = zf.getinfo("word/document.xml")
            info.flag_bits |= 0x1  # trigger encrypted-entry RuntimeError on read

        # Re-write with encrypted flag via raw ZipInfo
        with zipfile.ZipFile(enc_docx, "w") as zf:
            zi = zipfile.ZipInfo("word/document.xml")
            zi.flag_bits |= 0x1
            zf.writestr(zi, b"encrypted")

        res = index_documents(self.ws)
        self.assertEqual(res["failed"], 2)
        with self.assertRaises(ValueError):
            chunk_sections([{"page_start": 1, "page_end": 1, "heading": "H", "text": "abc"}], max_chunk_chars=0)

        # CLI regression: `cs docs --json status` and `cs-docs --workspace ... --json status`
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["cs", "--workspace", str(self.ws), "docs", "--json", "status"]), redirect_stdout(buf):
            cs_main()
        parsed = json.loads(buf.getvalue())
        self.assertTrue(parsed["exists"])

        buf2 = io.StringIO()
        with mock.patch.object(sys, "argv", ["cs-docs", "--workspace", str(self.ws), "--json", "status"]), redirect_stdout(buf2):
            docs_main()
        parsed2 = json.loads(buf2.getvalue())
        self.assertEqual(parsed2["total_docs"], 2)

    def test_mcp_docs_tools_log_turn_and_research_fast_path(self):
        from clearset.engine import get_turns_db_path, init_turns_db
        from clearset.mcp import handle_tool_call
        from clearset.research import search_local_papers

        init_turns_db(get_turns_db_path(self.ws))
        paper_md = self.ws / "notes.md"
        paper_md.write_text("# Wavelet Guard\nHaar subspace filtering blocks adversarial noise.\n", encoding="utf-8")

        # Unindexed fallback still works
        unindexed = search_local_papers(self.ws, "Haar subspace")
        self.assertEqual(len(unindexed), 1)
        self.assertNotIn("source", unindexed[0])

        # MCP cs_docs_index -> cs_docs_search -> cs_docs_read -> cs_docs_status
        idx_res = handle_tool_call("cs_docs_index", {"workspace": str(self.ws)})
        self.assertEqual(idx_res["indexed"], 1)

        srch_res = handle_tool_call("cs_docs_search", {"workspace": str(self.ws), "query": "Haar subspace"})
        self.assertEqual(srch_res["results"][0]["rel_path"], "notes.md")

        read_res = handle_tool_call("cs_docs_read", {"workspace": str(self.ws), "path": "notes.md"})
        self.assertIn("Haar subspace filtering", read_res["content"])

        stat_res = handle_tool_call("cs_docs_status", {"workspace": str(self.ws)})
        self.assertEqual(stat_res["total_docs"], 1)

        # Latent cs_log_turn fix (`files` instead of `files_touched`)
        log_res = handle_tool_call(
            "cs_log_turn",
            {"workspace": str(self.ws), "description": "Indexed docs", "files": ["notes.md"]},
        )
        self.assertEqual(log_res["status"], "ok")

        # Indexed fast-path in research.search_local_papers
        indexed_hits = search_local_papers(self.ws, "Haar subspace")
        self.assertEqual(indexed_hits[0]["source"], "docs_index")
        self.assertEqual(indexed_hits[0]["file"], "notes.md")


if __name__ == "__main__":
    unittest.main()
