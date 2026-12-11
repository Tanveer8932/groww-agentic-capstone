"""Weekly-loop persistence (Phase 5): run lifecycle, themes, memberships, confusions, quotes,
actions, pulse revisions, canonical explainers with claim evidence, and reviewer findings.

* A run row is created ``pending``; :meth:`start` moves it to ``running`` only from ``pending``
  (a second concurrent execution of the same run is refused); a stale ``running`` row can be
  reclaimed (restart recovery). All artefacts are written by :meth:`finish` in **one**
  transaction together with the terminal status, so a crash leaves no partial artefacts.
* Terminal runs are immutable (DB trigger); a rerun is a new row with a higher
  ``analysis_revision`` and ``rerun_of`` pointing at the previous run.
* Every free-text value is re-scanned by the privacy detector before it is written.
* Explainers are identified per (topic, run), so a new weekly run never adds a revision to — or
  invalidates the approval of — an explainer approved earlier.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from groww_capstone.errors import StorageError
from groww_capstone.storage.db import Database, translate_integrity_error
from groww_capstone.storage.repositories import _ensure_sanitized
from groww_capstone.timeutils import isoformat_utc, utc_now


@dataclass(frozen=True)
class NewWeeklyRun:
    run_id: str
    run_key: str
    mode: str
    iso_week: str
    window_start: date
    window_end: date
    as_of_date: date
    period_label: str
    review_count: int
    dataset_revision: str
    analysis_revision: int
    min_reviews: int
    trigger_source: str
    rerun_of: str | None = None
    question_dataset_revision: str | None = None  # Phase 6
    question_grouping_version: str | None = None
    include_synthetic_questions: bool = False


@dataclass
class ThemeRow:
    theme_id: str
    rank: int
    key: str
    label: str
    description: str
    review_ids: Sequence[str]
    low_rating_count: int
    signal_terms: Sequence[str]
    method: str
    is_confusion: bool
    matched_terms: dict[str, Sequence[str]]


@dataclass
class PulseRow:
    pulse_id: str
    revision: int
    body_markdown: str
    word_count: int
    content_sha256: str
    structured: dict[str, Any]
    generation: str
    quotes: Sequence[dict[str, Any]]  # review_id, theme_id, text, start, end, review_text_sha256
    actions: Sequence[dict[str, Any]]  # theme_id, text, action_key, evidence_review_ids


@dataclass
class ExplainerRow:
    explainer_id: str
    revision: int
    topic_key: str
    factual_topic: str
    title: str
    summary: str
    bullets: Sequence[str]
    content_sha256: str
    scheme_id: str | None
    plan_type: str | None
    confusion_id: str | None
    related_review_ids: Sequence[str]
    sources: Sequence[dict[str, Any]]  # source_id, source_revision, official_url, last_checked
    claims: Sequence[dict[str, Any]]  # bullet_index, chunk_id, source_id, source_revision, start, end
    generation: str = "deterministic_extractive"
    origin: str = "review_confusion"  # review_confusion | recurring_questions | both (Phase 6)
    question_group_ids: Sequence[str] = ()


@dataclass
class WeeklyResult:
    run_id: str
    status: str
    eligible_review_count: int
    insufficient_reason: str | None = None
    clustering_method: str | None = None
    pulse_outcome: str | None = None
    pulse_incomplete_reason: str | None = None
    explainer_outcome: str | None = None
    error_code: str | None = None
    llm_requests: int = 0
    trace: list[dict[str, Any]] = field(default_factory=list)
    run_reviews: list[tuple[str, bool, str | None, str | None, bool]] = field(default_factory=list)
    themes: list[ThemeRow] = field(default_factory=list)
    confusions: list[dict[str, Any]] = field(default_factory=list)
    pulse: PulseRow | None = None
    explainer: ExplainerRow | None = None
    explainer_outcome_row: dict[str, Any] | None = None
    findings: list[dict[str, Any]] = field(default_factory=list)
    # ---- Phase 6
    explainers: list[ExplainerRow] = field(default_factory=list)  # every completed explainer
    explainer_topics: list[dict[str, Any]] = field(default_factory=list)  # every attempted topic
    question_analysis: Any = None  # feedback.question_frequency.FrequencyAnalysis


def _now() -> str:
    return isoformat_utc(utc_now())


class SqliteWeeklyRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    # -------------------------------------------------------------- lifecycle
    def find_by_key(self, run_key: str) -> sqlite3.Row | None:
        rows = self._db.query("SELECT * FROM weekly_runs WHERE run_key = ?", (run_key,))
        return rows[0] if rows else None

    def latest_matching(self, mode: str, iso_week: str, dataset_revision: str,
                        question_revision: str | None, grouping_version: str | None,
                        include_synthetic: bool) -> sqlite3.Row | None:
        """Phase 6 run identity: the latest run of exactly this review *and* question dataset."""
        rows = self._db.query(
            "SELECT * FROM weekly_runs WHERE mode = ? AND iso_week = ? AND dataset_revision = ?"
            " AND question_dataset_revision IS ? AND question_grouping_version IS ?"
            " AND include_synthetic_questions = ? ORDER BY analysis_revision DESC LIMIT 1",
            (mode, iso_week, dataset_revision, question_revision, grouping_version,
             int(include_synthetic)))
        return rows[0] if rows else None

    def explainer_topics(self, run_id: str) -> list[dict[str, Any]]:
        out = []
        for r in self._db.query("SELECT * FROM weekly_explainer_topics WHERE run_id = ?"
                                " ORDER BY position", (run_id,)):
            item = dict(r)
            item["question_group_ids"] = json.loads(item.pop("question_group_ids_json"))
            item["available_source_ids"] = json.loads(item.pop("available_source_ids_json"))
            out.append(item)
        return out

    def latest_for(self, mode: str, iso_week: str, dataset_revision: str) -> sqlite3.Row | None:
        rows = self._db.query(
            "SELECT * FROM weekly_runs WHERE mode = ? AND iso_week = ? AND dataset_revision = ?"
            " ORDER BY analysis_revision DESC LIMIT 1", (mode, iso_week, dataset_revision))
        return rows[0] if rows else None

    def create(self, run: NewWeeklyRun) -> None:
        _ensure_sanitized(run.period_label)
        now = _now()
        try:
            self._db.execute(
                "INSERT INTO weekly_runs (run_id, run_key, mode, iso_week, window_start, window_end,"
                " as_of_date, status, review_count, period_label, dataset_revision,"
                " analysis_revision, rerun_of, min_reviews, trigger_source, created_at, updated_at,"
                " question_dataset_revision, question_grouping_version,"
                " include_synthetic_questions)"
                " VALUES (?,?,?,?,?,?,?,'pending',?,?,?,?,?,?,?,?,?,?,?,?)",
                (run.run_id, run.run_key, run.mode, run.iso_week, run.window_start.isoformat(),
                 run.window_end.isoformat(), run.as_of_date.isoformat(), run.review_count,
                 run.period_label, run.dataset_revision, run.analysis_revision, run.rerun_of,
                 run.min_reviews, run.trigger_source, now, now, run.question_dataset_revision,
                 run.question_grouping_version, int(run.include_synthetic_questions)))
        except sqlite3.IntegrityError as exc:
            raise translate_integrity_error(exc) from None

    def start(self, run_id: str, at: datetime) -> None:
        with self._db.transaction() as conn:
            cur = conn.execute(
                "UPDATE weekly_runs SET status = 'running', started_at = ?, finished_at = NULL,"
                " updated_at = ? WHERE run_id = ? AND status = 'pending'",
                (isoformat_utc(at), _now(), run_id))
            if cur.rowcount != 1:
                raise StorageError("The weekly run is not pending; refusing a duplicate execution.")

    def reclaim_stale(self, run_id: str, stale_before: datetime) -> bool:
        """Restart recovery: a ``running`` row whose worker died returns to ``pending``."""
        with self._db.transaction() as conn:
            cur = conn.execute(
                "UPDATE weekly_runs SET status = 'pending', started_at = NULL, updated_at = ?"
                " WHERE run_id = ? AND status = 'running' AND started_at < ?",
                (_now(), run_id, isoformat_utc(stale_before)))
            return cur.rowcount == 1

    def fail(self, run_id: str, error_code: str, trace: list[dict[str, Any]],
             llm_requests: int = 0) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE weekly_runs SET status = 'failed', error_code = ?, trace_json = ?,"
                " llm_requests = ?, finished_at = ?, updated_at = ?"
                " WHERE run_id = ? AND status IN ('pending','running')",
                (error_code, json.dumps(trace), llm_requests, _now(), _now(), run_id))

    # -------------------------------------------------------------- terminal persistence
    def finish(self, r: WeeklyResult) -> None:
        texts: list[str | None] = [t.label for t in r.themes] + [t.description for t in r.themes]
        texts += [c["description"] for c in r.confusions]
        if r.pulse:
            texts += [r.pulse.body_markdown, json.dumps(r.pulse.structured)]
            texts += [q["text"] for q in r.pulse.quotes] + [a["text"] for a in r.pulse.actions]
        for e in r.explainers or ([r.explainer] if r.explainer else []):
            texts += [e.title, e.summary, *e.bullets]
        if r.question_analysis is not None:
            for g in r.question_analysis.groups:
                texts += [g.representative_question, g.display_label]
        _ensure_sanitized(*texts, json.dumps(r.trace))
        now = _now()
        try:
            with self._db.transaction() as conn:
                self._write(conn, r, now)
        except sqlite3.IntegrityError as exc:
            raise translate_integrity_error(exc) from None

    def _write(self, conn: sqlite3.Connection, r: WeeklyResult, now: str) -> None:
        for t in r.themes:
            conn.execute(
                "INSERT INTO themes (theme_id, run_id, rank, label, description, is_confusion,"
                " created_at, theme_key, review_count, low_rating_count, method, signal_terms)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (t.theme_id, r.run_id, t.rank, t.label, t.description, int(t.is_confusion), now,
                 t.key, len(t.review_ids), t.low_rating_count, t.method,
                 ",".join(t.signal_terms)))
            conn.executemany(
                "INSERT INTO theme_reviews (theme_id, review_id, run_id, is_primary, matched_terms)"
                " VALUES (?,?,?,1,?)",
                [(t.theme_id, rid, r.run_id, ",".join(t.matched_terms.get(rid, ())))
                 for rid in t.review_ids])
        conn.executemany(
            "INSERT INTO weekly_run_reviews (run_id, review_id, eligible, exclusion_reason,"
            " primary_theme_id, unclassified) VALUES (?,?,?,?,?,?)",
            [(r.run_id, rid, int(el), reason, theme, int(uncl))
             for rid, el, reason, theme, uncl in r.run_reviews])
        for c in r.confusions:
            conn.execute(
                "INSERT INTO weekly_confusions (confusion_id, run_id, category, description,"
                " factual_topic, review_ids_json, review_count, theme_ids_json, kinds_json,"
                " candidate_source_ids_json, evidence_sufficient, selected_for_explainer,"
                " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (c["confusion_id"], r.run_id, c["category"], c["description"], c["factual_topic"],
                 json.dumps(c["review_ids"]), len(c["review_ids"]), json.dumps(c["theme_ids"]),
                 json.dumps(c["kinds"], sort_keys=True), json.dumps(c["candidate_source_ids"]),
                 int(c["evidence_sufficient"]), int(c["selected"]), now))
        if r.pulse is not None:
            p = r.pulse
            conn.execute(
                "INSERT INTO weekly_pulses (pulse_id, run_id, revision, status, author,"
                " body_markdown, word_count, content_sha256, created_at, structured_json,"
                " reviewer_verdict, generation) VALUES (?,?,?,'in_review','agent',?,?,?,?,?,"
                "'pass',?)",
                (p.pulse_id, r.run_id, p.revision, p.body_markdown, p.word_count,
                 p.content_sha256, now, json.dumps(p.structured, sort_keys=True), p.generation))
            for pos, q in enumerate(p.quotes, start=1):
                conn.execute(
                    "INSERT INTO pulse_quotes (pulse_id, position, review_id, quote_text, theme_id,"
                    " start_offset, end_offset, review_text_sha256) VALUES (?,?,?,?,?,?,?,?)",
                    (p.pulse_id, pos, q["review_id"], q["text"], q["theme_id"], q["start"],
                     q["end"], q["review_text_sha256"]))
            for pos, a in enumerate(p.actions, start=1):
                conn.execute(
                    "INSERT INTO pulse_action_ideas (pulse_id, position, theme_id, idea_text,"
                    " evidence_review_ids_json, action_key) VALUES (?,?,?,?,?,?)",
                    (p.pulse_id, pos, a["theme_id"], a["text"],
                     json.dumps(list(a["evidence_review_ids"])), a["action_key"]))
        if r.question_analysis is not None:
            from groww_capstone.storage.question_frequency import (
                SqliteQuestionFrequencyRepository,
            )

            SqliteQuestionFrequencyRepository._write(conn, r.question_analysis)
        for e in r.explainers or ([r.explainer] if r.explainer is not None else []):
            conn.execute(
                "INSERT INTO canonical_explainers (explainer_id, revision, topic_key, scheme_name,"
                " status, bullets_json, bullet_count, content_sha256, approved_at, created_at,"
                " run_id, confusion_id, title, summary, factual_topic, scheme_id, plan_type,"
                " related_review_ids_json, generation, reviewer_verdict, origin,"
                " question_group_ids_json)"
                " VALUES (?,?,?,NULL,'in_review',?,?,?,NULL,?,?,?,?,?,?,?,?,?,?,'pass',?,?)",
                (e.explainer_id, e.revision, e.topic_key, json.dumps(list(e.bullets)),
                 len(e.bullets), e.content_sha256, now, r.run_id, e.confusion_id, e.title,
                 e.summary, e.factual_topic, e.scheme_id, e.plan_type,
                 json.dumps(list(e.related_review_ids)), e.generation, e.origin,
                 json.dumps(list(e.question_group_ids))))
            for pos, s in enumerate(e.sources, start=1):
                rev = conn.execute(
                    "SELECT source_revision_id FROM source_revisions WHERE source_id = ? AND"
                    " revision = ?", (s["source_id"], s["source_revision"])).fetchone()
                if rev is None:
                    raise StorageError("An explainer source revision is not stored.")
                conn.execute(
                    "INSERT INTO explainer_sources (explainer_id, revision, position, source_id,"
                    " source_revision_id, source_revision, official_url, last_checked_at)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    (e.explainer_id, e.revision, pos, s["source_id"], rev[0],
                     s["source_revision"], s["official_url"], s["last_checked"]))
            conn.executemany(
                "INSERT INTO explainer_claims (explainer_id, revision, bullet_index, chunk_id,"
                " source_id, source_revision, start_offset, end_offset) VALUES (?,?,?,?,?,?,?,?)",
                [(e.explainer_id, e.revision, c["bullet_index"], c["chunk_id"], c["source_id"],
                  c["source_revision"], c["start"], c["end"]) for c in e.claims])
        if r.explainer_outcome_row is not None:
            o = r.explainer_outcome_row
            conn.execute(
                "INSERT INTO weekly_explainer_outcomes (run_id, outcome, topic_key, confusion_id,"
                " explainer_id, explainer_revision, reason_codes, available_source_ids_json,"
                " created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (r.run_id, o["outcome"], o.get("topic_key"), o.get("confusion_id"),
                 o.get("explainer_id"), o.get("explainer_revision"),
                 ",".join(o.get("reason_codes", ())),
                 json.dumps(list(o.get("available_source_ids", ()))), now))
        for t in r.explainer_topics:
            conn.execute(
                "INSERT INTO weekly_explainer_topics (run_id, position, outcome, topic_key, origin,"
                " confusion_id, question_group_ids_json, explainer_id, explainer_revision,"
                " reason_codes, available_source_ids_json, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (r.run_id, t["position"], t["outcome"], t["topic_key"], t["origin"],
                 t.get("confusion_id"), json.dumps(list(t.get("question_group_ids", ()))),
                 t.get("explainer_id"), t.get("explainer_revision"),
                 ",".join(t.get("reason_codes", ())),
                 json.dumps(list(t.get("available_source_ids", ()))), now))
        for f in r.findings:
            conn.execute(
                "INSERT INTO weekly_reviewer_findings (finding_id, run_id, artifact, revision,"
                " check_name, passed, severity, code, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (f["finding_id"], r.run_id, f["artifact"], f.get("revision"), f["check"],
                 int(f["passed"]), f["severity"], f["code"], now))
        cur = conn.execute(
            "UPDATE weekly_runs SET status = ?, eligible_review_count = ?, insufficient_reason = ?,"
            " clustering_method = ?, pulse_outcome = ?, pulse_incomplete_reason = ?,"
            " explainer_outcome = ?, error_code = ?, llm_requests = ?, trace_json = ?,"
            " question_analysis_id = ?,"
            " finished_at = ?, updated_at = ? WHERE run_id = ? AND status = 'running'",
            (r.status, r.eligible_review_count, r.insufficient_reason, r.clustering_method,
             r.pulse_outcome, r.pulse_incomplete_reason, r.explainer_outcome, r.error_code,
             r.llm_requests, json.dumps(r.trace),
             r.question_analysis.analysis_id if r.question_analysis is not None else None,
             now, now, r.run_id))
        if cur.rowcount != 1:
            raise StorageError("The weekly run is no longer running; results were not stored.")

    # -------------------------------------------------------------- reads
    def review_weeks(self, dataset_kind: str) -> list[tuple[str, int]]:
        """(ISO week, stored review count) for one dataset kind, newest first."""
        rows = self._db.query(
            "SELECT iso_week, COUNT(*) AS n FROM reviews WHERE dataset_kind = ?"
            " GROUP BY iso_week ORDER BY iso_week DESC", (dataset_kind,))
        return [(r["iso_week"], int(r["n"])) for r in rows]

    def get(self, run_id: str) -> sqlite3.Row | None:
        rows = self._db.query("SELECT * FROM weekly_runs WHERE run_id = ?", (run_id,))
        return rows[0] if rows else None

    def list_runs(self, limit: int = 50) -> list[sqlite3.Row]:
        return self._db.query("SELECT * FROM weekly_runs ORDER BY created_at DESC, run_id LIMIT ?",
                              (limit,))

    def themes(self, run_id: str) -> list[sqlite3.Row]:
        return self._db.query("SELECT * FROM themes WHERE run_id = ? ORDER BY rank", (run_id,))

    def theme_members(self, theme_id: str) -> list[sqlite3.Row]:
        return self._db.query(
            "SELECT tr.review_id, tr.matched_terms, r.rating, r.review_date FROM theme_reviews tr"
            " JOIN reviews r ON r.review_id = tr.review_id WHERE tr.theme_id = ? AND"
            " tr.is_primary = 1 ORDER BY tr.review_id", (theme_id,))

    def persisted_theme_counts(self, run_id: str) -> dict[str, tuple[int, int]]:
        """theme_id -> (stored review_count, COUNT of persisted primary assignments)."""
        rows = self._db.query(
            "SELECT t.theme_id, t.review_count, COUNT(tr.review_id) AS n FROM themes t"
            " LEFT JOIN theme_reviews tr ON tr.theme_id = t.theme_id AND tr.is_primary = 1"
            " WHERE t.run_id = ? GROUP BY t.theme_id", (run_id,))
        return {r["theme_id"]: (r["review_count"], r["n"]) for r in rows}

    def run_reviews(self, run_id: str) -> list[sqlite3.Row]:
        return self._db.query(
            "SELECT * FROM weekly_run_reviews WHERE run_id = ? ORDER BY review_id", (run_id,))

    def confusions(self, run_id: str) -> list[sqlite3.Row]:
        return self._db.query(
            "SELECT * FROM weekly_confusions WHERE run_id = ? ORDER BY review_count DESC, category",
            (run_id,))

    def pulse(self, run_id: str) -> sqlite3.Row | None:
        rows = self._db.query(
            "SELECT * FROM weekly_pulses WHERE run_id = ? ORDER BY revision DESC LIMIT 1",
            (run_id,))
        return rows[0] if rows else None

    def quotes(self, pulse_id: str) -> list[sqlite3.Row]:
        return self._db.query("SELECT * FROM pulse_quotes WHERE pulse_id = ? ORDER BY position",
                              (pulse_id,))

    def actions(self, pulse_id: str) -> list[sqlite3.Row]:
        return self._db.query(
            "SELECT * FROM pulse_action_ideas WHERE pulse_id = ? ORDER BY position", (pulse_id,))

    def explainer_outcome(self, run_id: str) -> sqlite3.Row | None:
        rows = self._db.query("SELECT * FROM weekly_explainer_outcomes WHERE run_id = ?",
                              (run_id,))
        return rows[0] if rows else None

    def explainer(self, explainer_id: str, revision: int) -> sqlite3.Row | None:
        rows = self._db.query(
            "SELECT * FROM canonical_explainers WHERE explainer_id = ? AND revision = ?",
            (explainer_id, revision))
        return rows[0] if rows else None

    def explainer_sources(self, explainer_id: str, revision: int) -> list[sqlite3.Row]:
        return self._db.query(
            "SELECT es.*, s.title, s.verification_status FROM explainer_sources es"
            " JOIN sources s ON s.source_id = es.source_id"
            " WHERE es.explainer_id = ? AND es.revision = ? ORDER BY es.position",
            (explainer_id, revision))

    def explainer_claims(self, explainer_id: str, revision: int) -> list[sqlite3.Row]:
        return self._db.query(
            "SELECT * FROM explainer_claims WHERE explainer_id = ? AND revision = ?"
            " ORDER BY bullet_index", (explainer_id, revision))

    def list_explainers(self, *, status: str | None = None, topic_key: str | None = None
                        ) -> list[sqlite3.Row]:
        sql = "SELECT * FROM canonical_explainers WHERE 1=1"
        params: list[object] = []
        if status is not None:
            sql += " AND status = ?"
            params.append(status)
        if topic_key is not None:
            sql += " AND topic_key = ?"
            params.append(topic_key)
        return self._db.query(sql + " ORDER BY created_at DESC, explainer_id, revision",
                              tuple(params))

    def findings(self, run_id: str) -> list[sqlite3.Row]:
        return self._db.query(
            "SELECT * FROM weekly_reviewer_findings WHERE run_id = ? ORDER BY artifact, code",
            (run_id,))
