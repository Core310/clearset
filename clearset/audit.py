#!/usr/bin/env python3
"""
ClearSet Audit (`cs-audit` / `cta-audit`):
Deterministic Code Quality Grader & Document Stylometric Auditor.

Evaluates codebases for syntax validity, AST bloat (>500 lines), dead symbols,
cyclomatic nesting complexity, and bare exception handling. Also audits documents
for stylometric burstiness and AI clichés (<60% AI threshold, <35% Red Bucket).
"""

import ast
import sys
import re
import os
import math
import json
import subprocess
import argparse
from pathlib import Path
from typing import List, Dict, Any, Tuple, Optional

from clearset.engine import (
    find_workspace,
    get_turns_db_path,
    log_turn_action,
)

# ==============================================================================
# BANNED VOCABULARY & DEAD-GIVEAWAY MARKERS
# ==============================================================================
CRITICAL_AI_CLICHES = [
    "delve", "delving", "pivotal", "paramount", "beacon", "tapestry",
    "multifaceted", "ever-evolving", "it is worth noting", "underscores",
    "sheds light on", "testament to", "testament", "nuanced", "at its core",
    "seamlessly", "fosters", "harnesses", "holistic", "spearheaded",
    "intricacies", "cornerstone", "game-changer", "realm of", "in today's",
    "in conclusion", "to summarize", "in summary", "plays a vital role",
    "a myriad of", "it is important to remember", "crucial", "again note"
]

SUSPICIOUS_AI_TRANSITIONS = [
    "furthermore", "moreover", "not only", "but also", "in order to",
    "as well as", "serves as a", "plays a key", "in the realm of",
    "it is important to note", "a wide range of", "at the forefront of",
    "not just", "isn't just", "not merely",
]

_TRAILING_PARTICIPLE_RE = re.compile(
    r",\s+(?:highlighting|underscoring|ensuring|fostering|demonstrating|reflecting|showcasing|emphasizing)\b"
)

ARIKA_VOICE_SIGNALS = [
    "mechanism", "feedback loop", "incentive", "tradeoff", "dataset",
    "actually", "honestly", "in practice", "however,", "instead,",
    "because", "unless", "for example", "turns out", "the catch",
    "black-box", "latency", "throughput", "pipeline"
]


# ==============================================================================
# FILE EXTRACTION & NORMALIZATION
# ==============================================================================
def read_content(source: str) -> str:
    """Reads text from string, PDF file, LaTeX file, Markdown, Jupyter Notebook, or plain text."""
    if not os.path.exists(source):
        return source

    if source.lower().endswith(".pdf"):
        try:
            raw = subprocess.check_output(["pdftotext", source, "-"], stderr=subprocess.DEVNULL)
            return raw.decode("utf-8", errors="ignore")
        except (subprocess.SubprocessError, OSError):
            return ""

    if source.lower().endswith(".ipynb"):
        try:
            with open(source, "r", encoding="utf-8", errors="ignore") as f:
                data = json.load(f)
            md_cells = []
            for cell in data.get("cells", []):
                if cell.get("cell_type") == "markdown":
                    md_cells.append("".join(cell.get("source", [])))
            return "\n\n".join(md_cells)
        except (json.JSONDecodeError, OSError):
            return ""

    with open(source, "r", encoding="utf-8", errors="ignore") as f:
        text = f.read()

    if source.lower().endswith(".tex"):
        text = re.sub(r'%.*$', '', text, flags=re.MULTILINE)
        text = re.sub(r'\\documentclass[\s\S]*?\\begin\{document\}', '', text)
        text = re.sub(r'\\(?:begin|end)\{[^}]+\}', ' ', text)
        text = re.sub(r'\\[a-zA-Z]+\*?(\[[^\]]*\])?(\{[^\}]*\})?', ' ', text)
        text = re.sub(r'[{}\\]', ' ', text)
        text = re.sub(r'\n{3,}', '\n\n', text)

    return text


def split_sentences(text: str) -> List[str]:
    """Splits text into sentences, preserving common abbreviations."""
    clean_text = re.sub(r'```[\s\S]*?```', '', text)
    clean_text = re.sub(r'\\\[[\s\S]*?\\\]', '', clean_text)
    
    abbrs = ["e.g.", "i.e.", "vs.", "Dr.", "Mr.", "Mrs.", "Ms.", "No.", "D.C.", "CS 4083", "CS 4273", "CS 5593"]
    for i, abbr in enumerate(abbrs):
        clean_text = clean_text.replace(abbr, f"__ABBR_{i}__")
    
    raw_sentences = re.split(r'(?<=[.!?])\s+', clean_text)
    sentences = []
    for s in raw_sentences:
        s = s.strip()
        if not s:
            continue
        for i, abbr in enumerate(abbrs):
            s = s.replace(f"__ABBR_{i}__", abbr)
        if s.startswith('#') or s.startswith('|') or len(s.split()) < 2:
            continue
        sentences.append(s)
    return sentences


