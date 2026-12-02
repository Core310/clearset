#!/usr/bin/env python3
"""
Pure text stylometric and revision-diff analyzer for ClearSet style learning.
Zero database or filesystem side effects.
"""

import math
import re
import statistics
from collections import Counter
from typing import Any, Dict, List, Optional, Set, Tuple

STOPWORDS: Set[str] = {
    "the", "a", "an", "and", "or", "but", "if", "then", "else", "when", "while",
    "of", "in", "on", "at", "to", "for", "from", "by", "with", "about", "as",
    "into", "like", "through", "after", "over", "between", "out", "against",
    "is", "are", "was", "were", "be", "been", "being", "have", "has", "had",
    "do", "does", "did", "will", "would", "could", "should", "can", "may",
    "might", "must", "shall", "this", "that", "these", "those", "it", "its",
    "they", "them", "their", "we", "our", "you", "your", "i", "my", "me",
    "he", "she", "his", "her", "who", "which", "what", "where", "why", "how",
    "all", "any", "both", "each", "few", "more", "most", "other", "some",
    "such", "no", "nor", "not", "only", "own", "same", "so", "than", "too",
    "very", "just", "also", "still", "even", "here", "there", "up", "down",
}

BLOTTO_ONLY_TOKENS: Set[str] = {
    "again note", "to start off", "before starting", "initially i had",
    "trivially", "castle", "castles", "soldier", "soldiers",
}

AI_FILLER_PHRASES: Tuple[str, ...] = (
    "furthermore", "moreover", "delve", "delving", "crucial", "pivotal",
    "paramount", "beacon", "tapestry", "multifaceted", "ever-evolving",
    "it is worth noting", "it is important to note", "underscores",
    "sheds light on", "testament to", "in conclusion", "to summarize",
    "in summary", "in today's", "realm of", "a myriad of", "at its core",
)

_ABBREVIATIONS: Tuple[str, ...] = (
    "e.g.", "i.e.", "vs.", "Dr.", "Mr.", "Mrs.", "Ms.", "No.", "D.C.",
    "U.S.", "et al.",
)

DOMAIN_KEYWORDS: Dict[str, str] = {
    "ethical_and_responsible_ai": "aiethics",
    "aiethics": "aiethics",
    "cs4083": "aiethics",
    "cs5083": "aiethics",
    "database_management_systems": "dbms",
    "dbms": "dbms",
    "data_mining": "datamining",
    "gender_and_global_politics": "wgs",
    "capstone": "capstone",
    "thesis": "thesis",
    "sequoiacap-pokebot": "pokebot",
    "pokebot": "pokebot",
    "clearset": "technical",
    "home_lab": "technical",
    "ansible_playbooks": "technical",
    "car_scraper": "technical",
}


def infer_domain(workspace: Any = None, file_path: Any = None) -> str:
    """Infer a coarse writing domain from file or workspace path."""
    joined = " ".join(p.lower() for p in (file_path, str(workspace) if workspace else None) if p)
    for keyword, domain in DOMAIN_KEYWORDS.items():
        if keyword in joined:
            return domain
    if workspace is not None:
        name = re.sub(r"[^a-z0-9]+", "_", workspace.name.lower()).strip("_")
        if name and not name.startswith("tmp"):
            return name
    return "general"


def strip_non_prose(text: str) -> str:
    """Remove fenced code blocks, display math, headings, and table rows."""
    cleaned = re.sub(r"```[\s\S]*?```", " ", text)
    cleaned = re.sub(r"\\\[[\s\S]*?\\\]", " ", cleaned)
    cleaned = re.sub(r"\$\$[\s\S]*?\$\$", " ", cleaned)
    lines = []
    for line in cleaned.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("|"):
            continue
        lines.append(s)
    return "\n".join(lines)


def split_prose_sentences(prose: str) -> List[str]:
    """Split prose into sentences while preserving common abbreviations."""
    work = prose
    for idx, abbr in enumerate(_ABBREVIATIONS):
        work = work.replace(abbr, f"__ABBR_{idx}__")
    raw = re.split(r"(?<=[.!?])\s+", work)
    sentences = []
    for item in raw:
        s = item.strip()
        if not s:
            continue
        for idx, abbr in enumerate(_ABBREVIATIONS):
            s = s.replace(f"__ABBR_{idx}__", abbr)
        if len(s.split()) >= 2:
            sentences.append(s)
    return sentences


def extract_heading_stats(text: str) -> Dict[str, Any]:
    """Compute markdown heading count and mean header word count outside code."""
    no_code = re.sub(r"```[\s\S]*?```", "", text)
    headings = re.findall(r"^\s*#{1,6}\s+(.+)$", no_code, flags=re.MULTILINE)
    lengths = []
    for hdr in headings:
        clean_hdr = re.sub(r"^\d+(?:\.\d+)*[.)]?\s*", "", hdr.strip())
        words = re.findall(r"[A-Za-z0-9_'-]+", clean_hdr)
        if words:
            lengths.append(len(words))
    avg_words = round(sum(lengths) / len(lengths), 2) if lengths else 0.0
    return {"header_count": len(lengths), "avg_header_words": avg_words}


