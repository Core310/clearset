#!/usr/bin/env python3
"""
ClearSet Global Style Memory (`cs style`):
Cross-workspace SQLite ledger that learns writing rules, formatting habits,
and domain-specific stylometric targets from user feedback and accepted diffs.
"""

import datetime
import hashlib
import json
import os
import sqlite3
import statistics
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

from clearset.style_analyzer import (
    AI_FILLER_PHRASES,
    BLOTTO_ONLY_TOKENS,
    analyze_revision_diff,
    analyze_text_style,
    infer_domain as infer_domain,
    normalize_rule_key,
    rule_conflict_signature,
)

GLOBAL_STYLE_DB = Path.home() / ".cs" / "style_memory.db"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS style_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT, domain TEXT NOT NULL, rule_key TEXT NOT NULL,
    rule_text TEXT NOT NULL, category TEXT DEFAULT 'preference', source TEXT DEFAULT 'user_feedback',
    evidence_count INTEGER DEFAULT 1, confidence REAL DEFAULT 0.5, pinned INTEGER DEFAULT 0,
    status TEXT DEFAULT 'candidate', created_at TEXT, updated_at TEXT, UNIQUE(domain, rule_key)
);
CREATE TABLE IF NOT EXISTS style_examples (
    id INTEGER PRIMARY KEY AUTOINCREMENT, domain TEXT NOT NULL, file_path TEXT,
    source_kind TEXT DEFAULT 'accepted', before_text TEXT, after_text TEXT NOT NULL,
    content_hash TEXT NOT NULL, word_count INTEGER, sentence_count INTEGER,
    avg_sentence_len REAL, burstiness_cv REAL, avg_delta REAL, signals_json TEXT,
    created_at TEXT, UNIQUE(domain, content_hash)
);
CREATE TABLE IF NOT EXISTS domain_profiles (
    domain TEXT PRIMARY KEY, sample_count INTEGER DEFAULT 0, total_words INTEGER DEFAULT 0,
    avg_sentence_len REAL DEFAULT 0.0, median_sentence_len REAL DEFAULT 0.0,
    target_cv REAL DEFAULT 0.0, target_avg_delta REAL DEFAULT 0.0,
    avg_header_words REAL DEFAULT 0.0, em_dash_rate REAL DEFAULT 0.0, colon_rate REAL DEFAULT 0.0,
    learned_signals_json TEXT DEFAULT '[]', avoid_patterns_json TEXT DEFAULT '[]', updated_at TEXT
);
CREATE TABLE IF NOT EXISTS style_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id INTEGER, domain TEXT NOT NULL,
    rule_key TEXT NOT NULL, event_type TEXT NOT NULL, details TEXT, created_at TEXT
);
"""


def get_style_db_path(db_path: Optional[Path] = None) -> Path:
    """Resolve the global style memory database path."""
    if db_path is not None:
        return Path(db_path)
    env_path = os.environ.get("CLEARSET_STYLE_DB", "").strip()
    return Path(env_path) if env_path else GLOBAL_STYLE_DB


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat() + "Z"


def init_style_db(db_path: Optional[Path] = None) -> Path:
    """Initialize global SQLite tables for style rules, examples, and profiles."""
    resolved = get_style_db_path(db_path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(resolved)
    conn.executescript(_SCHEMA_SQL)
    conn.commit()
    conn.close()
    return resolved


def _maybe_promote_general(cur: sqlite3.Cursor, rule_key: str, now: str) -> None:
    """Promote a rule to 'general' when confirmed independently across >=2 domains."""
    cur.execute(
        "SELECT rule_text, category, COUNT(DISTINCT domain) FROM style_rules "
        "WHERE rule_key = ? AND domain != 'general' AND status != 'archived'",
        (rule_key,),
    )
    row = cur.fetchone()
    if not row or row[2] < 2:
        return
    conf = round(1.0 - (0.5 ** row[2]), 3)
    cur.execute(
        "INSERT INTO style_rules "
        "(domain, rule_key, rule_text, category, source, evidence_count, confidence, pinned, status, created_at, updated_at) "
        "VALUES ('general', ?, ?, ?, 'cross_domain', ?, ?, 0, 'active', ?, ?) "
        "ON CONFLICT(domain, rule_key) DO UPDATE SET "
        "evidence_count = MAX(style_rules.evidence_count, excluded.evidence_count), "
        "confidence = MAX(style_rules.confidence, excluded.confidence), "
        "status = CASE WHEN style_rules.status = 'archived' THEN 'archived' ELSE 'active' END, "
        "updated_at = excluded.updated_at",
        (rule_key, row[0], row[1], int(row[2]), conf, now, now),
    )


def _log_event(
    cur: sqlite3.Cursor, rule_id: int, domain: str, rule_key: str, event_type: str, details: str = ""
) -> None:
    cur.execute(
        "INSERT INTO style_events (rule_id, domain, rule_key, event_type, details, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (rule_id, domain, rule_key, event_type, details, _utc_now()),
    )


def _supersede_conflicts(
    cur: sqlite3.Cursor, domain: str, rule_text: str, new_key: str, now: str
) -> List[int]:
    """Archive existing opposing-polarity rules on the same topic inside domain."""
    new_pol, new_topic = rule_conflict_signature(rule_text)
    if not new_pol or not new_topic:
        return []
    rows = cur.execute(
        "SELECT id, rule_key, rule_text FROM style_rules "
        "WHERE domain = ? AND status != 'archived' AND rule_key != ?",
        (domain, new_key),
    ).fetchall()
    superseded_ids: List[int] = []
    for row in rows:
        old_pol, old_topic = rule_conflict_signature(row["rule_text"])
        if old_pol and old_pol != new_pol and old_topic:
            shared = new_topic & old_topic
            union = new_topic | old_topic
            if shared and (len(shared) >= 2 or len(shared) / len(union) >= 0.5):
                cur.execute(
                    "UPDATE style_rules SET status = 'archived', updated_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
                _log_event(
                    cur, int(row["id"]), domain, row["rule_key"], "superseded",
                    f"Superseded by '{rule_text}'",
                )
                superseded_ids.append(int(row["id"]))
    return superseded_ids


def _upsert_rule_row(cur: sqlite3.Cursor, existing: Any, fields: Dict[str, Any]) -> Dict[str, Any]:
    """Insert or reinforce a rule row inside an open transaction."""
    now = fields["now"]
    if existing:
        ev = int(existing["evidence_count"]) + 1
        pinned = 1 if (fields["pin"] or existing["pinned"]) else 0
        status = "archived" if (existing["status"] == "archived" and not fields["pin"]) else (
            "active" if (pinned or ev >= 2) else "candidate"
        )
        conf = round(1.0 - (0.5 ** ev), 3)
        cur.execute(
            "UPDATE style_rules SET rule_text = ?, evidence_count = ?, confidence = ?, pinned = ?, status = ?, updated_at = ? WHERE id = ?",
            (fields["rule_text"], ev, conf, pinned, status, now, existing["id"]),
        )
        rule_id = int(existing["id"])
        ev_type = "promoted" if existing["status"] == "candidate" and status == "active" else "reinforced"
        _log_event(cur, rule_id, fields["domain"], fields["rule_key"], ev_type, fields["rule_text"])
    else:
        ev, pinned = 1, (1 if fields["pin"] else 0)
        status = "active" if pinned else "candidate"
        conf = 0.85 if pinned else 0.5
        cur.execute(
            "INSERT INTO style_rules (domain, rule_key, rule_text, category, source, evidence_count, confidence, pinned, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (fields["domain"], fields["rule_key"], fields["rule_text"], fields["category"], fields["source"], ev, conf, pinned, status, now, now),
        )
        rule_id = int(cur.lastrowid or 0)
        _log_event(cur, rule_id, fields["domain"], fields["rule_key"], "created", fields["rule_text"])
    return {"id": rule_id, "evidence_count": ev, "confidence": conf, "status": status}


def record_style_rule(
    rule_text: str,
    domain: str = "general",
    category: str = "preference",
    source: str = "user_feedback",
    pin: bool = False,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Record or reinforce a style preference; promote to active after >=2 confirmations."""
    resolved = init_style_db(db_path)
    rule_key = normalize_rule_key(rule_text)
    now = _utc_now()
    conn = sqlite3.connect(resolved)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    superseded = (
        _supersede_conflicts(cur, domain, rule_text, rule_key, now)
        if source != "auto_diff"
        else []
    )
    existing = cur.execute("SELECT * FROM style_rules WHERE domain = ? AND rule_key = ?", (domain, rule_key)).fetchone()
    meta = _upsert_rule_row(
        cur, existing, {"domain": domain, "rule_key": rule_key, "rule_text": rule_text, "category": category, "source": source, "pin": pin, "now": now}
    )
    if domain != "general" and meta["status"] != "archived":
        _maybe_promote_general(cur, rule_key, now)
    conn.commit()
    conn.close()
    return {"domain": domain, "rule_key": rule_key, "rule_text": rule_text, "superseded": superseded, **meta}