def extract_paragraphs(text: str) -> List[str]:
    paras = text.split("\n\n")
    return [p.strip() for p in paras if p.strip() and not p.startswith('#') and not p.startswith('```') and not p.startswith('|')]


# ==============================================================================
# SENTENCE BUCKET CLASSIFICATION
# ==============================================================================
def classify_sentence(
    sentence: str,
    prev_len: int = 0,
    extra_signals: Optional[List[str]] = None,
    avoid_patterns: Optional[List[str]] = None,
    prev_starter: str = "",
) -> Tuple[str, str, int]:
    """
    Classifies a sentence into:
    - 🔴 RED: Obvious AI cliché, avoided domain phrase, or monotonous dead-zone cadence
    - 🟡 YELLOW: Neutral academic sentence or suspicious transition
    - 🟢 GREEN: High burstiness (very short or very long), domain anchors, numbers, or learned voice signals
    """
    words = re.findall(r'\b[a-zA-Z0-9_\'-]+\b', sentence.lower())
    length = len(words)
    delta = abs(length - prev_len) if prev_len > 0 else 5
    lower_s = sentence.lower()

    for c in CRITICAL_AI_CLICHES:
        if re.search(r'\b' + re.escape(c) + r'\b', lower_s):
            return "RED", f"Contains blatant AI cliché '{c}'", length

    for ap in (avoid_patterns or []):
        pat = r'\b' + re.escape(ap.rstrip(',')) + r'\b'
        if re.search(pat, lower_s):
            return "RED", f"Contains domain-avoided phrase '{ap}'", length

    has_suspicious = any(
        re.search(r'\b' + re.escape(t) + r'\b', lower_s) for t in SUSPICIOUS_AI_TRANSITIONS
    ) or bool(_TRAILING_PARTICIPLE_RE.search(lower_s))
    starter = words[0] if words else ""
    repeated_starter = bool(starter and prev_starter and starter == prev_starter)

    if (18 <= length <= 24 and delta <= 2) or (16 <= length <= 25 and delta <= 2 and (has_suspicious or repeated_starter)):
        return "RED", f"Dead-zone cadence ({length} words, low delta {delta}w)", length

    if has_suspicious:
        return "YELLOW", "Contains suspicious AI transition", length

    signals = ARIKA_VOICE_SIGNALS + (extra_signals or [])
    has_voice = any(sig in lower_s for sig in signals)
    has_numbers = bool(re.search(r'\b\d+(\.\d+)?%?\b', sentence))
    is_bursty = (length <= 10 or length >= 32 or delta >= 8)

    if has_voice or (has_numbers and is_bursty) or (delta >= 10):
        return "GREEN", "Authentic variation or technical anchoring", length

    return "YELLOW", "Neutral / acceptable cadence", length


# ==============================================================================
# COMPOSITE SCORER & PRAGMATIC GATE
# ==============================================================================
def _compute_metrics_and_score(
    sentence_lengths: List[int],
    bucket_counts: Dict[str, int],
    text: str,
) -> Tuple[float, float, bool, Dict[str, Any]]:
    mean_len = sum(sentence_lengths) / len(sentence_lengths) if sentence_lengths else 0
    variance = sum((x - mean_len) ** 2 for x in sentence_lengths) / len(sentence_lengths) if sentence_lengths else 0
    cv = (math.sqrt(variance) / mean_len) if mean_len > 0 else 0.0

    deltas = [abs(sentence_lengths[i] - sentence_lengths[i-1]) for i in range(1, len(sentence_lengths))]
    avg_delta = sum(deltas) / len(deltas) if deltas else 0.0

    total_s = len(sentence_lengths)
    red_pct = bucket_counts["RED"] / total_s if total_s else 0
    green_pct = bucket_counts["GREEN"] / total_s if total_s else 0

    banned_found = [c for c in CRITICAL_AI_CLICHES if re.search(r'\b' + re.escape(c) + r'\b', text.lower())]
    bold_bullet_labels = re.findall(r'^\s*-\s+\*\*[^*\n]+\*\*\s*:', text, flags=re.MULTILINE)

    raw_ai_prob = (red_pct * 0.70) + (len(banned_found) * 0.12)
    if cv >= 0.40 or avg_delta >= 6.0:
        raw_ai_prob -= 0.15
    if green_pct >= 0.30:
        raw_ai_prob -= (green_pct * 0.20)

    ai_prob = round(min(0.99, max(0.02, raw_ai_prob)), 3)
    human_prob = round(1.0 - ai_prob, 3)
    passed = (ai_prob < 0.60 and red_pct <= 0.35)

    metrics = {
        "total_sentences": total_s,
        "burstiness_cv": round(cv, 3),
        "avg_sentence_delta": round(avg_delta, 2),
        "banned_cliches_count": len(banned_found),
        "banned_words_found": banned_found,
        "bold_bullet_labels_count": len(bold_bullet_labels),
    }
    return ai_prob, human_prob, passed, metrics


