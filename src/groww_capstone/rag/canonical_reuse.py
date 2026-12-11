"""Approved canonical explainer reuse (Phase 6, direction B: weekly knowledge → investor replies).

Before fresh hybrid retrieval, the Agentic RAG asks :class:`SqliteCanonicalReuse` whether an
approved canonical explainer can answer the classified question. Reuse is accepted only when
**every** check passes; any failure returns a safe reason code and the normal retrieval workflow
continues (within its unchanged retry budget).

Checks, in order (reason codes in parentheses):

1. an explainer exists for ``<scheme|general>.<topic>`` (``no_explainer_for_topic``);
2. one revision is ``approved`` — otherwise ``explainer_pending`` / ``explainer_rejected`` /
   ``explainer_superseded`` / ``explainer_stale``;
3. **approval binding**, not just a status string: an ``approved`` *content approval* record for
   ``canonical_explainer`` / that explainer ID / that exact revision, with an approver and decision
   time, whose content SHA-256 equals the explainer's stored hash (``approval_binding_missing``,
   ``approval_invalidated``, ``approval_hash_mismatch``); isolated test fixtures are refused unless
   the caller explicitly allows them (``fixture_approval_not_allowed``);
4. the stored content still hashes to the approved hash when re-rendered (``content_hash_mismatch``
   — tampered bullets, titles or source rows);
5. topic / scheme / plan identity (``wrong_topic``, ``wrong_scheme``, ``wrong_plan``);
6. exactly two sources, each registered with the same URL, still ``verified``, cited at the
   *current* index revision, and fresh (``source_count_invalid``, ``source_unregistered``,
   ``source_url_mismatch``, ``source_unverified``, ``source_revision_outdated``, ``source_stale``);
7. claim-level evidence for every bullet: the chunk exists at the cited revision and the snapshot
   span matches the bullet (``missing_claim_evidence``, ``claim_evidence_unavailable``,
   ``claim_evidence_mismatch``);
8. applicability: bullets from **one** source that are on the topic, cover the asked facet, and
   cover any answer-changing qualifier of the question (``facet_not_covered``,
   ``insufficient_to_answer``, ``question_qualifier_not_covered``);
9. the built reply passes the same deterministic grounding validator as a fresh draft
   (``canonical_draft_invalid``).

An accepted reuse returns an *unapproved* :class:`FactualDraftCandidate`: ≤ 3 verbatim sentences
from one original official source, exactly one visible citation (the original official URL — never
the internal explainer record), the source's revision and last-checked footer, and claim evidence.
The independent compliance reviewer re-validates it like any other draft; canonical approval never
approves an investor reply.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Literal, Protocol

from groww_capstone.approvals.binding import content_sha256
from groww_capstone.knowledge.chunking import Chunk
from groww_capstone.knowledge.source_registry import SourceRegistry
from groww_capstone.models.common import count_sentences
from groww_capstone.models.enums import FactTopic, PlanType
from groww_capstone.rag.canonical import topic_key
from groww_capstone.rag.grounding import split_body, validate_factual_draft
from groww_capstone.rag.models import ClaimEvidence, EvidenceRef, FactualDraftCandidate
from groww_capstone.rag.topics import KYC_DOCS_RX, LUMPSUM_RX, SIP_RX, topic_matches
from groww_capstone.storage.db import Database
from groww_capstone.timeutils import parse_utc, to_ist

#: Approver IDs with this prefix mark isolated test/evaluation approval fixtures.
FIXTURE_APPROVER_PREFIX = "isolated-fixture:"
#: Phase 7: approvals by authenticated *test* operators (automated tests, isolated evaluation DBs).
TEST_OPERATOR_PREFIX = "test-operator:"
NON_PRODUCTION_APPROVER_PREFIXES = (FIXTURE_APPROVER_PREFIX, TEST_OPERATOR_PREFIX)
#: Phase 7: the only channel that writes production content approvals.
APPROVAL_SERVICE_CHANNEL = "approval_service:v1"
_DURATION = re.compile(r"(?i)\b\d+\s*-?\s*(?:years?|months?|days?)\b")
FACET_PATTERNS: dict[str, re.Pattern[str]] = {
    "kyc.documents": KYC_DOCS_RX, "minimum_investment.sip": SIP_RX,
    "minimum_investment.lumpsum": LUMPSUM_RX, "exit_load.period": _DURATION,
}
_STATUS_REASON = {"in_review": "explainer_pending", "draft": "explainer_pending",
                  "rejected": "explainer_rejected", "superseded": "explainer_superseded",
                  "stale": "explainer_stale"}


@dataclass(frozen=True)
class ReuseRequest:
    question: str  # sanitized
    topic: FactTopic
    facet: str
    scheme_id: str | None
    plan: PlanType | None


@dataclass(frozen=True)
class ReuseEnvironment:
    registry: SourceRegistry
    source_meta: dict[str, dict[str, Any]]
    chunk: Callable[[str], Chunk | None]
    now: datetime
    freshness_days: int


@dataclass
class ReuseOutcome:
    decision: Literal["accepted", "rejected", "no_candidate"]
    reason: str
    topic_key: str
    explainer_id: str | None = None
    explainer_revision: int | None = None
    candidate: FactualDraftCandidate | None = None
    cited_source_id: str | None = None
    cited_source_revision: int | None = None
    explainer_last_checked: str | None = None  # date stored on the explainer for the cited source
    codes: list[str] = field(default_factory=list)

    @property
    def accepted(self) -> bool:
        return self.decision == "accepted"

    def summary(self) -> dict[str, Any]:
        return {"decision": self.decision, "reason": self.reason, "topic_key": self.topic_key,
                "explainer_id": self.explainer_id, "explainer_revision": self.explainer_revision,
                "cited_source_id": self.cited_source_id,
                "cited_source_revision": self.cited_source_revision}


class CanonicalReuse(Protocol):
    def resolve(self, req: ReuseRequest, env: ReuseEnvironment) -> ReuseOutcome: ...


def _ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(".")


class SqliteCanonicalReuse:
    """Validates approved canonical explainers for reuse. Read-only: never writes, never approves."""

    def __init__(self, db: Database, *, allow_fixture_approvals: bool = False) -> None:
        self._db = db
        self.allow_fixture_approvals = allow_fixture_approvals

    # ------------------------------------------------------------------ entry point
    def resolve(self, req: ReuseRequest, env: ReuseEnvironment) -> ReuseOutcome:
        key = topic_key(req.scheme_id, req.topic.value)
        rows = self._db.query(
            "SELECT * FROM canonical_explainers WHERE topic_key = ?"
            " ORDER BY created_at DESC, revision DESC", (key,))
        if not rows:
            return ReuseOutcome("no_candidate", "no_explainer_for_topic", key)
        approved = [r for r in rows if r["status"] == "approved"]
        if not approved:
            r = rows[0]
            return ReuseOutcome("rejected", _STATUS_REASON.get(r["status"], "explainer_not_approved"),
                                key, r["explainer_id"], r["revision"])
        row = approved[0]
        out = ReuseOutcome("rejected", "", key, row["explainer_id"], row["revision"])
        reason = self._check(row, req, env, out)
        if reason is not None:
            out.reason = reason
            return out
        out.decision, out.reason = "accepted", "approved_current_applicable"
        return out

    # ------------------------------------------------------------------ checks
    def record_eligibility(self, explainer_id: str, revision: int, env: ReuseEnvironment) -> str:
        """Question-independent eligibility of one explainer revision for the Canonical Library:
        ``eligible`` or the first failing reason code (status, approval binding, content hash,
        sources, claim evidence). Applicability to a specific question is checked at reuse."""
        rows = self._db.query("SELECT * FROM canonical_explainers WHERE explainer_id = ? AND"
                              " revision = ?", (explainer_id, revision))
        if not rows:
            return "no_explainer_for_topic"
        row = rows[0]
        if row["status"] != "approved":
            return _STATUS_REASON.get(row["status"], "explainer_not_approved")
        checked = self._record(row, env)
        return "eligible" if isinstance(checked, tuple) else checked

    def _record(self, row: Any, env: ReuseEnvironment, *, check_approval: bool = True
                ) -> str | tuple[list[Any], list[str], dict[int, Any], dict[int, Chunk]]:
        """Checks 3-7 (approval binding, content hash, sources, claims) independent of the
        question. Returns a reason code, or (sources, bullets, claims, chunks).
        ``check_approval=False`` (Phase 7) runs checks 4-7 only: the approval service uses it to
        validate a revision *before* a human approves it."""
        from groww_capstone.feedback.previews import render_explainer_content

        eid, rev = row["explainer_id"], row["revision"]
        if check_approval and row["approved_at"] is None:
            return "explainer_not_approved"
        # ---- approval binding (exact target, revision, hash, approver, time)
        approvals = self._db.query(
            "SELECT * FROM approval_records WHERE approval_kind = 'content_approval'"
            " AND action_type = 'content_review' AND target_type = 'canonical_explainer'"
            " AND target_id = ? AND content_revision = ? ORDER BY created_at DESC", (eid, rev))
        live = [a for a in approvals if a["status"] == "approved"]
        if check_approval and not live:
            return "approval_invalidated" if approvals else "approval_binding_missing"
        appr = live[0] if live else None
        if check_approval and appr is not None:
            if not appr["approver_id"] or not appr["decided_at"]:
                return "approval_binding_missing"
            if appr["content_sha256"] != row["content_sha256"]:
                return "approval_hash_mismatch"
            non_production = str(appr["approver_id"]).startswith(
                NON_PRODUCTION_APPROVER_PREFIXES)
            if non_production and not self.allow_fixture_approvals:
                return "fixture_approval_not_allowed"
            if not non_production and _decided_via(appr) != APPROVAL_SERVICE_CHANNEL:
                return "approval_not_from_approval_service"
        # ---- content integrity (re-render and re-hash what was approved)
        sources = self._db.query(
            "SELECT es.*, s.title, s.verification_status FROM explainer_sources es"
            " JOIN sources s ON s.source_id = es.source_id WHERE es.explainer_id = ?"
            " AND es.revision = ? ORDER BY es.position", (eid, rev))
        bullets: list[str] = json.loads(row["bullets_json"])
        content = render_explainer_content(row["title"] or row["topic_key"], bullets, sources)
        if content_sha256(content) != row["content_sha256"]:
            return "content_hash_mismatch"
        # ---- sources: registered, same URL, verified, current revision, fresh
        if len(sources) != 2 or len({s["source_id"] for s in sources}) != 2:
            return "source_count_invalid"
        for s in sources:
            reg = env.registry.get(s["source_id"])
            if reg is None:
                return "source_unregistered"
            if reg.official_url != s["official_url"]:
                return "source_url_mismatch"
            meta = env.source_meta.get(s["source_id"])
            if meta is None or meta.get("verification_status") != "verified":
                return "source_unverified"
            if int(meta.get("revision", -1)) != int(s["source_revision"]):
                return "source_revision_outdated"
            if env.now - parse_utc(meta["last_checked_at"]) > timedelta(days=env.freshness_days):
                return "source_stale"
        # ---- claim-level evidence for every bullet
        claims = {c["bullet_index"]: c for c in self._db.query(
            "SELECT * FROM explainer_claims WHERE explainer_id = ? AND revision = ?", (eid, rev))}
        chunks: dict[int, Chunk] = {}
        for i, bullet in enumerate(bullets):
            c = claims.get(i)
            if c is None:
                return "missing_claim_evidence"
            ch = env.chunk(c["chunk_id"])
            if ch is None or ch.source_id != c["source_id"] or (
                    ch.source_revision != c["source_revision"]):
                return "claim_evidence_unavailable"
            span = ch.text[max(0, c["start_offset"] - ch.start):max(0, c["end_offset"] - ch.start)]
            if _ws(span) != _ws(bullet):
                return "claim_evidence_mismatch"
            chunks[i] = ch
        return list(sources), bullets, claims, chunks

    def _check(self, row: Any, req: ReuseRequest, env: ReuseEnvironment, out: ReuseOutcome
               ) -> str | None:
        from groww_capstone.feedback.question_frequency import QUALIFIERS, qualifiers

        eid, rev = row["explainer_id"], row["revision"]
        record = self._record(row, env)
        if isinstance(record, str):
            return record
        sources, bullets, claims, chunks = record
        # ---- identity
        if row["factual_topic"] != req.topic.value:
            return "wrong_topic"
        if (row["scheme_id"] or None) != req.scheme_id:
            return "wrong_scheme"
        plan = row["plan_type"] if row["plan_type"] not in (None, "not_applicable") else None
        if req.scheme_id is not None and plan != (req.plan.value if req.plan else None):
            return "wrong_plan"
        # ---- applicability: one source, on topic, facet and qualifiers covered
        facet_rx = FACET_PATTERNS.get(req.facet)
        best: tuple[int, int, list[int]] | None = None
        for pos, s in enumerate(sources):
            idx = [i for i, b in enumerate(bullets)
                   if chunks[i].source_id == s["source_id"] and topic_matches(b, req.topic)]
            facet_hits = [i for i in idx if facet_rx is None or facet_rx.search(bullets[i])]
            if not facet_hits:
                continue
            # a facet-specific question is answered only by sentences that state that facet
            ordered = facet_hits if facet_rx is not None else idx
            score = (len(facet_hits), -pos)
            if best is None or score > (best[0], best[1]):
                best = (score[0], score[1], ordered)
        if best is None:
            any_topic = any(topic_matches(b, req.topic) for b in bullets)
            return "facet_not_covered" if any_topic else "insufficient_to_answer"
        chosen: list[int] = []
        for i in best[2]:
            if count_sentences(" ".join(bullets[j] for j in [*chosen, i])) <= 3:
                chosen.append(i)
        if not chosen:
            return "insufficient_to_answer"
        chosen.sort()
        body = " ".join(bullets[i] for i in chosen)
        for q in qualifiers(req.question):
            if not QUALIFIERS[q].search(body):
                return "question_qualifier_not_covered"
        # ---- build the single-source candidate (original official URL, current footer date)
        sid = chunks[chosen[0]].source_id
        src_row = next(s for s in sources if s["source_id"] == sid)
        reg = env.registry.require(sid)
        meta = env.source_meta[sid]
        checked: date = to_ist(parse_utc(meta["last_checked_at"])).date()
        claim_ev: list[ClaimEvidence] = []
        claim_chunks: list[Chunk | None] = []
        sentence_index = 0
        for i in chosen:
            c = claims[i]
            for _sentence in split_body(bullets[i]):
                claim_ev.append(ClaimEvidence(sentence_index=sentence_index,
                                              chunk_id=c["chunk_id"], source_id=sid,
                                              start=c["start_offset"], end=c["end_offset"]))
                claim_chunks.append(chunks[i])
                sentence_index += 1
        if sentence_index > 3 or len(body) > 900:
            return "insufficient_to_answer"
        footer = f"Last updated from sources: {checked.isoformat()}"
        try:
            cand = FactualDraftCandidate(
                body=body,
                citation=EvidenceRef(source_id=sid, source_revision=int(meta["revision"]),
                                     official_url=reg.official_url, title=reg.title,
                                     chunk_id=claims[chosen[0]]["chunk_id"]),
                sources_last_checked=checked, footer=footer, claims=claim_ev, topic=req.topic,
                scheme_id=req.scheme_id, plan=req.plan if req.scheme_id else None,
                routing_note=f"factual_draft:canonical_reuse:{eid}:r{rev}")
        except ValueError:
            return "canonical_draft_invalid"
        scheme = env.registry.scheme(req.scheme_id) if req.scheme_id else None
        codes = validate_factual_draft(
            body=cand.body, customer_text=cand.customer_text, footer=cand.footer,
            cited_source_id=sid, cited_revision=cand.citation.source_revision,
            claim_chunks=claim_chunks, evidence_chunks=[chunks[i] for i in chosen],
            registry=env.registry, scheme_id=req.scheme_id, plan=req.plan, topic=req.topic,
            index_revision=int(meta["revision"]), last_checked=checked,
            scheme_display_name=scheme.display_name if scheme else None)
        if codes:
            out.codes = codes
            return "canonical_draft_invalid"
        out.candidate = cand
        out.cited_source_id = sid
        out.cited_source_revision = int(meta["revision"])
        out.explainer_last_checked = src_row["last_checked_at"]
        return None


def _decided_via(appr: Any) -> str | None:
    try:
        return appr["decided_via"]
    except (IndexError, KeyError):  # pre-v6 schema
        return None


class NoCanonicalReuse:
    """Explicitly disabled reuse (every lookup is a no-candidate)."""

    def resolve(self, req: ReuseRequest, env: ReuseEnvironment) -> ReuseOutcome:
        return ReuseOutcome("no_candidate", "canonical_reuse_disabled",
                            topic_key(req.scheme_id, req.topic.value))