def _collect_avoid_patterns(rows: List[sqlite3.Row]) -> List[str]:
    """Aggregate phrases consistently removed across revision diffs."""
    avoid_counts: Counter = Counter()
    for row in rows:
        if row["before_text"]:
            diff_res = analyze_revision_diff(row["before_text"], row["after_text"])
            for phrase in diff_res["avoided_phrases"]:
                avoid_counts[phrase] += 1
    return [p for p, _ in avoid_counts.most_common(20)]


def _compute_domain_stats(rows: List[sqlite3.Row], domain: str) -> Dict[str, Any]:
    """Compute equal-weight cross-sample statistics and recurring signals."""
    doc_freq: Counter = Counter()
    header_avgs, em_rates, colon_rates = [], [], []
    for row in rows:
        metrics = analyze_text_style(row["after_text"])
        if metrics["header_count"] > 0:
            header_avgs.append(metrics["avg_header_words"])
        em_rates.append(metrics["em_dash_rate"])
        colon_rates.append(metrics["colon_rate"])
        for sig in set(json.loads(row["signals_json"] or "[]")):
            if (domain == "pokebot" or sig not in BLOTTO_ONLY_TOKENS) and sig not in AI_FILLER_PHRASES:
                doc_freq[sig] += 1

    min_df = 2 if len(rows) >= 2 else 1
    return {
        "sample_count": len(rows),
        "total_words": sum(int(r["word_count"] or 0) for r in rows),
        "avg_sentence_len": round(statistics.mean(r["avg_sentence_len"] for r in rows), 2),
        "median_sentence_len": round(float(statistics.median(r["avg_sentence_len"] for r in rows)), 2),
        "target_cv": round(statistics.mean(r["burstiness_cv"] for r in rows), 3),
        "target_avg_delta": round(statistics.mean(r["avg_delta"] for r in rows), 2),
        "avg_header_words": round(statistics.mean(header_avgs), 2) if header_avgs else 0.0,
        "em_dash_rate": round(statistics.mean(em_rates), 2),
        "colon_rate": round(statistics.mean(colon_rates), 2),
        "learned_signals": [t for t, c in doc_freq.most_common(30) if c >= min_df],
        "avoid_patterns": _collect_avoid_patterns(rows),
    }