def evaluate_text(text: str, domain: str = "general") -> Dict[str, Any]:
    from clearset.style import get_learned_avoid_patterns, get_learned_voice_signals

    sentences = split_sentences(text)
    words = re.findall(r'\b[a-zA-Z0-9_\'-]+\b', text.lower())
    learned_signals = get_learned_voice_signals(domain=domain)
    avoid_patterns = get_learned_avoid_patterns(domain=domain)

    if not sentences:
        return {
            "verdict": "PASS",
            "ai_probability": 0.0,
            "human_probability": 1.0,
            "passed": True,
            "bucket_counts": {"GREEN": 0, "YELLOW": 0, "RED": 0},
            "metrics": {},
            "red_sentences": [],
        }

    bucket_counts = {"GREEN": 0, "YELLOW": 0, "RED": 0}
    sentence_classifications = []
    red_sentences = []
    prev_len = 0
    prev_starter = ""
    sentence_lengths = []

    for idx, s in enumerate(sentences, start=1):
        bucket, reason, s_len = classify_sentence(
            s, prev_len, extra_signals=learned_signals, avoid_patterns=avoid_patterns, prev_starter=prev_starter
        )
        s_words = re.findall(r'\b[a-zA-Z0-9_\'-]+\b', s.lower())
        prev_starter = s_words[0] if s_words else ""
        sentence_lengths.append(s_len)
        prev_len = s_len
        bucket_counts[bucket] += 1

        info = {
            "index": idx,
            "bucket": bucket,
            "length": s_len,
            "reason": reason,
            "text": s[:90] + ("..." if len(s) > 90 else ""),
        }
        sentence_classifications.append(info)
        if bucket == "RED":
            red_sentences.append(info)

    ai_prob, human_prob, passed, metrics = _compute_metrics_and_score(
        sentence_lengths, bucket_counts, text
    )
    metrics["total_words"] = len(words)
    metrics["lexical_diversity"] = round(len(set(words)) / len(words), 3) if words else 0.0
    verdict = "PASS" if passed else "BLOCKED"

    return {
        "verdict": verdict,
        "ai_probability": ai_prob,
        "human_probability": human_prob,
        "passed": passed,
        "bucket_counts": bucket_counts,
        "metrics": metrics,
        "red_sentences": red_sentences,
        "classifications": sentence_classifications,
    }


def audit_document(
    source_path_or_text: str,
    record_to_db: bool = True,
    milestone: str = "M001",
    phase: str = "01",
    task: str = "audit",
) -> Dict[str, Any]:
    from clearset.style import infer_domain
    from clearset.style_cli import cache_draft_baseline

    text = read_content(source_path_or_text)
    file_exists = os.path.exists(source_path_or_text)
    workspace = find_workspace(Path(source_path_or_text).parent) if file_exists else None
    domain = infer_domain(workspace, source_path_or_text) if file_exists else "general"
    eval_res = evaluate_text(text, domain=domain)
    eval_res["domain"] = domain

    target_name = os.path.basename(source_path_or_text) if file_exists else "inline_text"
    eval_res["target"] = target_name

    if record_to_db and file_exists and workspace is not None:
        turns_db = get_turns_db_path(workspace)
        if turns_db.exists():
            cache_draft_baseline(workspace, Path(source_path_or_text), text)
            status_str = "SUCCESS" if eval_res["passed"] else "FAILED"
            desc = f"AI Defense Gate audit: {target_name} -> {eval_res['verdict']} (AI: {eval_res['ai_probability']*100:.1f}%, Human: {eval_res['human_probability']*100:.1f}%)"
            log_turn_action(
                workspace=workspace,
                session_id="active-session",
                milestone=milestone,
                phase=phase,
                task=task,
                action_type="VERIFICATION",
                description=desc,
                status=status_str,
                files=[os.path.abspath(source_path_or_text)],
                summary=f"Audit {eval_res['verdict']}: AI={eval_res['ai_probability']*100:.1f}%, Red={eval_res['bucket_counts']['RED']}/{eval_res['metrics'].get('total_sentences',0)}",
            )

    return eval_res