def _extract_candidate_signals(sentences: List[str]) -> List[str]:
    """Extract distinctive recurring unigrams and bigrams from prose."""
    counts: Counter = Counter()
    for sent in sentences:
        tokens = re.findall(r"[a-z][a-z']{2,}", sent.lower())
        for tok in tokens:
            if tok not in STOPWORDS:
                counts[tok] += 1
        for i in range(len(tokens) - 1):
            w1, w2 = tokens[i], tokens[i + 1]
            if w1 not in STOPWORDS or w2 not in STOPWORDS:
                if w1 not in STOPWORDS and w2 not in STOPWORDS:
                    counts[f"{w1} {w2}"] += 1
    return [term for term, _ in counts.most_common(40)]


def _count_prose_punctuation(prose: str) -> Dict[str, int]:
    """Count em-dashes, prose hyphens, colons outside URLs/times, and bold bullets."""
    no_urls = re.sub(r"https?://\S+", " ", prose)
    em_dashes = len(re.findall(r"—|--|\s-\s", no_urls))
    hyphen_words = len(re.findall(r"\b[A-Za-z]+-[A-Za-z]+\b", no_urls))
    no_times = re.sub(r"\b\d{1,2}:\d{2}\b", " ", no_urls)
    colons = no_times.count(":")
    bold_bullets = len(
        re.findall(r"^\s*-\s+\*\*[^*\n]+\*\*\s*:", prose, flags=re.MULTILINE)
    )
    return {
        "em_dash_count": em_dashes,
        "hyphen_word_count": hyphen_words,
        "colon_count": colons,
        "bold_bullet_labels": bold_bullets,
    }


_PASSIVE_RE = re.compile(
    r"\b(?:is|are|was|were|be|been|being)\s+[a-z]+(?:ed|en)\b", re.IGNORECASE
)
_NEG_POLARITY = {"avoid", "never", "no", "omit", "strip", "drop", "minimize", "ban", "without", "skip"}
_POS_POLARITY = {"use", "include", "add", "keep", "allow", "prefer", "format", "require", "always"}


def _passive_ratio(sentences: List[str]) -> float:
    """Fraction of sentences containing passive auxiliary+participle forms."""
    if not sentences:
        return 0.0
    hits = sum(1 for s in sentences if _PASSIVE_RE.search(s))
    return round(hits / len(sentences), 3)


def analyze_text_style(text: str) -> Dict[str, Any]:
    """Compute structural, cadence, punctuation, and phrase metrics for a document."""
    prose = strip_non_prose(text)
    sentences = split_prose_sentences(prose)
    words = re.findall(r"\b[A-Za-z0-9_'-]+\b", prose)
    sent_lengths = [len(re.findall(r"\b[A-Za-z0-9_'-]+\b", s)) for s in sentences]
    sent_lengths = [n for n in sent_lengths if n > 0]

    word_count = len(words)
    sent_count = len(sent_lengths)
    avg_len = sum(sent_lengths) / sent_count if sent_count else 0.0
    med_len = statistics.median(sent_lengths) if sent_count else 0.0
    variance = (
        sum((n - avg_len) ** 2 for n in sent_lengths) / sent_count if sent_count else 0.0
    )
    cv = (math.sqrt(variance) / avg_len) if avg_len > 0 else 0.0
    deltas = [
        abs(sent_lengths[i] - sent_lengths[i - 1]) for i in range(1, len(sent_lengths))
    ]
    avg_delta = sum(deltas) / len(deltas) if deltas else 0.0
    ttr = round(len({w.lower() for w in words}) / word_count, 3) if word_count else 0.0

    hdr_stats = extract_heading_stats(text)
    punct = _count_prose_punctuation(prose)
    scale = max(word_count / 100.0, 0.5)

    return {
        "word_count": word_count,
        "sentence_count": sent_count,
        "avg_sentence_len": round(avg_len, 2),
        "median_sentence_len": round(float(med_len), 2),
        "burstiness_cv": round(cv, 3),
        "avg_delta": round(avg_delta, 2),
        "lexical_diversity": ttr,
        "passive_ratio": _passive_ratio(sentences),
        "header_count": hdr_stats["header_count"],
        "avg_header_words": hdr_stats["avg_header_words"],
        "em_dash_count": punct["em_dash_count"],
        "hyphen_word_count": punct["hyphen_word_count"],
        "em_dash_rate": round((punct["em_dash_count"] + punct["hyphen_word_count"]) / scale, 2),
        "colon_count": punct["colon_count"],
        "colon_rate": round(punct["colon_count"] / scale, 2),
        "bold_bullet_labels": punct["bold_bullet_labels"],
        "has_bibtex": bool(re.search(r"```bibtex\b", text, flags=re.IGNORECASE)),
        "signals": _extract_candidate_signals(sentences),
    }


