"""
Unit tests for ClearSet global writing style memory, diff inference, and audit/resume hooks.
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import clearset as cs
from clearset.mcp import TOOLS, handle_tool_call
from clearset.style_analyzer import analyze_revision_diff


class TestClearSetStyleMemory(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.workspace = self.root / "ethical_and_responsible_ai"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.style_db = self.root / "style_memory.db"
        self._prev_env = os.environ.get("CLEARSET_STYLE_DB")
        os.environ["CLEARSET_STYLE_DB"] = str(self.style_db)

    def tearDown(self):
        if self._prev_env is None:
            os.environ.pop("CLEARSET_STYLE_DB", None)
        else:
            os.environ["CLEARSET_STYLE_DB"] = self._prev_env
        self.temp_dir.cleanup()

    def test_rule_promotion_cross_domain_and_forget(self):
        r1 = cs.record_style_rule(
            "Shorten section headers to 2-3 words",
            domain="aiethics",
            category="formatting",
        )
        self.assertEqual(r1["status"], "candidate")
        self.assertEqual(r1["evidence_count"], 1)

        r2 = cs.record_style_rule(
            "Shorten section headers to 2-3 words",
            domain="aiethics",
            category="formatting",
        )
        self.assertEqual(r2["status"], "active")
        self.assertEqual(r2["evidence_count"], 2)

        # Second distinct domain promotes rule to 'general'
        cs.record_style_rule(
            "Shorten section headers to 2-3 words",
            domain="dbms",
            category="formatting",
        )
        gen_summary = cs.get_style_summary(domain="general")
        self.assertTrue(
            any(r["domain"] == "general" and "headers" in r["rule_text"].lower() for r in gen_summary["rules"])
        )

        # Forget archives rule cleanly
        archived = cs.forget_style_rule(str(r2["id"]))
        self.assertTrue(archived)
        eth_summary = cs.get_style_summary(domain="aiethics")
        self.assertFalse(any(r["id"] == r2["id"] for r in eth_summary["rules"]))

    def test_revision_diff_inference_and_promotion(self):
        before = (
            "## Very Detailed Background Analysis of Systemic Failures\n"
            "- **Key Takeaway**: Furthermore, this well-known issue causes real-world harm.\n"
            "First sentence: the mechanism failed.\n"
            "Second point: oversight stayed weak — nobody checked the weights.\n"
            + ("This filler sentence pads the reflection word count beyond limits. " * 32)
        )
        after = (
            "## Systemic Failures\n"
            "- This issue causes direct harm when nobody audits the model.\n"
            "The mechanism failed quickly because oversight stayed weak.\n"
            "Nobody checked the weights before rollout.\n"
            + ("Short plain sentences keep the draft focused on concrete facts. " * 26)
            + "\n## References\n```bibtex\n@book{oneil2016,\n  title={Weapons}\n}\n```\n"
        )

        diff = analyze_revision_diff(before, after)
        texts = [r["rule_text"] for r in diff["inferred_rules"]]
        self.assertIn("Keep section headers concise (2-3 words max)", texts)
        self.assertIn("Write plain bullet items without bolded lead-in labels", texts)
        self.assertIn("Avoid em-dashes and unnecessary hyphens in prose", texts)
        self.assertIn("Format references inside a BibTeX codeblock", texts)
        self.assertIn("furthermore", diff["avoided_phrases"])

        # First diff creates candidates; second diff promotes to active
        res1 = cs.record_revision_diff(before, after, domain="aiethics", file_path="doc1.md")
        self.assertTrue(all(r["status"] == "candidate" for r in res1["inferred_rules"]))

        after2 = after + "\nAdded concrete closing line about audits.\n"
        res2 = cs.record_revision_diff(before, after2, domain="aiethics", file_path="doc2.md")
        self.assertTrue(any(r["status"] == "active" for r in res2["inferred_rules"]))

    def test_blotto_isolation_and_equal_document_weighting(self):
        skipped = cs.record_accepted_sample(
            "Castle 3 allocation notes.", domain="aiethics", file_path="/tmp/blotto.md"
        )
        self.assertEqual(skipped["status"], "skipped")

        s1 = "Audit accountability requires clear compliance checks across datasets."
        s2 = "Real compliance checks catch accountability gaps early in practice."
        s3_outlier = " ".join(["outlierword"] * 80) + ". Audit logs matter."

        cs.record_accepted_sample(s1, domain="aiethics", file_path="a.md")
        cs.record_accepted_sample(s2, domain="aiethics", file_path="b.md")
        res3 = cs.record_accepted_sample(s3_outlier, domain="aiethics", file_path="c.md")

        signals = res3["profile"]["learned_signals"]
        self.assertIn("accountability", signals)
        self.assertIn("compliance", signals)
        self.assertNotIn("outlierword", signals)

    def test_audit_baseline_checkpoint_flush_and_resume(self):
        cs.init_turns_db(cs.get_turns_db_path(self.workspace))
        draft1 = self.workspace / "reflection1.md"
        draft1.write_text(
            "## Long Introductory Theoretical Background Section\n"
            "The system creates a self-reinforcing feedback loop — nobody audited it.\n",
            encoding="utf-8",
        )
        cs.audit_document(str(draft1), record_to_db=True)
        self.assertTrue((self.workspace / ".cs" / "style_baselines.json").exists())

        # User edits draft to short header & zero hyphens before checkpoint
        draft1.write_text(
            "## Feedback Loop\n"
            "The system creates a cycle that hurts users when nobody audits it.\n",
            encoding="utf-8",
        )
        cs.create_checkpoint(self.workspace, "M001", "P1", "T1", "Next draft")

        # Repeat across second file so rules promote to active
        draft2 = self.workspace / "reflection2.md"
        draft2.write_text(
            "## Another Overly Long Academic Section Title\n"
            "A top-down rule — applied poorly — fails students.\n",
            encoding="utf-8",
        )
        cs.audit_document(str(draft2), record_to_db=True)
        draft2.write_text(
            "## Policy Gap\n"
            "A rigid rule applied poorly fails students in practice.\n",
            encoding="utf-8",
        )
        cs.create_checkpoint(self.workspace, "M001", "P1", "T2", "Verify resume")

        resume = cs.load_resume_state(self.workspace)
        self.assertIn("Learned Style Profile (aiethics)", resume["resume_content"])
        self.assertIn("Keep section headers concise (2-3 words max)", resume["resume_content"])

    def test_audit_again_note_banned_and_learned_signals(self):
        bad = cs.evaluate_text("Again note: this phrase should trigger a red flag immediately.")
        self.assertIn("again note", bad["metrics"]["banned_words_found"])
        self.assertGreaterEqual(bad["bucket_counts"]["RED"], 1)

        cs.record_accepted_sample(
            "Governance oversight matters when deploying automated scoring.",
            domain="aiethics",
            file_path="g1.md",
        )
        cs.record_accepted_sample(
            "Oversight boards review automated scoring complaints quickly.",
            domain="aiethics",
            file_path="g2.md",
        )
        learned = cs.get_learned_voice_signals(domain="aiethics")
        self.assertIn("oversight", learned)

    def test_mcp_and_cli_style_interfaces(self):
        tool_names = {t["name"] for t in TOOLS}
        self.assertIn("cs_style_learn", tool_names)
        self.assertIn("cs_style_prompt", tool_names)
        self.assertIn("cs_style_accept", tool_names)

        learn_res = handle_tool_call(
            "cs_style_learn",
            {
                "rule": "Avoid hyphens in journal reflections",
                "category": "formatting",
                "pin": True,
                "workspace": str(self.workspace),
            },
        )
        self.assertEqual(learn_res["status"], "active")
        self.assertEqual(learn_res["domain"], "aiethics")

        prompt_res = handle_tool_call(
            "cs_style_prompt", {"workspace": str(self.workspace)}
        )
        self.assertIn("Avoid hyphens in journal reflections", prompt_res["prompt"])

        # CLI test via bin/cs_engine.py style prompt --json
        cs_engine_bin = Path(__file__).parent.parent / "bin" / "cs_engine.py"
        proc = subprocess.run(
            ["python3", str(cs_engine_bin), "--workspace", str(self.workspace), "style", "prompt", "--json"],
            capture_output=True,
            text=True,
            check=True,
        )
        cli_out = json.loads(proc.stdout)
        self.assertEqual(cli_out["domain"], "aiethics")
        self.assertIn("Avoid hyphens in journal reflections", cli_out["prompt"])

    def test_conflict_superseding_history_and_passive_inference(self):
        old_rule = cs.record_style_rule(
            "Avoid formal citations in reflections", domain="aiethics", pin=True
        )
        new_rule = cs.record_style_rule(
            "Use formal citations in reflections", domain="aiethics", pin=True
        )
        self.assertIn(old_rule["id"], new_rule["superseded"])

        summary = cs.get_style_summary(domain="aiethics")
        active_ids = {r["id"] for r in summary["rules"]}
        self.assertNotIn(old_rule["id"], active_ids)
        self.assertIn(new_rule["id"], active_ids)

        events = cs.get_style_history(domain="aiethics", limit=10)
        self.assertTrue(any(e["event_type"] == "superseded" for e in events))

        before_passive = (
            "The model was trained on biased arrest records.\n"
            "The scores were reviewed by nobody in leadership.\n"
            "The policy was enforced without proper oversight.\n"
        )
        after_active = (
            "Engineers trained the model on biased arrest records.\n"
            "Leadership skipped reviewing the scores before deployment.\n"
            "Agencies enforced the policy without oversight.\n"
        )
        diff = analyze_revision_diff(before_passive, after_active)
        self.assertIn(
            "Prefer active voice over passive constructions",
            [r["rule_text"] for r in diff["inferred_rules"]],
        )

    def test_audit_detects_monotony_transitions_and_avoid_patterns(self):
        before = "Furthermore, oversight matters here. The audit checks logs."
        after = "Oversight matters here. The audit checks logs."
        cs.record_revision_diff(before, after, domain="aiethics", file_path="rev1.md")

        flagged = cs.evaluate_text("Furthermore, this sentence triggers the learned domain avoid list.", domain="aiethics")
        self.assertGreaterEqual(flagged["bucket_counts"]["RED"], 1)
        self.assertTrue(
            any("domain-avoided phrase" in r["reason"] for r in flagged["red_sentences"])
        )

        # Two consecutive 17-word sentences with repeated starter and suspicious transition
        s1 = "This system creates automated risk scores across local agencies when historical arrest records remain largely unchecked."
        s2 = "This approach serves as a flawed shortcut across local agencies when historical arrest records remain largely unchecked."
        monotone = cs.evaluate_text(f"{s1} {s2}", domain="general")
        self.assertGreaterEqual(monotone["bucket_counts"]["RED"], 1)

        antithesis = cs.evaluate_text(
            "It is not just a tool, highlighting broad systemic failures across districts."
        )
        self.assertEqual(antithesis["bucket_counts"]["GREEN"], 0)
        self.assertEqual(antithesis["classifications"][0]["bucket"], "YELLOW")

    def test_cleanup_respects_leading_workspace_flag(self):
        sample = self.workspace / "big.py"
        sample.write_text("\n".join(f"x_{i} = {i}" for i in range(15)) + "\n", encoding="utf-8")
        cleanup_bin = Path(__file__).parent.parent / "bin" / "cs_cleanup.py"
        proc = subprocess.run(
            ["python3", str(cleanup_bin), "--workspace", str(self.workspace), "bloat", "--max-lines", "10", "--json"],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["bloat_count"], 1)
        self.assertTrue(any("big.py" in f["file"] for f in data["files"]))


if __name__ == "__main__":
    unittest.main()