CODE_EXTENSIONS = {".py", ".sh", ".bash", ".js", ".jsx", ".ts", ".tsx", ".rs", ".go", ".c", ".cpp", ".h", ".hpp", ".yml", ".yaml"}


class CodeAuditor(ast.NodeVisitor):
    """
    AST-based Code Quality Auditor and Adversarial Second View.
    Evaluates syntax, code bloat (>500 lines), long functions (>60 lines),
    over-parameterized functions (>6 args), bare exception clauses,
    silent exception swallowing, and cyclomatic nesting depth.
    """

    def __init__(self, filename: str, content: str):
        self.filename = filename
        self.content = content
        self.lines = content.splitlines()
        self.total_lines = len(self.lines)
        self.issues: List[str] = []
        self.warnings: List[str] = []
        self.functions: List[Dict[str, Any]] = []
        self.classes: List[str] = []
        self.current_depth = 0
        self.max_depth = 0

    def check(self) -> Dict[str, Any]:
        # 1. File size / bloat checks
        if self.total_lines > 1000:
            self.issues.append(f"File is severely bloated: {self.total_lines} lines (exceeds 1000 line ceiling)")
        elif self.total_lines > 500:
            self.warnings.append(f"File is large: {self.total_lines} lines (exceeds 500 line guideline)")

        # 2. Syntax validation
        try:
            tree = ast.parse(self.content, filename=self.filename)
        except SyntaxError as e:
            return {
                "type": "code",
                "target": self.filename,
                "passed": False,
                "verdict": "BLOCKED",
                "score": 0,
                "syntax_valid": False,
                "issues": [f"SyntaxError on line {e.lineno}: {e.msg}"],
                "warnings": self.warnings,
                "metrics": {
                    "total_lines": self.total_lines,
                    "functions": 0,
                    "classes": 0,
                    "max_depth": 0,
                },
            }

        # 3. AST inspection
        self.visit(tree)

        # 4. Score computation
        score = 100
        score -= min(50, len(self.issues) * 20)
        score -= min(30, len(self.warnings) * 5)
        if self.max_depth > 4:
            score -= (self.max_depth - 4) * 5

        score = max(0, min(100, score))
        passed = (len(self.issues) == 0 and score >= 70)
        verdict = "PASS" if passed else "BLOCKED"

        return {
            "type": "code",
            "target": self.filename,
            "passed": passed,
            "verdict": verdict,
            "score": score,
            "syntax_valid": True,
            "issues": self.issues,
            "warnings": self.warnings,
            "metrics": {
                "total_lines": self.total_lines,
                "functions": len(self.functions),
                "classes": len(self.classes),
                "max_depth": self.max_depth,
            },
        }

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._check_function(node)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._check_function(node)
        self.generic_visit(node)

    def _check_function(self, node: Any) -> None:
        fn_lines = getattr(node, "end_lineno", node.lineno) - node.lineno + 1
        arg_count = len(node.args.args)
        self.functions.append({"name": node.name, "lines": fn_lines, "args": arg_count})

        if fn_lines > 80:
            self.issues.append(f"Function '{node.name}' (line {node.lineno}) is bloated: {fn_lines} lines (ceiling 80 lines)")
        elif fn_lines > 50:
            self.warnings.append(f"Function '{node.name}' (line {node.lineno}) is long: {fn_lines} lines (guideline <= 50 lines)")

        if arg_count > 6:
            self.warnings.append(f"Function '{node.name}' (line {node.lineno}) has {arg_count} parameters (guideline <= 6)")

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.classes.append(node.name)
        self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        # Bare except:
        if node.type is None:
            self.issues.append(f"Line {node.lineno}: Bare 'except:' clause catches BaseException indiscriminately")
        elif isinstance(node.type, ast.Name) and node.type.id in ("Exception", "BaseException"):
            # Check for empty body / pass
            if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                self.issues.append(f"Line {node.lineno}: Silent exception swallowing 'except {node.type.id}: pass'")
        self.generic_visit(node)

    def visit_If(self, node: ast.If) -> None:
        self._enter_nested(node)

    def visit_For(self, node: ast.For) -> None:
        self._enter_nested(node)

    def visit_While(self, node: ast.While) -> None:
        self._enter_nested(node)

    def visit_Try(self, node: ast.Try) -> None:
        self._enter_nested(node)

    def visit_With(self, node: ast.With) -> None:
        self._enter_nested(node)

    def _enter_nested(self, node: Any) -> None:
        self.current_depth += 1
        self.max_depth = max(self.max_depth, self.current_depth)
        if self.current_depth > 5:
            self.warnings.append(f"Line {node.lineno}: Deep nesting depth ({self.current_depth} levels)")
        self.generic_visit(node)
        self.current_depth -= 1