def normalize_rule_key(rule_text: str) -> str:
    """Create a deterministic normalized key for deduplicating similar rules."""
    tokens = re.findall(r"[a-z0-9]+", rule_text.lower())
    filtered = [t for t in tokens if t not in {"the", "a", "an", "to", "in", "for", "of"}]
    return "_".join(filtered[:10]) if filtered else "rule"


def rule_conflict_signature(rule_text: str) -> Tuple[Optional[str], Set[str]]:
    """Extract (polarity, topic_tokens) to detect opposing preference updates."""
    tokens = [t for t in re.findall(r"[a-z0-9]+", rule_text.lower()) if t not in STOPWORDS]
    polarity: Optional[str] = None
    if any(t in _NEG_POLARITY for t in tokens):
        polarity = "neg"
    elif any(t in _POS_POLARITY for t in tokens):
        polarity = "pos"
    topic = {t for t in tokens if t not in _NEG_POLARITY and t not in _POS_POLARITY and len(t) >= 3}
    return polarity, topic


def _detect_structural_shifts(
    before_m: Dict[str, Any], after_m: Dict[str, Any]
) -> List[Dict[str, str]]:
    """Infer concrete formatting and length preferences from before/after metrics."""
    b_hy = before_m["em_dash_count"] + before_m["hyphen_word_count"]
    a_hy = after_m["em_dash_count"] + after_m["hyphen_word_count"]
    checks = [
        (
            before_m["header_count"] > 0 and after_m["header_count"] > 0
            and before_m["avg_header_words"] >= 3.5 and after_m["avg_header_words"] <= 3.1,
            "Keep section headers concise (2-3 words max)",
            "formatting",
        ),
        (
            before_m["bold_bullet_labels"] > 0 and after_m["bold_bullet_labels"] == 0,
            "Write plain bullet items without bolded lead-in labels",
            "formatting",
        ),
        (b_hy >= 2 and a_hy == 0, "Avoid em-dashes and unnecessary hyphens in prose", "formatting"),
        (before_m["colon_count"] >= 2 and after_m["colon_count"] == 0, "Minimize colons inside prose sentences", "formatting"),
        (not before_m["has_bibtex"] and after_m["has_bibtex"], "Format references inside a BibTeX codeblock", "formatting"),
        (
            before_m["word_count"] >= 360 and 160 <= after_m["word_count"] <= 320
            and after_m["word_count"] <= before_m["word_count"] * 0.78,
            "Keep reflection drafts concise around 250-300 words",
            "structure",
        ),
        (
            before_m["sentence_count"] >= 3 and before_m["passive_ratio"] >= 0.35
            and after_m["passive_ratio"] <= 0.15,
            "Prefer active voice over passive constructions",
            "tone",
        ),
    ]
    return [
        {"rule_text": text, "category": cat, "rule_key": normalize_rule_key(text)}
        for cond, text, cat in checks
        if cond
    ]


def _detect_removed_phrases(before_text: str, after_text: str) -> List[str]:
    """Identify AI filler phrases and formal sentence openers removed during revision."""
    before_low = strip_non_prose(before_text).lower()
    after_low = strip_non_prose(after_text).lower()
    removed: List[str] = []

    for phrase in AI_FILLER_PHRASES:
        pat = r"\b" + re.escape(phrase) + r"\b"
        if re.search(pat, before_low) and not re.search(pat, after_low):
            removed.append(phrase)

    before_starts = set(
        m.group(1).lower()
        for m in re.finditer(r"(?:^|[.!?]\s+)([A-Za-z]+),", before_low)
    )
    after_starts = set(
        m.group(1).lower()
        for m in re.finditer(r"(?:^|[.!?]\s+)([A-Za-z]+),", after_low)
    )
    for opener in sorted(before_starts - after_starts):
        if opener not in STOPWORDS and len(opener) >= 4:
            removed.append(f"{opener},")
    return removed[:15]


def analyze_revision_diff(before_text: str, after_text: str) -> Dict[str, Any]:
    """Compare an initial draft against a user-refined version to extract style rules."""
    before_m = analyze_text_style(before_text)
    after_m = analyze_text_style(after_text)
    inferred_rules = _detect_structural_shifts(before_m, after_m)
    avoided_phrases = _detect_removed_phrases(before_text, after_text)

    for phrase in avoided_phrases:
        if phrase in AI_FILLER_PHRASES or phrase.endswith(","):
            inferred_rules.append({
                "rule_text": f"Avoid phrase '{phrase}' in prose",
                "category": "banned",
                "rule_key": normalize_rule_key(f"avoid phrase {phrase}"),
            })

    return {
        "inferred_rules": inferred_rules,
        "avoided_phrases": avoided_phrases,
        "metrics_before": before_m,
        "metrics_after": after_m,
    }
