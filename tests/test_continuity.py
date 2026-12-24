import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import clearset as cs
from clearset.continuity import (
    collect_workspace_continuity,
    format_continuity_block,
    get_dirty_git_status,
    get_newer_hub_threads,
    parse_utc_epoch,
    resolve_owning_workspace,
)
from clearset.hook import main as hook_main
from clearset.hook import run_post_edit_hook
from clearset.hub import init_hub_db, sync_hub


class TestContinuity(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.orig_env = {k: os.environ.get(k) for k in ("CLEARSET_HUB_DB", "CLEARSET_BRAIN_DIR", "CLEARSET_HUB_ROOTS", "CLEARSET_STYLE_DB")}
        self.hub_db = self.root / "hub.db"
        self.brain_dir = self.root / "brain"
        self.brain_dir.mkdir()
        os.environ["CLEARSET_HUB_DB"] = str(self.hub_db)
        os.environ["CLEARSET_BRAIN_DIR"] = str(self.brain_dir)
        os.environ["CLEARSET_HUB_ROOTS"] = str(self.root)
        os.environ["CLEARSET_STYLE_DB"] = str(self.root / "style.db")

    def tearDown(self):
        for k, v in self.orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_parse_utc_epoch_variants(self):
        ep1 = parse_utc_epoch("2026-12-23T18:02:34.045105+00:00Z")
        ep2 = parse_utc_epoch("2026-12-23T18:02:34.045105Z")
        ep3 = parse_utc_epoch("2026-12-23T12:02:34.045105-06:00")
        ep4 = parse_utc_epoch("2026-12-23T18:02:34.045105741Z")
        self.assertIsNotNone(ep1)
        self.assertAlmostEqual(ep1, ep2, places=4)
        self.assertAlmostEqual(ep1, ep3, places=4)
        self.assertAlmostEqual(ep1, ep4, places=4)
        self.assertIsNone(parse_utc_epoch("not-a-timestamp"))
        self.assertIsNone(parse_utc_epoch(""))

    def test_nested_workspace_resolution_and_cross_workspace_hook_coalescing(self):
        parent = self.root / "home_lab"
        child = parent / "school"
        uninit = self.root / "loose_dir"
        for d in (parent / ".cs", child / ".cs", uninit):
            d.mkdir(parents=True)

        # Nested child maps strictly to child, never parent
        child_file = child / "solver.py"
        child_file.write_text("x = 1\n", encoding="utf-8")
        ws, is_init = resolve_owning_workspace(child_file)
        self.assertEqual(ws, child.resolve())
        self.assertTrue(is_init)

        # Seed a real EXECUTION action + checkpoint so we verify POST_EDIT never evicts it
        cs.init_turns_db(cs.get_turns_db_path(child))
        cs.log_turn_action(child, "s1", "M001", "P1", "T1", "EXECUTION", "Real feature work", "SUCCESS", ["solver.py"], "ok")
        cs.create_checkpoint(child, "M001", "P1", "T1", "Next step")

        # Simulate Antigravity PostToolUse hook (`cs-hook --no-sync`) from a DIFFERENT workspace
        other_ws = self.root / "canvas_session"
        other_ws.mkdir()
        hook_payload = json.dumps({
            "toolCall": {"name": "edit_file", "args": {"Path": str(child_file)}},
            "workspacePaths": [str(other_ws)],
        })

        for _ in range(3):
            out = io.StringIO()
            with mock.patch.object(sys, "argv", ["cs-hook", "--no-sync"]), mock.patch.object(
                sys, "stdin", io.StringIO(hook_payload)
            ), mock.patch.object(sys.stdin, "isatty", return_value=False), redirect_stdout(out):
                with self.assertRaises(SystemExit) as cm:
                    hook_main()
                self.assertEqual(cm.exception.code, 0)
            self.assertEqual(out.getvalue().strip(), "{}")

        # Verify coalesced into 1 POST_EDIT row with edits=3 in child (NOT parent or other_ws)
        conn = sqlite3.connect(cs.get_turns_db_path(child))
        rows = conn.execute("SELECT action_type, description, output_summary FROM turn_actions WHERE action_type='POST_EDIT'").fetchall()
        conn.close()
        self.assertEqual(len(rows), 1)
        self.assertIn("Cross-workspace edit_file", rows[0][1])
        self.assertIn("edits=3", rows[0][2])
        self.assertFalse((other_ws / ".cs").exists())
        self.assertFalse((parent / ".cs" / "cs_turns.db").exists())

        # Metadata file edit is ignored
        meta_res = run_post_edit_hook(str(child / "RESUME HERE.md"), auto_sync=False)
        self.assertEqual(meta_res["activity"]["reason"], "metadata_ignored")

        # Uninitialized directory does NOT get .cs created
        loose_py = uninit / "scratch.py"
        loose_py.write_text("y = 2\n", encoding="utf-8")
        loose_res = run_post_edit_hook(str(loose_py), auto_sync=False)
        self.assertFalse(loose_res["activity"]["recorded"])
        self.assertFalse((uninit / ".cs").exists())

        # General recent_actions in load_resume_state still preserves EXECUTION (not evicted by POST_EDIT)
        res = cs.load_resume_state(child)
        self.assertTrue(any(a["action_type"] == "EXECUTION" for a in res["recent_actions"]))
        self.assertFalse(any(a["action_type"] == "POST_EDIT" for a in res["recent_actions"]))

    def test_hub_tool_calls_extraction_no_fts_poisoning_and_git_gating(self):
        repo_a = self.root / "car_scraper"
        repo_b = self.root / "other_project"
        (repo_a / ".cs").mkdir(parents=True)
        (repo_b / ".cs").mkdir(parents=True)
        (repo_a / "app.py").write_text("print('ok')\n", encoding="utf-8")
        (repo_b / "main.py").write_text("print('b')\n", encoding="utf-8")

        # Initialize repo_a as git repo with a clean commit, then create a nested non-git child
        subprocess.run(["git", "init", "-q"], cwd=repo_a, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_a, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_a, check=True)
        subprocess.run(["git", "add", "app.py"], cwd=repo_a, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo_a, check=True)

        # Write a checkpoint timestamp in the past so newer session cleanly passes > +5s skew
        resume_file = repo_a / "RESUME HERE.md"
        resume_file.write_text(
            "# CLEARSET RESUME HERE\n- **Checkpoint Timestamp**: 2026-12-20T10:00:00Z\n",
            encoding="utf-8",
        )
        # Clean repo_a with no hub DB yet -> continuity block is empty
        clean_res = cs.load_resume_state(repo_a)
        self.assertEqual(format_continuity_block(clean_res["continuity"]), "")
        self.assertNotIn("Continuity Since Last Checkpoint", clean_res["resume_content"])

        # Now dirty repo_a and create nested non-git subdir to verify git gating prevents parent leakage
        (repo_a / "app.py").write_text("print('changed')\n", encoding="utf-8")
        nested_non_git = repo_a / "sub_non_git"
        nested_non_git.mkdir()
        self.assertFalse(get_dirty_git_status(nested_non_git)["is_git"])
        self.assertEqual(get_dirty_git_status(repo_a)["dirty_count"], 1)

        # Create 2 Antigravity transcripts:
        # 1) Thread that ACTUALLY edited repo_a/app.py via JSON-quoted tool_calls Path
        t1_dir = self.brain_dir / "11111111-aaaa-bbbb-cccc-000000000001" / ".system_generated" / "logs"
        t1_dir.mkdir(parents=True)
        t1_lines = [
            {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-23T12:00:00Z", "content": "fix car scraper"},
            {
                "step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-23T12:01:00.123456789Z",
                "content": "Updated app.py in car_scraper.",
                "tool_calls": [{"name": "edit_file", "args": {"Path": json.dumps(str(repo_a / "app.py"))}}],
            },
        ]
        (t1_dir / "transcript.jsonl").write_text("\n".join(json.dumps(x) for x in t1_lines), encoding="utf-8")

        # 2) Thread that merely MENTIONS car_scraper in /cs-resume board prose but edits repo_b
        t2_dir = self.brain_dir / "22222222-aaaa-bbbb-cccc-000000000002" / ".system_generated" / "logs"
        t2_dir.mkdir(parents=True)
        t2_lines = [
            {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-23T13:00:00Z", "content": "resume board"},
            {
                "step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-23T13:01:00Z",
                "content": f"Active projects: car_scraper ({repo_a}), other_project ({repo_b})",
                "tool_calls": [{"name": "edit_file", "args": {"Path": json.dumps(str(repo_b / "main.py"))}}],
            },
        ]
        (t2_dir / "transcript.jsonl").write_text("\n".join(json.dumps(x) for x in t2_lines), encoding="utf-8")

        init_hub_db(self.hub_db)
        sync_hub(db_path=self.hub_db, roots=[(self.root, 1, "project")], brain_dir=self.brain_dir, fetch_titles=False)

        # Verify ONLY t1 shows up for repo_a (zero prose false positives from t2!)
        res = cs.load_resume_state(repo_a)
        threads = res["continuity"]["newer_threads"]
        self.assertEqual(len(threads), 1)
        self.assertEqual(threads[0]["conversation_id"], "11111111")
        self.assertEqual(threads[0]["sample_files"], ["app.py"])
        self.assertIn("Continuity Since Last Checkpoint", res["resume_content"])
        self.assertIn("M app.py", res["resume_content"])
        self.assertIn("[11111111]", res["resume_content"])

        # CLEARSET_HUB_DB="" cleanly disables hub lookup
        os.environ["CLEARSET_HUB_DB"] = ""
        self.assertEqual(get_newer_hub_threads(repo_a, since_epoch=0.0), [])

    def test_dot_metadata_exclusion_git_boundary_home_guard_and_readonly_hook(self):
        from clearset.continuity import is_clearset_metadata_file

        # Dot-prefixed ClearSet metadata must be excluded (regression for lstrip("./") bug)
        for p in (".continue-here", "./.continue-here", ".cs/cs_turns.db", ".cs/", ".cta/cta_turns.db", "RESUME HERE.md"):
            self.assertTrue(is_clearset_metadata_file(p), msg=f"expected metadata ignored: {p}")
        self.assertFalse(is_clearset_metadata_file("clearset/continuity.py"))

        # Nested git repo without .cs inside outer .cs workspace must stop at .git boundary
        outer = self.root / "media"
        inner_git = outer / "courses"
        (outer / ".cs").mkdir(parents=True)
        (inner_git / ".git").mkdir(parents=True)
        inner_file = inner_git / "notes.md"
        inner_file.write_text("hi\n", encoding="utf-8")
        ws, is_init = resolve_owning_workspace(inner_file)
        self.assertEqual(ws, inner_git.resolve())
        self.assertFalse(is_init)

        # Fake home directory with ~/.cs must NOT hijack uninitialized subdir edits
        fake_home = self.root / "fake_home"
        (fake_home / ".cs").mkdir(parents=True)
        loose = fake_home / "scratch" / "demo.py"
        loose.parent.mkdir(parents=True)
        loose.write_text("x = 1\n", encoding="utf-8")
        with mock.patch("clearset.continuity.Path.home", return_value=fake_home):
            h_ws, h_init = resolve_owning_workspace(loose)
        self.assertNotEqual(h_ws, fake_home.resolve())
        self.assertFalse(h_init)

        # Uncheckpointed edits surface in load_resume_state when newer than checkpoint (+1s)
        proj = self.root / "proj_edits"
        (proj / ".cs").mkdir(parents=True)
        (proj / "RESUME HERE.md").write_text(
            "# CLEARSET RESUME HERE\n- **Checkpoint Timestamp**: 2026-12-20T10:00:00Z\n",
            encoding="utf-8",
        )
        f = proj / "mod.py"
        f.write_text("a = 1\n", encoding="utf-8")
        run_post_edit_hook(str(f), auto_sync=False, source_workspace=self.root)
        res = cs.load_resume_state(proj)
        self.assertEqual(len(res["continuity"]["uncheckpointed_edits"]), 1)
        self.assertEqual(res["continuity"]["uncheckpointed_edits"][0]["rel_path"], "mod.py")
        self.assertIn("Uncheckpointed post-edit hook activity", res["resume_content"])

        # Read-only cs_turns.db must fail-open under hook_main() (emit {} and exit 0)
        db_file = cs.get_turns_db_path(proj)
        db_file.chmod(0o444)
        try:
            payload = json.dumps({"toolCall": {"name": "edit_file", "args": {"Path": str(f)}}, "workspacePaths": [str(self.root)]})
            out = io.StringIO()
            with mock.patch.object(sys, "argv", ["cs-hook", "--no-sync"]), mock.patch.object(
                sys, "stdin", io.StringIO(payload)
            ), mock.patch.object(sys.stdin, "isatty", return_value=False), redirect_stdout(out):
                with self.assertRaises(SystemExit) as cm:
                    hook_main()
                self.assertEqual(cm.exception.code, 0)
            self.assertEqual(out.getvalue().strip(), "{}")
        finally:
            db_file.chmod(0o644)


if __name__ == "__main__":
    unittest.main()