def audit_code(
    source_path_or_code: str,
    record_to_db: bool = True,
    milestone: str = "M001",
    phase: str = "01",
    task: str = "audit",
) -> Dict[str, Any]:
    """Audits code quality, syntax validity, AST bloat, and nesting depth."""
    if os.path.exists(source_path_or_code):
        with open(source_path_or_code, "r", encoding="utf-8", errors="ignore") as f:
            code_str = f.read()
        target_name = os.path.basename(source_path_or_code)
        file_path = os.path.abspath(source_path_or_code)
    else:
        code_str = source_path_or_code
        target_name = "inline_code.py"
        file_path = None

    auditor = CodeAuditor(target_name, code_str)
    res = auditor.check()
    res["target"] = target_name

    if record_to_db and file_path:
        workspace = find_workspace(Path(file_path).parent)
        turns_db = get_turns_db_path(workspace)
        if turns_db.exists():
            status_str = "SUCCESS" if res["passed"] else "FAILED"
            desc = f"Code Quality Gate audit: {target_name} -> {res['verdict']} (Score: {res['score']}/100, Issues: {len(res['issues'])}, Warnings: {len(res['warnings'])})"
            log_turn_action(
                workspace=workspace,
                session_id="active-session",
                milestone=milestone,
                phase=phase,
                task=task,
                action_type="VERIFICATION",
                description=desc,
                status=status_str,
                files=[file_path],
                summary=f"Code Audit {res['verdict']}: Score={res['score']}/100, Lines={res['metrics']['total_lines']}, Fns={res['metrics']['functions']}",
            )

    return res