def rebuild_domain_profile(domain: str = "general", db_path: Optional[Path] = None) -> Dict[str, Any]:
    """Rebuild equal-weight stylometric stats and document-frequency signals."""
    resolved = init_style_db(db_path)
    conn = sqlite3.connect(resolved)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM style_examples WHERE domain = ?", (domain,)).fetchall()
    if not rows:
        conn.close()
        return {"domain": domain, "sample_count": 0}

    stats = _compute_domain_stats(rows, domain)
    conn.execute(
        "INSERT INTO domain_profiles "
        "(domain, sample_count, total_words, avg_sentence_len, median_sentence_len, "
        "target_cv, target_avg_delta, avg_header_words, em_dash_rate, colon_rate, "
        "learned_signals_json, avoid_patterns_json, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(domain) DO UPDATE SET sample_count=excluded.sample_count, "
        "total_words=excluded.total_words, avg_sentence_len=excluded.avg_sentence_len, "
        "median_sentence_len=excluded.median_sentence_len, target_cv=excluded.target_cv, "
        "target_avg_delta=excluded.target_avg_delta, avg_header_words=excluded.avg_header_words, "
        "em_dash_rate=excluded.em_dash_rate, colon_rate=excluded.colon_rate, "
        "learned_signals_json=excluded.learned_signals_json, avoid_patterns_json=excluded.avoid_patterns_json, "
        "updated_at=excluded.updated_at",
        (
            domain, stats["sample_count"], stats["total_words"], stats["avg_sentence_len"],
            stats["median_sentence_len"], stats["target_cv"], stats["target_avg_delta"],
            stats["avg_header_words"], stats["em_dash_rate"], stats["colon_rate"],
            json.dumps(stats["learned_signals"]), json.dumps(stats["avoid_patterns"]), _utc_now(),
        ),
    )
    conn.commit()
    conn.close()
    return {"domain": domain, **stats}


