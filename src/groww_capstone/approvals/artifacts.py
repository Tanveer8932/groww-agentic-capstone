"""Reviewable artefacts: the exact content an approver sees and approves (Phase 7).

One :class:`ArtifactSnapshot` per *current* revision of a reply draft, weekly pulse, or canonical
explainer. ``content`` is the exact customer-/reader-facing text; ``content_sha256`` is the stored
binding hash, re-verified against the stored fields every time a snapshot is loaded
(``integrity_ok``). Target IDs follow the Phase 2 schema: reply drafts by ``draft_id``, weekly
pulses by ``run_id`` (revisions are rows of ``weekly_pulses``), explainers by ``explainer_id``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from groww_capstone.approvals.binding import content_sha256
from groww_capstone.feedback.previews import render_explainer_content
from groww_capstone.investor.drafts import customer_text
from groww_capstone.models.common import sha256_text
from groww_capstone.models.enums import TargetType
from groww_capstone.storage.db import Database

REPLY_KINDS_LABEL = {
    "factual": "Investor factual reply",
    "refusal": "Investor refusal draft",
    "clarification": "Investor clarification draft",
    "insufficient_evidence": "Investor insufficient-evidence draft",
}


@dataclass
class ArtifactSnapshot:
    target_type: TargetType
    target_id: str
    revision: int
    status: str
    label: str
    content: str
    content_sha256: str
    integrity_ok: bool
    author: str
    synthetic: bool = False  # built from synthetic (labelled) questions
    historical: bool = False  # built from historical review data
    citations: list[dict[str, Any]] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    reviewer_verdict: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str]:
        return (self.target_type.value, self.target_id)


# ------------------------------------------------------------------ reply drafts
def reply_payload_sha256(kind: str, body: str, *, citation_url: str | None = None,
                         citation_revision: int | None = None,
                         sources_last_updated: str | None = None,
                         educational_url: str | None = None) -> str:
    """Identical to ``storage.repositories.reply_content_sha256`` for stored revision rows."""
    payload: dict[str, str] = {"kind": kind, "body": body}
    if kind == "refusal" and educational_url:
        payload["educational_url"] = educational_url
    if kind == "factual":
        payload["citation_url"] = citation_url or ""
        payload["citation_revision"] = str(citation_revision)
        payload["sources_last_updated"] = sources_last_updated or ""
    return sha256_text(json.dumps(payload, sort_keys=True))


_REPLY_SQL = (
    "SELECT d.draft_id, d.question_id, d.kind, d.status, d.current_revision, d.reviewer_verdict,"
    " r.revision, r.author, r.body, r.routing_note, r.citation_source_id,"
    " r.citation_source_revision, r.sources_last_updated, r.topic, r.scheme_id, r.plan_type,"
    " r.educational_source_id, r.educational_source_revision, r.documents_attempted_json,"
    " r.clarification_options_json, r.reason_code, r.generation, r.content_sha256,"
    " r.created_at AS revision_created_at,"
    " sc.official_url AS citation_url, sc.title AS citation_title,"
    " se.official_url AS educational_url, se.title AS educational_title,"
    " q.status AS question_status, q.origin AS question_origin, q.iso_week,"
    " q.factual_intent, q.intent, q.text_sanitized AS question_text"
    " FROM reply_drafts d JOIN reply_draft_revisions r ON r.draft_id = d.draft_id"
    " JOIN investor_questions q ON q.question_id = d.question_id"
    " LEFT JOIN sources sc ON sc.source_id = r.citation_source_id"
    " LEFT JOIN sources se ON se.source_id = r.educational_source_id")


def _reply_view(row: Any) -> dict[str, Any]:
    v = dict(row)
    v["documents_attempted"] = json.loads(v.pop("documents_attempted_json") or "[]")
    v["clarification_options"] = json.loads(v.pop("clarification_options_json") or "[]")
    return v


def reply_revision(db: Database, draft_id: str, revision: int | None = None
                   ) -> dict[str, Any] | None:
    if revision is None:
        rows = db.query(_REPLY_SQL + " WHERE d.draft_id = ? AND r.revision = d.current_revision",
                        (draft_id,))
    else:
        rows = db.query(_REPLY_SQL + " WHERE d.draft_id = ? AND r.revision = ?",
                        (draft_id, revision))
    return _reply_view(rows[0]) if rows else None


def reply_snapshot(db: Database, draft_id: str) -> ArtifactSnapshot | None:
    v = reply_revision(db, draft_id)
    if v is None:
        return None
    expected = reply_payload_sha256(
        v["kind"], v["body"], citation_url=v["citation_url"],
        citation_revision=v["citation_source_revision"],
        sources_last_updated=v["sources_last_updated"], educational_url=v["educational_url"])
    rev = v["revision"]
    reviews = db.query("SELECT * FROM reviewer_results WHERE draft_id = ? AND revision = ?"
                       " ORDER BY review_round DESC LIMIT 1", (draft_id, rev))
    findings: list[dict[str, Any]] = []
    verdict = None
    if reviews:
        verdict = reviews[0]["verdict"]
        findings = [dict(f) for f in db.query(
            "SELECT check_name, detail_code, severity, passed FROM reviewer_findings WHERE"
            " draft_id = ? AND revision = ? AND review_round = ? ORDER BY check_name, detail_code",
            (draft_id, rev, reviews[0]["review_round"]))]
    citations = []
    if v["citation_url"]:
        citations.append({"source_id": v["citation_source_id"], "title": v["citation_title"],
                          "url": v["citation_url"], "revision": v["citation_source_revision"],
                          "last_updated": v["sources_last_updated"]})
    if v["educational_url"]:
        citations.append({"source_id": v["educational_source_id"],
                          "title": v["educational_title"], "url": v["educational_url"],
                          "revision": v["educational_source_revision"], "educational": True})
    return ArtifactSnapshot(
        target_type=TargetType.REPLY_DRAFT, target_id=draft_id, revision=rev,
        status=v["status"], label=REPLY_KINDS_LABEL.get(v["kind"], "Investor draft"),
        content=customer_text(v), content_sha256=v["content_sha256"],
        integrity_ok=expected == v["content_sha256"], author=v["author"],
        synthetic=v["question_origin"] == "synthetic_fixture", citations=citations,
        findings=findings, reviewer_verdict=verdict,
        meta={"kind": v["kind"], "question_id": v["question_id"],
              "question_status": v["question_status"], "question_text": v["question_text"],
              "question_origin": v["question_origin"], "topic": v["topic"],
              "scheme_id": v["scheme_id"], "plan_type": v["plan_type"],
              "generation": v["generation"], "body": v["body"], "iso_week": v["iso_week"]})


# ------------------------------------------------------------------ weekly pulses
def pulse_revision(db: Database, run_id: str, revision: int | None = None) -> Any:
    if revision is None:
        rows = db.query("SELECT * FROM weekly_pulses WHERE run_id = ? ORDER BY revision DESC"
                        " LIMIT 1", (run_id,))
    else:
        rows = db.query("SELECT * FROM weekly_pulses WHERE run_id = ? AND revision = ?",
                        (run_id, revision))
    return rows[0] if rows else None


def pulse_snapshot(db: Database, run_id: str) -> ArtifactSnapshot | None:
    p = pulse_revision(db, run_id)
    if p is None:
        return None
    run = db.query("SELECT * FROM weekly_runs WHERE run_id = ?", (run_id,))[0]
    findings = [dict(f) for f in db.query(
        "SELECT check_name, code AS detail_code, severity, passed FROM weekly_reviewer_findings"
        " WHERE run_id = ? AND artifact = 'pulse' AND (revision IS NULL OR revision = ?)"
        " ORDER BY check_name, code", (run_id, p["revision"]))]
    quotes = db.query("SELECT position, review_id, quote_text FROM pulse_quotes WHERE pulse_id = ?"
                      " ORDER BY position", (p["pulse_id"],))
    actions = db.query("SELECT position, theme_id, idea_text, action_key FROM pulse_action_ideas"
                       " WHERE pulse_id = ? ORDER BY position", (p["pulse_id"],))
    return ArtifactSnapshot(
        target_type=TargetType.WEEKLY_PULSE, target_id=run_id, revision=p["revision"],
        status=p["status"], label=f"Weekly pulse {run['iso_week']}",
        content=p["body_markdown"], content_sha256=p["content_sha256"],
        integrity_ok=content_sha256(p["body_markdown"]) == p["content_sha256"],
        author=p["author"], synthetic=bool(run["include_synthetic_questions"]),
        historical=run["mode"] == "historical", findings=findings,
        reviewer_verdict=p["reviewer_verdict"],
        meta={"pulse_id": p["pulse_id"], "iso_week": run["iso_week"], "mode": run["mode"],
              "period_label": run["period_label"], "word_count": p["word_count"],
              "run_status": run["status"], "quotes": len(quotes), "actions": len(actions),
              "action_ideas": [a["idea_text"] for a in actions]})


# ------------------------------------------------------------------ canonical explainers
def explainer_revision(db: Database, explainer_id: str, revision: int | None = None) -> Any:
    if revision is None:
        rows = db.query("SELECT * FROM canonical_explainers WHERE explainer_id = ?"
                        " ORDER BY revision DESC LIMIT 1", (explainer_id,))
    else:
        rows = db.query("SELECT * FROM canonical_explainers WHERE explainer_id = ? AND"
                        " revision = ?", (explainer_id, revision))
    return rows[0] if rows else None


def explainer_sources(db: Database, explainer_id: str, revision: int) -> list[Any]:
    return db.query(
        "SELECT es.*, s.title, s.verification_status FROM explainer_sources es"
        " JOIN sources s ON s.source_id = es.source_id"
        " WHERE es.explainer_id = ? AND es.revision = ? ORDER BY es.position",
        (explainer_id, revision))


def render_explainer(db: Database, row: Any) -> str:
    srcs = explainer_sources(db, row["explainer_id"], row["revision"])
    return render_explainer_content(row["title"] or row["topic_key"],
                                    json.loads(row["bullets_json"]), srcs)


def explainer_snapshot(db: Database, explainer_id: str) -> ArtifactSnapshot | None:
    e = explainer_revision(db, explainer_id)
    if e is None:
        return None
    content = render_explainer(db, e)
    srcs = explainer_sources(db, explainer_id, e["revision"])
    findings = []
    run = None
    if e["run_id"]:
        findings = [dict(f) for f in db.query(
            "SELECT check_name, code AS detail_code, severity, passed FROM"
            " weekly_reviewer_findings WHERE run_id = ? AND artifact = 'explainer'"
            " ORDER BY check_name, code", (e["run_id"],))]
        rr = db.query("SELECT mode, include_synthetic_questions FROM weekly_runs WHERE run_id = ?",
                      (e["run_id"],))
        run = rr[0] if rr else None
    return ArtifactSnapshot(
        target_type=TargetType.CANONICAL_EXPLAINER, target_id=explainer_id,
        revision=e["revision"], status=e["status"],
        label=f"Canonical explainer {e['topic_key']}", content=content,
        content_sha256=e["content_sha256"], integrity_ok=content_sha256(content) == e[
            "content_sha256"], author=e["author"],
        synthetic=bool(run["include_synthetic_questions"]) if run else False,
        historical=(run["mode"] == "historical") if run else False,
        citations=[{"source_id": s["source_id"], "title": s["title"], "url": s["official_url"],
                    "revision": s["source_revision"], "last_checked": s["last_checked_at"],
                    "verification_status": s["verification_status"]} for s in srcs],
        findings=findings, reviewer_verdict=e["reviewer_verdict"],
        meta={"topic_key": e["topic_key"], "factual_topic": e["factual_topic"],
              "scheme_id": e["scheme_id"], "plan_type": e["plan_type"],
              "bullet_count": e["bullet_count"], "bullets": json.loads(e["bullets_json"]),
              "title": e["title"], "run_id": e["run_id"], "origin": e["origin"],
              "approved_at": e["approved_at"]})


def snapshot(db: Database, target_type: TargetType | str, target_id: str
             ) -> ArtifactSnapshot | None:
    t = TargetType(target_type)
    if t is TargetType.REPLY_DRAFT:
        return reply_snapshot(db, target_id)
    if t is TargetType.WEEKLY_PULSE:
        return pulse_snapshot(db, target_id)
    return explainer_snapshot(db, target_id)


def revision_contents(db: Database, target_type: TargetType | str, target_id: str
                      ) -> list[dict[str, Any]]:
    """Every stored revision (oldest first) with its exact content and hash (audit history)."""
    t = TargetType(target_type)
    out: list[dict[str, Any]] = []
    if t is TargetType.REPLY_DRAFT:
        for r in db.query("SELECT revision FROM reply_draft_revisions WHERE draft_id = ?"
                          " ORDER BY revision", (target_id,)):
            v = reply_revision(db, target_id, r["revision"])
            assert v is not None
            out.append({"revision": v["revision"], "author": v["author"],
                        "content": customer_text(v), "content_sha256": v["content_sha256"],
                        "created_at": v["revision_created_at"]})
    elif t is TargetType.WEEKLY_PULSE:
        for p in db.query("SELECT * FROM weekly_pulses WHERE run_id = ? ORDER BY revision",
                          (target_id,)):
            out.append({"revision": p["revision"], "author": p["author"], "status": p["status"],
                        "content": p["body_markdown"], "content_sha256": p["content_sha256"],
                        "created_at": p["created_at"]})
    else:
        for e in db.query("SELECT * FROM canonical_explainers WHERE explainer_id = ?"
                          " ORDER BY revision", (target_id,)):
            out.append({"revision": e["revision"], "author": e["author"], "status": e["status"],
                        "content": render_explainer(db, e), "content_sha256": e["content_sha256"],
                        "created_at": e["created_at"]})
    return out


def pending_targets(db: Database) -> list[tuple[TargetType, str]]:
    """Artefacts whose current revision awaits a human content decision."""
    out: list[tuple[TargetType, str]] = []
    for r in db.query("SELECT d.draft_id FROM reply_drafts d JOIN investor_questions q"
                      " ON q.question_id = d.question_id WHERE d.status IN ('draft','in_review')"
                      " ORDER BY d.created_at"):
        out.append((TargetType.REPLY_DRAFT, r["draft_id"]))
    for r in db.query(
            "SELECT p.run_id FROM weekly_pulses p WHERE p.status IN ('draft','in_review') AND"
            " p.revision = (SELECT MAX(revision) FROM weekly_pulses x WHERE x.run_id = p.run_id)"
            " ORDER BY p.created_at"):
        out.append((TargetType.WEEKLY_PULSE, r["run_id"]))
    for r in db.query(
            "SELECT e.explainer_id FROM canonical_explainers e WHERE e.status IN"
            " ('draft','in_review') AND e.revision = (SELECT MAX(revision) FROM"
            " canonical_explainers x WHERE x.explainer_id = e.explainer_id) ORDER BY e.created_at"):
        out.append((TargetType.CANONICAL_EXPLAINER, r["explainer_id"]))
    return out