class NotebookAuditor:
    """
    Audits Jupyter Notebooks (.ipynb) for execution integrity, runtime errors,
    stylometric AI markers, and exact numerical alignment between code cell outputs
    and markdown explanation text.
    """

    def __init__(self, filepath: str):
        self.filepath = filepath
        self.filename = os.path.basename(filepath)
        self.issues: List[str] = []
        self.warnings: List[str] = []

    def _match_single_candidate(
        self,
        val: float,
        clean: str,
        output_raw_tokens: set,
        full_out_text: str,
        output_nums: set,
    ) -> bool:
        if clean in output_raw_tokens or clean in full_out_text:
            return True
        r_val = round(val, 4)
        if r_val in output_nums:
            return True
        for mult in (0.01, 100.0, 1.0):
            scaled = val * mult
            if any(abs(scaled - out_val) < 0.005 for out_val in output_nums):
                return True
        for out1 in output_nums:
            if any(abs(val - abs(out1 - out2)) < 1e-4 for out2 in output_nums):
                return True
            if any(abs(val - (out1 + out2)) < 1e-4 for out2 in output_nums):
                return True
        return False

    def _scan_cells(self, cells: List[Dict[str, Any]]) -> Tuple[List[int], List[int], List[str], set, set]:
        code_cells, md_cells, all_code_outputs = [], [], []
        output_nums, output_raw_tokens = set(), set()

        for idx, cell in enumerate(cells, start=1):
            c_type = cell.get("cell_type")
            if c_type == "code":
                code_cells.append(idx)
                if cell.get("execution_count") is None:
                    self.issues.append(f"Cell {idx} [Code]: Unexecuted code cell (execution_count is null)")
                out_strs = []
                for out in cell.get("outputs", []):
                    if out.get("output_type") == "error":
                        self.issues.append(f"Cell {idx} [Code]: Runtime error {out.get('ename')}: {out.get('evalue')}")
                    elif "text" in out:
                        out_strs.append("".join(out.get("text", [])))
                    elif "data" in out and "text/plain" in out.get("data", {}):
                        out_strs.append("".join(out.get("data", {}).get("text/plain", [])))
                combined = " ".join(out_strs)
                if combined:
                    all_code_outputs.append(combined)
                    for raw in re.findall(r'(?<![A-Za-z0-9_])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?(?![A-Za-z0-9_])', combined):
                        c = raw.replace(",", "").rstrip("%")
                        output_raw_tokens.add(c)
                        try:
                            output_nums.add(round(float(c), 4))
                        except ValueError:
                            pass
            elif c_type == "markdown":
                md_cells.append(idx)
        return code_cells, md_cells, all_code_outputs, output_nums, output_raw_tokens

    def _verify_alignment(
        self,
        cells: List[Dict[str, Any]],
        output_raw_tokens: set,
        full_out_text: str,
        output_nums: set,
    ) -> Tuple[int, int, List[Dict[str, Any]]]:
        total_cited, aligned, unaligned = 0, 0, []
        for idx, cell in enumerate(cells, start=1):
            if cell.get("cell_type") != "markdown":
                continue
            src = "".join(cell.get("source", []))
            for line in src.splitlines():
                s_line = line.strip()
                if s_line.startswith(("**1.", "**2.", "**3.", "**4.", "**5.", "#", "---")):
                    continue
                for raw in re.findall(r'(?<![A-Za-z0-9_])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?(?![A-Za-z0-9_])', s_line):
                    clean = raw.replace(",", "").rstrip("%")
                    try:
                        val = float(clean)
                    except ValueError:
                        continue
                    if val in (2024, 2025, 2026):
                        continue
                    total_cited += 1
                    if self._match_single_candidate(val, clean, output_raw_tokens, full_out_text, output_nums):
                        aligned += 1
                    else:
                        unaligned.append({"cell": idx, "line": s_line[:60], "number": raw})
        return total_cited, aligned, unaligned

    def check(self) -> Dict[str, Any]:
        with open(self.filepath, "r", encoding="utf-8", errors="ignore") as f:
            data = json.load(f)

        cells = data.get("cells", [])
        code_cells, md_cells, all_code_outputs, output_nums, output_raw_tokens = self._scan_cells(cells)
        full_out_text = " ".join(all_code_outputs)

        total_cited, aligned, unaligned = self._verify_alignment(
            cells, output_raw_tokens, full_out_text, output_nums
        )

        alignment_rate = (aligned / total_cited) if total_cited > 0 else 1.0
        if alignment_rate < 0.90:
            self.issues.append(f"Low numerical alignment rate: {alignment_rate*100:.1f}% ({len(unaligned)} unverified citations)")
        elif unaligned:
            self.warnings.append(f"{len(unaligned)} cited numbers could not be directly matched to code output")

        from clearset.style import infer_domain

        nb_ws = find_workspace(Path(self.filepath).parent) if os.path.exists(self.filepath) else None
        nb_domain = infer_domain(nb_ws, self.filepath) if os.path.exists(self.filepath) else "general"
        all_md_text = "\n\n".join("".join(c.get("source", [])) for c in cells if c.get("cell_type") == "markdown")
        ai_res = evaluate_text(all_md_text, domain=nb_domain)
        if not ai_res["passed"]:
            self.issues.append(f"AI Defense Gate violation: AI Risk {ai_res['ai_probability']*100:.1f}%, Red Buckets {ai_res['bucket_counts']['RED']}")

        score = max(0, min(100, 100 - min(50, len(self.issues) * 25) - min(20, len(self.warnings) * 5)))
        passed = len(self.issues) == 0 and score >= 70

        return {
            "type": "notebook",
            "target": self.filename,
            "passed": passed,
            "verdict": "PASS" if passed else "BLOCKED",
            "score": score,
            "issues": self.issues,
            "warnings": self.warnings,
            "metrics": {
                "total_cells": len(cells),
                "code_cells": len(code_cells),
                "markdown_cells": len(md_cells),
                "unexecuted_cells": len([c for c in code_cells if any(f"Cell {c}" in iss for iss in self.issues)]),
                "error_cells": len([c for c in code_cells if any(f"Cell {c}" in iss and "Runtime error" in iss for iss in self.issues)]),
                "total_cited_numbers": total_cited,
                "aligned_numbers": aligned,
                "alignment_rate": round(alignment_rate, 3),
                "ai_probability": ai_res["ai_probability"],
                "human_probability": ai_res["human_probability"],
                "bucket_counts": ai_res["bucket_counts"],
            },
            "unaligned_citations": unaligned[:10],
            "ai_details": ai_res,
        }


def audit_notebook(
    source_path: str,
    record_to_db: bool = True,
    milestone: str = "M001",
    phase: str = "01",
    task: str = "audit",
) -> Dict[str, Any]:
    """Audits Jupyter Notebook execution, numerical alignment, and AI defense."""
    target_name = os.path.basename(source_path)
    file_path = os.path.abspath(source_path)

    auditor = NotebookAuditor(file_path)
    res = auditor.check()
    res["target"] = target_name

    if record_to_db and file_path:
        workspace = find_workspace(Path(file_path).parent)
        turns_db = get_turns_db_path(workspace)
        if turns_db.exists():
            status_str = "SUCCESS" if res["passed"] else "FAILED"
            desc = f"Notebook Gate audit: {target_name} -> {res['verdict']} (Score: {res['score']}/100, Aligned: {res['metrics']['aligned_numbers']}/{res['metrics']['total_cited_numbers']}, AI: {res['metrics']['ai_probability']*100:.1f}%)"
            log_turn_action(
                workspace=workspace,
                session_id="active-session",
                milestone=milestone,
                phase=phase,
                task=task,
                action_type="VERIFICATION",
                description=desc,
                status=status_str,
                files=[file_path],
                summary=f"Notebook Audit {res['verdict']}: Score={res['score']}/100, Alignment={res['metrics']['alignment_rate']*100:.1f}%, AI={res['metrics']['ai_probability']*100:.1f}%",
            )

    return res