def record_accepted_sample(
    after_text: str,
    domain: str = "general",
    file_path: str = "",
    before_text: Optional[str] = None,
    source_kind: str = "accepted",
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Store an accepted human-edited sample and extract rules from optional before diff."""
    if os.path.basename(file_path) == "blotto.md" and domain != "pokebot":
        return {"status": "skipped", "reason": "blotto.md isolated to pokebot domain"}

    resolved = init_style_db(db_path)
    metrics = analyze_text_style(after_text)
    content_hash = hashlib.sha256(after_text.strip().encode("utf-8")).hexdigest()
    conn = sqlite3.connect(resolved)
    conn.execute(
        "INSERT INTO style_examples (domain, file_path, source_kind, before_text, after_text, content_hash, "
        "word_count, sentence_count, avg_sentence_len, burstiness_cv, avg_delta, signals_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(domain, content_hash) DO UPDATE SET "
        "before_text = COALESCE(excluded.before_text, style_examples.before_text), "
        "file_path = CASE WHEN excluded.file_path != '' THEN excluded.file_path ELSE style_examples.file_path END",
        (
            domain, file_path, source_kind, before_text, after_text, content_hash,
            metrics["word_count"], metrics["sentence_count"], metrics["avg_sentence_len"],
            metrics["burstiness_cv"], metrics["avg_delta"], json.dumps(metrics["signals"]), _utc_now(),
        ),
    )
    conn.commit()
    conn.close()

    inferred = []
    if before_text is not None and before_text.strip() != after_text.strip():
        for item in analyze_revision_diff(before_text, after_text)["inferred_rules"]:
            inferred.append(record_style_rule(item["rule_text"], domain=domain, category=item["category"], source="auto_diff", db_path=resolved))

    profile = rebuild_domain_profile(domain, db_path=resolved)
    return {"status": "ok", "domain": domain, "content_hash": content_hash[:12], "inferred_rules": inferred, "profile": profile}


def record_revision_diff(
    before_text: str, after_text: str, domain: str = "general", file_path: str = "", db_path: Optional[Path] = None
) -> Dict[str, Any]:
    """Record a before/after revision pair and update domain profile and rules."""
    return record_accepted_sample(after_text, domain=domain, file_path=file_path, before_text=before_text, source_kind="revision", db_path=db_path)


def _get_domain_json_list(
    column: str, domain: str = "general", db_path: Optional[Path] = None
) -> List[str]:
    """Shared read-only lookup for JSON list columns in domain_profiles."""
    resolved = get_style_db_path(db_path)
    if not resolved.exists() or column not in {"learned_signals_json", "avoid_patterns_json"}:
        return []
    try:
        conn = sqlite3.connect(resolved)
        domains = ("general", domain) if domain != "general" else ("general",)
        placeholders = ",".join("?" for _ in domains)
        rows = conn.execute(f"SELECT {column} FROM domain_profiles WHERE domain IN ({placeholders})", domains).fetchall()
        conn.close()
    except sqlite3.Error:
        return []
    seen: List[str] = []
    for (raw_json,) in rows:
        for term in json.loads(raw_json or "[]"):
            if term not in seen:
                seen.append(term)
    return seen


def get_learned_voice_signals(domain: str = "general", db_path: Optional[Path] = None) -> List[str]:
    """Read-only lookup of learned positive signals for domain + general."""
    return _get_domain_json_list("learned_signals_json", domain=domain, db_path=db_path)


def get_learned_avoid_patterns(domain: str = "general", db_path: Optional[Path] = None) -> List[str]:
    """Read-only lookup of phrases repeatedly stripped in domain + general diffs."""
    return _get_domain_json_list("avoid_patterns_json", domain=domain, db_path=db_path)


def get_style_summary(
    domain: str = "general", include_candidates: bool = False, db_path: Optional[Path] = None
) -> Dict[str, Any]:
    """Fetch active rules, optional candidates, and domain stats (read-only if missing)."""
    resolved = get_style_db_path(db_path)
    if not resolved.exists():
        return {"domain": domain, "rules": [], "profile": {}, "exemplars": []}

    conn = sqlite3.connect(resolved)
    conn.row_factory = sqlite3.Row
    domains = (domain, "general") if domain != "general" else ("general",)
    placeholders = ",".join("?" for _ in domains)
    status_clause = "('active', 'candidate')" if include_candidates else "('active')"
    rules = [
        dict(r)
        for r in conn.execute(
            f"SELECT id, domain, rule_key, rule_text, category, source, evidence_count, confidence, pinned, status "
            f"FROM style_rules WHERE domain IN ({placeholders}) AND status IN {status_clause} "
            f"ORDER BY CASE WHEN domain = ? THEN 0 ELSE 1 END, pinned DESC, confidence DESC, id DESC",
            domains + (domain,),
        ).fetchall()
    ]
    prof_row = conn.execute("SELECT * FROM domain_profiles WHERE domain = ?", (domain,)).fetchone()
    if not prof_row and domain != "general":
        prof_row = conn.execute("SELECT * FROM domain_profiles WHERE domain = 'general'").fetchone()
    profile = dict(prof_row) if prof_row else {}
    if profile:
        profile["learned_signals"] = json.loads(profile.pop("learned_signals_json", "[]"))
        profile["avoid_patterns"] = json.loads(profile.pop("avoid_patterns_json", "[]"))
    exemplars = [
        {"file_path": r["file_path"], "word_count": r["word_count"], "excerpt": r["after_text"][:450].strip()}
        for r in conn.execute(
            f"SELECT file_path, word_count, after_text FROM style_examples WHERE domain IN ({placeholders}) "
            f"ORDER BY CASE WHEN domain = ? THEN 0 ELSE 1 END, id DESC LIMIT 2",
            domains + (domain,),
        ).fetchall()
    ]
    conn.close()
    return {"domain": domain, "rules": rules, "profile": profile, "exemplars": exemplars}


def format_style_prompt(
    domain: str = "general", max_rules: int = 10, exemplars: int = 2, db_path: Optional[Path] = None
) -> str:
    """Render a compact token-budgeted style brief for agent prompt injection."""
    summary = get_style_summary(domain=domain, include_candidates=False, db_path=db_path)
    rules, profile = summary["rules"][:max_rules], summary["profile"]
    lines = [f"## Learned Style Profile ({domain})"]
    lines.append("Active rules:" if rules else "- No promoted rules recorded yet; use `cs style learn` to record feedback.")
    for r in rules:
        lines.append(f"- {r['rule_text']} [{r['domain']}, conf={r['confidence']}]")
    if profile:
        lines.append(
            f"Targets ({profile.get('sample_count', 0)} samples): avg sentence {profile.get('avg_sentence_len', 0)}w, "
            f"CV {profile.get('target_cv', 0)}, avg header {profile.get('avg_header_words', 0)}w"
        )
        if profile.get("avoid_patterns"):
            lines.append(f"Recently stripped phrases: {', '.join(profile['avoid_patterns'][:10])}")
    if exemplars > 0 and summary["exemplars"]:
        lines.append("Recent accepted excerpts:")
        for ex in summary["exemplars"][:exemplars]:
            lines.append(f"- [{os.path.basename(ex['file_path'] or 'sample')}]: {ex['excerpt']}")
    return "\n".join(lines)


def get_style_history(
    domain: Optional[str] = None, limit: int = 20, db_path: Optional[Path] = None
) -> List[Dict[str, Any]]:
    """Fetch recent style rule lifecycle events (created, promoted, superseded, archived)."""
    resolved = get_style_db_path(db_path)
    if not resolved.exists():
        return []
    try:
        conn = sqlite3.connect(resolved)
        conn.row_factory = sqlite3.Row
        if domain:
            rows = conn.execute(
                "SELECT * FROM style_events WHERE domain = ? ORDER BY id DESC LIMIT ?",
                (domain, limit),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM style_events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    except sqlite3.Error:
        return []


def forget_style_rule(
    rule_id_or_key: str, domain: Optional[str] = None, db_path: Optional[Path] = None
) -> bool:
    """Archive a rule by numeric ID or normalized key."""
    resolved = get_style_db_path(db_path)
    if not resolved.exists():
        return False
    conn = sqlite3.connect(resolved)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    now = _utc_now()
    if rule_id_or_key.isdigit():
        where, params = "id = ?", (int(rule_id_or_key),)
    elif domain:
        where, params = "domain = ? AND rule_key = ?", (domain, normalize_rule_key(rule_id_or_key))
    else:
        where, params = "rule_key = ?", (normalize_rule_key(rule_id_or_key),)
    targets = cur.execute(f"SELECT id, domain, rule_key, rule_text FROM style_rules WHERE {where}", params).fetchall()
    cur.execute(f"UPDATE style_rules SET status = 'archived', updated_at = ? WHERE {where}", (now,) + params)
    changed = cur.rowcount > 0
    for t in targets:
        _log_event(cur, int(t["id"]), t["domain"], t["rule_key"], "archived", t["rule_text"])
    conn.commit()
    conn.close()
    return changed
