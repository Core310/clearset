"""
Unit tests for ClearSet Global Context Hub (cs hub), transcript scrubbing,
project/coursework discovery, pinned notes, and MCP/CLI resume routing.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import clearset as cs
from clearset.mcp import TOOLS, handle_tool_call


class TestClearSetContextHub(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.gh_root = self.root / "gh"
        self.courses_root = self.root / "courses"
        self.brain_dir = self.root / "brain"
        self.hub_db = self.root / "context_hub.db"

        self.proj_active = self.gh_root / "homelab"
        (self.proj_active / ".cs").mkdir(parents=True)
        (self.proj_active / "RESUME HERE.md").write_text(
            "# CLEARSET RESUME HERE\n"
            "- **MILESTONE**: M002: Media Stack\n"
            "- **Phase**: Phase 1\n"
            "- **Task**: Task 1.2\n"
            "- **Next Todo**: Verify Traefik TLS routes\n"
            "- **Checkpoint Timestamp**: 2026-12-02T10:00:00Z\n",
            encoding="utf-8",
        )

        self.proj_old = self.gh_root / "sequoiacap-pokebot"
        (self.proj_old / ".cs").mkdir(parents=True)
        (self.proj_old / "RESUME HERE.md").write_text(
            "# CLEARSET RESUME HERE\n"
            "- **MILESTONE**: M001: Blotto\n"
            "- **Next Todo**: Old solver sweep\n"
            "- **Checkpoint Timestamp**: 2026-11-09T12:00:00Z\n",
            encoding="utf-8",
        )

        self.course_dir = self.courses_root / "capstone_software_engineering"
        (self.course_dir / ".cs").mkdir(parents=True)
        (self.course_dir / "RESUME HERE.md").write_text(
            "# CLEARSET RESUME HERE\n"
            "- **MILESTONE**: M003: Poster\n"
            "- **Next Todo**: Finalize capstone academic poster layout\n"
            "- **Checkpoint Timestamp**: 2026-12-02T18:00:00Z\n",
            encoding="utf-8",
        )

        self.wgs_dir = self.courses_root / "gender_and_global_politics"
        (self.wgs_dir / ".cs").mkdir(parents=True)
        (self.wgs_dir / "RESUME HERE.md").write_text(
            "# CLEARSET RESUME HERE\n"
            "- **MILESTONE**: M002: Readings\n"
            "- **Next Todo**: Draft response paper\n"
            "- **Checkpoint Timestamp**: 2026-12-01T18:00:00Z\n",
            encoding="utf-8",
        )

        self.manifest = self.courses_root / ".manifest.json"
        self.manifest.write_text(
            json.dumps({
                "101": {
                    "filename": "capstone_rubric.pdf",
                    "local_path": str(self.course_dir / "docs" / "capstone_rubric.pdf"),
                    "updated_at": "2026-12-01T10:00:00Z",
                }
            }),
            encoding="utf-8",
        )

        self.conv_id = "7fbdfe13-69f9-42e9-94b3-174d099cf6e7"
        logs_dir = self.brain_dir / self.conv_id / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True)
        (self.brain_dir / self.conv_id / "gear_notes.md").write_text(
            "# Helmet Notes\nCompare Shoei RF-1400 vs HJC RPHA 12\n", encoding="utf-8"
        )
        rows = [
            {
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "created_at": "2026-11-29T18:09:24Z",
                "content": "<USER_REQUEST>\n/cs-resume back to motorcycle gear on wish list, Shoei Z-8 alternatives in US\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nCurrent time\n</ADDITIONAL_METADATA>",
            },
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "GENERIC",
                "created_at": "2026-11-29T18:09:30Z",
                "content": "RAW_TOOL_DUMP_SHOULD_NOT_INDEX_XYZ123",
                "thinking": "INTERNAL_THINKING_SHOULD_NOT_INDEX",
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-11-29T18:09:40Z",
                "content": "The Shoei RF-1400 is the exact US market counterpart to the Shoei Z-8.",
            },
            {
                "step_index": 3,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "created_at": "2026-11-29T18:10:00Z",
                "content": "<USER_REQUEST>\n/cs-clear\n</USER_REQUEST>",
            },
        ]
        (logs_dir / "transcript.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
        )

        self._prev_db = os.environ.get("CLEARSET_HUB_DB")
        self._prev_roots = os.environ.get("CLEARSET_HUB_ROOTS")
        self._prev_brain = os.environ.get("CLEARSET_BRAIN_DIR")
        os.environ["CLEARSET_HUB_DB"] = str(self.hub_db)
        os.environ["CLEARSET_HUB_ROOTS"] = os.pathsep.join([str(self.gh_root), str(self.courses_root)])
        os.environ["CLEARSET_BRAIN_DIR"] = str(self.brain_dir)

    def tearDown(self):
        for key, prev in (
            ("CLEARSET_HUB_DB", self._prev_db),
            ("CLEARSET_HUB_ROOTS", self._prev_roots),
            ("CLEARSET_BRAIN_DIR", self._prev_brain),
        ):
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev
        self.temp_dir.cleanup()

    def test_transcript_scrubbing_and_thread_reader(self):
        cs.sync_hub(
            db_path=self.hub_db,
            roots=[(self.gh_root, 1, "project"), (self.courses_root, 1, "course")],
            brain_dir=self.brain_dir,
            manifest_path=self.manifest,
            fetch_titles=False,
        )
        hit = cs.hub_search("Shoei Z-8", scope="threads", db_path=self.hub_db, sync=False)
        self.assertEqual(hit["count"], 1)
        self.assertIn("motorcycle gear", hit["results"][0]["intent"])

        noise = cs.hub_search("RAW_TOOL_DUMP_SHOULD_NOT_INDEX_XYZ123", db_path=self.hub_db, sync=False)
        self.assertEqual(noise["count"], 0)

        summary = cs.hub_thread("7fbdfe13", mode="summary", db_path=self.hub_db, sync=False)
        self.assertIn("gear_notes.md", summary.get("artifacts", []))
        self.assertNotIn("/cs-clear", summary["last_user_intent"])

        tail = cs.hub_thread("7fbdfe13", mode="tail", limit=2, db_path=self.hub_db, sync=False)
        self.assertEqual(len(tail["turns"]), 2)
        self.assertEqual(tail["turns"][0]["role"], "user")
        self.assertEqual(tail["turns"][1]["role"], "model")

    def test_project_discovery_and_deprecated_filtering(self):
        cs.sync_hub(
            db_path=self.hub_db,
            roots=[(self.gh_root, 1, "project"), (self.courses_root, 1, "course")],
            brain_dir=self.brain_dir,
            manifest_path=self.manifest,
            fetch_titles=False,
        )
        cs.hub_manage_project(str(self.proj_old), status="deprecated", db_path=self.hub_db)
        # Re-sync must preserve user-set deprecated status
        cs.sync_hub(
            db_path=self.hub_db,
            roots=[(self.gh_root, 1, "project"), (self.courses_root, 1, "course")],
            brain_dir=self.brain_dir,
            manifest_path=self.manifest,
            fetch_titles=False,
        )
        board = cs.hub_resume(db_path=self.hub_db, sync=False)
        names = {p["name"] for p in board["projects"]}
        self.assertIn("homelab", names)
        self.assertIn("capstone_software_engineering", names)
        self.assertNotIn("sequoiacap-pokebot", names)

        with_dep = cs.hub_resume(include_deprecated=True, db_path=self.hub_db, sync=False)
        self.assertIn("sequoiacap-pokebot", {p["name"] for p in with_dep["projects"]})

        course_hit = cs.hub_search("capstone_rubric", scope="courses", db_path=self.hub_db, sync=False)
        self.assertEqual(course_hit["count"], 1)

    def test_pins_and_resolution(self):
        cs.hub_keep("motorcycle-gear", "Shoei RF-1400 fits Z-8 spec", kind="wishlist", db_path=self.hub_db)
        board = cs.hub_resume(db_path=self.hub_db, sync=False)
        self.assertEqual(len(board["pins"]), 1)
        self.assertIn("RF-1400", board["pins"][0]["note"])

        cs.hub_keep("motorcycle-gear", "Bought helmet", kind="wishlist", status="resolved", db_path=self.hub_db)
        board_after = cs.hub_resume(db_path=self.hub_db, sync=False)
        self.assertEqual(len(board_after["pins"]), 0)

    def test_mcp_tools_and_cli_fallback(self):
        tool_names = {t["name"] for t in TOOLS}
        for name in ("cs_hub_resume", "cs_hub_search", "cs_hub_thread", "cs_hub_keep", "cs_hub_project"):
            self.assertIn(name, tool_names)

        keep_res = handle_tool_call("cs_hub_keep", {"topic": "capstone", "note": "Poster due Friday", "workspace": str(self.root)})
        self.assertEqual(keep_res["status"], "ok")

        # Calling cs_resume from non-project root routes via hub
        res = handle_tool_call("cs_resume", {"workspace": str(self.root), "hint": "motorcycle"})
        self.assertGreaterEqual(res["count"], 1)
        self.assertIn("Matches for", res["brief_text"])

        res_board = handle_tool_call("cs_resume", {"workspace": str(self.root)})
        self.assertEqual(res_board["mode"], "board")
        self.assertTrue(res_board["needs_clarification"])
        self.assertIn("ClearSet Global Resume Board", res_board["brief_text"])

        # Course alias 'wgs' resolves confidently to gender_and_global_politics
        wgs_res = handle_tool_call("cs_resume", {"workspace": str(self.root), "hint": "wgs"})
        self.assertFalse(wgs_res["needs_clarification"])
        self.assertTrue(any(r.get("name") == "gender_and_global_politics" for r in wgs_res["results"]))

        # Unknown hint asks user for clarification instead of guessing
        unknown_res = handle_tool_call("cs_resume", {"workspace": str(self.root), "hint": "quantum_toaster"})
        self.assertTrue(unknown_res["needs_clarification"])
        self.assertGreaterEqual(len(unknown_res.get("active_projects", [])), 1)
        self.assertIn("Clarification needed", unknown_res["brief_text"])

        # Updating project tags refreshes FTS index immediately
        cs.hub_manage_project(str(self.proj_active), tags="homelab traefik customalias", db_path=self.hub_db)
        alias_res = cs.hub_resume("customalias", db_path=self.hub_db, sync=False)
        self.assertFalse(alias_res["needs_clarification"])
        self.assertEqual(alias_res["results"][0]["name"], "homelab")

        repo_root = Path(__file__).resolve().parent.parent
        proc = subprocess.run(
            [sys.executable, "-m", "clearset.engine", "--workspace", str(self.root), "resume", "capstone"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("capstone", proc.stdout.lower())


if __name__ == "__main__":
    unittest.main()
