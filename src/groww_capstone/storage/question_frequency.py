"""Persistence for Phase 6 question-frequency analyses and the canonical reuse log.

* :meth:`SqliteQuestionFrequencyRepository.occurrences` reads the *eligible* sanitized question
  occurrences of one IST ISO week (the Phase 4 ``frequency_eligible`` flag plus the Phase 6 scope
  filter). Synthetic fixtures are excluded unless a demonstration explicitly asks for them.
* Analyses and groups are append-only and identified by a deterministic ID, so writing the same
  analysis twice is a no-op (``INSERT OR IGNORE``) and a changed question set is a *new* analysis.
* Only opaque IDs, codes, counts, similarity scores and already-sanitized / code-owned text are
  written; every text value is re-scanned before it is stored.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from groww_capstone.storage.db import Database, translate_integrity_error
from groww_capstone.storage.repositories import _ensure_sanitized
from groww_capstone.timeutils import isoformat_utc, parse_utc, utc_now

#: Orchestrator scope categories that are genuine factual mutual-fund questions.
FACTUAL_CATEGORIES = frozenset({"factual_scheme", "factual_general", "ambiguous_scheme",
                                "ambiguous_plan"})
#: Routes whose question is outside the supported factual scope (no registered source covers it).
EXCLUDED_ROUTES = frozenset({"unsupported", "refuse"})


@dataclass(frozen=True)
class QuestionOccurrence:
    """One eligible occurrence: opaque IDs, sanitized text, and orchestrator metadata."""

    occurrence_id: str
    question_id: str
    origin: str
    received_at: datetime
    iso_week: str
    text: str  # sanitized at intake (never raw input)
    text_sha256: str | None
    was_redacted: bool
    topic: str
    facet: str
    scheme_id: str | None
    scheme_name: str | None
    plan_type: str | None

    @property
    def synthetic(self) -> bool:
        return self.origin == "synthetic_fixture"


def scope_eligible(row: sqlite3.Row | dict[str, Any]) -> bool:
    """Factual, supported, mutual-fund scope. Legacy rows (no scope recorded) need factual intent."""
    category, route = row["scope_category"], row["route"]
    if category is None:
        return row["intent"] == "factual" and row["topic"] is not None
    return category in FACTUAL_CATEGORIES and route not in EXCLUDED_ROUTES


class SqliteQuestionFrequencyRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    # -------------------------------------------------------------- occurrences
    def occurrences(self, iso_week: str, *, include_synthetic: bool = False
                    ) -> list[QuestionOccurrence]:
        sql = ("SELECT occurrence_id, question_id, origin, received_at, iso_week, text_sanitized,"
               " text_sha256, was_redacted, intent, topic, factual_intent, scheme_id, scheme_name,"
               " plan_type, scope_category, route FROM investor_questions"
               " WHERE iso_week = ? AND frequency_eligible = 1")
        if not include_synthetic:
            sql += " AND origin <> 'synthetic_fixture'"
        rows = self._db.query(sql + " ORDER BY received_at, occurrence_id", (iso_week,))
        out = []
        for r in rows:
            if not scope_eligible(r):
                continue
            out.append(QuestionOccurrence(
                occurrence_id=r["occurrence_id"], question_id=r["question_id"], origin=r["origin"],
                received_at=parse_utc(r["received_at"]), iso_week=r["iso_week"],
                text=r["text_sanitized"], text_sha256=r["text_sha256"],
                was_redacted=bool(r["was_redacted"]), topic=r["topic"],
                facet=r["factual_intent"] or r["topic"], scheme_id=r["scheme_id"],
                scheme_name=r["scheme_name"], plan_type=r["plan_type"]))
        return out

    def occurrence_rows(self, occurrence_ids: list[str]) -> list[sqlite3.Row]:
        """Independent re-read for the weekly reviewer (metadata only, no text)."""
        if not occurrence_ids:
            return []
        marks = ",".join("?" for _ in occurrence_ids)
        return self._db.query(
            "SELECT occurrence_id, origin, iso_week, frequency_eligible, intent, topic,"
            " factual_intent, scheme_id, plan_type, scope_category, route, status"
            f" FROM investor_questions WHERE occurrence_id IN ({marks})", tuple(occurrence_ids))

    # -------------------------------------------------------------- analyses
    def save_analysis(self, analysis: Any, conn: sqlite3.Connection | None = None) -> None:
        """Store an analysis and its groups (idempotent: same deterministic ID → no-op)."""
        texts: list[str | None] = []
        for g in analysis.groups:
            texts += [g.representative_question, g.display_label]
        _ensure_sanitized(*texts)
        if conn is not None:
            self._write(conn, analysis)
            return
        try:
            with self._db.transaction() as c:
                self._write(c, analysis)
        except sqlite3.IntegrityError as exc:
            raise translate_integrity_error(exc) from None

    @staticmethod
    def _write(conn: sqlite3.Connection, a: Any) -> None:
        cur = conn.execute(
            "INSERT OR IGNORE INTO question_frequency_analyses (analysis_id, iso_week,"
            " include_synthetic, grouping_version, occurrence_fingerprint,"
            " eligible_occurrence_count, group_count, triggered_group_count, threshold, embedder,"
            " similarity_threshold, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (a.analysis_id, a.iso_week, int(a.include_synthetic), a.grouping_version,
             a.fingerprint, a.eligible_count, len(a.groups), len(a.triggered), a.threshold,
             a.embedder, a.similarity_threshold, isoformat_utc(utc_now())))
        if cur.rowcount == 0:
            return  # already stored (deterministic ID)
        conn.executemany(
            "INSERT INTO question_group_results (analysis_id, group_id, rank, iso_week,"
            " representative_question, display_label, normalized_intent, topic, facet, scheme_id,"
            " plan_type, occurrence_count, occurrence_ids_json, synthetic_occurrence_count,"
            " method, grouping_version, confidence_json, triggered)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(a.analysis_id, g.group_id, g.rank, a.iso_week, g.representative_question,
              g.display_label, g.normalized_intent, g.topic, g.facet, g.scheme_id, g.plan_type,
              g.count, json.dumps(list(g.occurrence_ids)), g.synthetic_count, g.method,
              a.grouping_version, json.dumps(g.confidence, sort_keys=True), int(g.triggered))
             for g in a.groups])

    def analysis(self, analysis_id: str) -> sqlite3.Row | None:
        rows = self._db.query("SELECT * FROM question_frequency_analyses WHERE analysis_id = ?",
                              (analysis_id,))
        return rows[0] if rows else None

    def latest_analysis(self, iso_week: str, include_synthetic: bool | None = None
                        ) -> sqlite3.Row | None:
        sql = "SELECT * FROM question_frequency_analyses WHERE iso_week = ?"
        params: list[object] = [iso_week]
        if include_synthetic is not None:
            sql += " AND include_synthetic = ?"
            params.append(int(include_synthetic))
        rows = self._db.query(sql + " ORDER BY created_at DESC, analysis_id LIMIT 1",
                              tuple(params))
        return rows[0] if rows else None

    def groups(self, analysis_id: str, *, triggered_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM question_group_results WHERE analysis_id = ?"
        if triggered_only:
            sql += " AND triggered = 1"
        out = []
        for r in self._db.query(sql + " ORDER BY rank", (analysis_id,)):
            item = dict(r)
            item["occurrence_ids"] = json.loads(item.pop("occurrence_ids_json"))
            item["confidence"] = json.loads(item.pop("confidence_json"))
            out.append(item)
        return out

    # -------------------------------------------------------------- canonical reuse log
    def reuse_history(self, *, explainer_id: str | None = None, question_id: str | None = None,
                      limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM canonical_reuse_log WHERE 1=1"
        params: list[object] = []
        if explainer_id is not None:
            sql += " AND explainer_id = ?"
            params.append(explainer_id)
        if question_id is not None:
            sql += " AND question_id = ?"
            params.append(question_id)
        return [dict(r) for r in self._db.query(sql + " ORDER BY created_at DESC LIMIT ?",
                                                (*params, limit))]