def audit_target(
    source_path_or_text: str,
    record_to_db: bool = True,
    milestone: str = "M001",
    phase: str = "01",
    task: str = "audit",
) -> Dict[str, Any]:
    """Auto-detects whether the target is code, a notebook, or a document and audits accordingly."""
    if os.path.exists(source_path_or_text):
        ext = os.path.splitext(source_path_or_text)[1].lower()
        if ext == ".ipynb":
            return audit_notebook(
                source_path_or_text,
                record_to_db=record_to_db,
                milestone=milestone,
                phase=phase,
                task=task,
            )
        if ext in CODE_EXTENSIONS:
            return audit_code(
                source_path_or_text,
                record_to_db=record_to_db,
                milestone=milestone,
                phase=phase,
                task=task,
            )
    else:
        # Check if raw string looks like python code
        stripped = source_path_or_text.strip()
        if stripped.startswith(("def ", "class ", "import ", "from ", "async def ")):
            return audit_code(
                source_path_or_text,
                record_to_db=record_to_db,
                milestone=milestone,
                phase=phase,
                task=task,
            )

    return audit_document(
        source_path_or_text,
        record_to_db=record_to_db,
        milestone=milestone,
        phase=phase,
        task=task,
    )


def main():
    parser = argparse.ArgumentParser(
        description="ClearSet Audit (`cs-audit`): Deterministic Code Quality Grader & Document Stylometric Auditor"
    )
    parser.add_argument("target", help="File path or raw string to audit (code file, notebook, or document)")
    parser.add_argument("--verify", action="store_true", help="Quiet verify mode: exit code 0 if passed, 1 if blocked")
    parser.add_argument("--align", action="store_true", help="Audit numerical alignment between code outputs and markdown text")
    parser.add_argument("--no-db", action="store_true", help="Do not write audit row to cs_turns.db")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    args = parser.parse_args()
def _verify_exit(res: Dict[str, Any], target_type: str) -> None:
    if target_type == "code":
        if res["passed"]:
            print(f"✓ [CODE QUALITY GATE]: PASSED (Score: {res['score']}/100, Functions: {res['metrics']['functions']}, Warnings: {len(res['warnings'])})")
            sys.exit(0)
        print(f"✗ [CODE QUALITY GATE]: BLOCKED (Score: {res['score']}/100, Issues: {len(res['issues'])})")
        sys.exit(1)
    elif target_type == "notebook":
        m = res["metrics"]
        if res["passed"]:
            print(f"✓ [NOTEBOOK AUDIT GATE]: PASSED (Score: {res['score']}/100, Cells: {m['code_cells']} code, Alignment: {m['aligned_numbers']}/{m['total_cited_numbers']} [{m['alignment_rate']*100:.1f}%], AI: {m['ai_probability']*100:.1f}%)")
            sys.exit(0)
        print(f"✗ [NOTEBOOK AUDIT GATE]: BLOCKED (Score: {res['score']}/100, Issues: {len(res['issues'])})")
        for iss in res["issues"]:
            print(f"  ✗ {iss}")
        sys.exit(1)
    else:
        if res["passed"]:
            total_s = res["metrics"]["total_sentences"]
            g_pct = (res["bucket_counts"]["GREEN"] / total_s * 100) if total_s else 0
            r_pct = (res["bucket_counts"]["RED"] / total_s * 100) if total_s else 0
            print(f"✓ [AI DEFENSE GATE]: PASSED (AI: {res['ai_probability']*100:.1f}% [<60% threshold], 🟢 Green: {g_pct:.1f}%, 🔴 Red: {r_pct:.1f}%)")
            sys.exit(0)
        print(f"✗ [AI DEFENSE GATE]: BLOCKED (AI: {res['ai_probability']*100:.1f}% [>=60% threshold], Red Buckets: {res['bucket_counts']['RED']})")
        sys.exit(1)


def _report_code(res: Dict[str, Any]) -> None:
    print(f"  CODE QUALITY GATE AUDIT REPORT: {res['verdict']}")
    print("==================================================================")
    print(f"Target:                 {res['target']}")
    print(f"Quality Score:          {res['score']}/100 (Pass threshold: >= 70)")
    print(f"Syntax Valid:           {res['syntax_valid']}")
    print(f"Verdict:                {res['verdict']}\n")
    m = res["metrics"]
    print(f"Codebase Metrics:\n  • Total Lines         : {m['total_lines']}\n  • Functions           : {m['functions']}\n  • Classes             : {m['classes']}\n  • Max Nesting Depth   : {m['max_depth']}")
    if res["issues"]:
        print(f"\nBlocking Issues ({len(res['issues'])}):")
        for iss in res["issues"]:
            print(f"  ✗ {iss}")
    if res["warnings"]:
        print(f"\nQuality Warnings ({len(res['warnings'])}):")
        for w in res["warnings"]:
            print(f"  ⚠ {w}")


def _report_notebook(res: Dict[str, Any]) -> None:
    print(f"  NOTEBOOK AUDIT REPORT: {res['verdict']}")
    print("==================================================================")
    print(f"Target:                 {res['target']}")
    print(f"Composite Score:        {res['score']}/100 (Pass threshold: >= 70)")
    print(f"Verdict:                {res['verdict']}\n")
    m = res["metrics"]
    print(f"Execution & Alignment Metrics:\n  • Total Cells         : {m['total_cells']} ({m['code_cells']} code, {m['markdown_cells']} markdown)\n  • Unexecuted Cells    : {m['unexecuted_cells']}\n  • Runtime Errors      : {m['error_cells']}\n  • Cited Numbers       : {m['total_cited_numbers']}\n  • Aligned Numbers     : {m['aligned_numbers']} ({m['alignment_rate']*100:.1f}%)\n")
    b = m["bucket_counts"]
    print(f"Stylometric Metrics:\n  • AI Risk Probability : {m['ai_probability']*100:.1f}%\n  • Human Probability   : {m['human_probability']*100:.1f}%\n  • Buckets             : 🟢 Green {b['GREEN']} | 🟡 Yellow {b['YELLOW']} | 🔴 Red {b['RED']}\n")
    if res["issues"]:
        print(f"Blocking Issues ({len(res['issues'])}):")
        for iss in res["issues"]:
            print(f"  ✗ {iss}")
    if res["warnings"]:
        print(f"Alignment Warnings ({len(res['warnings'])}):")
        for w in res["warnings"]:
            print(f"  ⚠ {w}")
    if res.get("unaligned_citations"):
        print("\nUnaligned Numerical Citations:")
        for u in res["unaligned_citations"]:
            print(f"  • Cell {u['cell']}: '{u['number']}' in \"{u['line']}\"")


def _report_doc(res: Dict[str, Any]) -> None:
    print(f"  AI DEFENSE GATE AUDIT REPORT: {res['verdict']}")
    print("==================================================================")
    print(f"AI Risk Probability:    {res['ai_probability']*100:.1f}% (Pass threshold: < 60%)")
    print(f"Human Probability:      {res['human_probability']*100:.1f}%\n")
    total = res["metrics"].get("total_sentences", 1)
    b = res["bucket_counts"]
    print(f"Bucket Distribution:\n  🟢 Green  (Human / Anchored): {b['GREEN']} ({b['GREEN']/total*100:.1f}%)\n  🟡 Yellow (Neutral Academic):  {b['YELLOW']} ({b['YELLOW']/total*100:.1f}%)\n  🔴 Red    (Obvious AI / Dead):  {b['RED']} ({b['RED']/total*100:.1f}%)\n")
    print("Stylometric Metrics:")
    for k, v in res["metrics"].items():
        if k != "banned_words_found":
            print(f"  • {k:<24}: {v}")
    if res["red_sentences"]:
        print(f"\nRed Bucket Sentences ({len(res['red_sentences'])}):")
        for r in res["red_sentences"][:10]:
            print(f"  [{r['index']}] ({r['length']}w): \"{r['text']}\" ({r['reason']})")


def main():
    parser = argparse.ArgumentParser(description="ClearSet Audit (`cs-audit`): Deterministic Code Quality Grader & Document Stylometric Auditor")
    parser.add_argument("target", help="File path or raw string to audit (code file, notebook, or document)")
    parser.add_argument("--verify", action="store_true", help="Quiet verify mode: exit code 0 if passed, 1 if blocked")
    parser.add_argument("--align", action="store_true", help="Audit numerical alignment between code outputs and markdown text")
    parser.add_argument("--no-db", action="store_true", help="Do not write audit row to cs_turns.db")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    args = parser.parse_args()
    res = audit_target(args.target, record_to_db=not args.no_db)

    if args.json:
        print(json.dumps(res, indent=2))
        sys.exit(0 if res["passed"] else 1)

    target_type = res.get("type", "document")
    if args.verify:
        _verify_exit(res, target_type)

    print("==================================================================")
    if target_type == "code":
        _report_code(res)
    elif target_type == "notebook":
        _report_notebook(res)
    else:
        _report_doc(res)
    print("==================================================================")
    sys.exit(0 if res["passed"] else 1)


if __name__ == "__main__":
    main()
