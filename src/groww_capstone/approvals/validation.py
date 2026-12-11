"""Deterministic validation for human approval decisions and human edits (Phase 7).

**Approval prerequisites** (:func:`approval_blockers`) — re-run immediately before a decision:
stored content re-hashes to its binding hash; the independent reviewer passed the *current*
revision; artefact-specific structure (pulse: ≤ 250 words, 3 quotes, 3 actions; explainer: sources
verified/current/fresh and claim evidence intact; factual reply: cited source still at the cited
revision, verified and fresh).

**Human edits** never weaken extractive grounding:

* *Factual investor reply* — every sentence must be located verbatim (whitespace-insensitive, the
  drafter's attribution scaffolding allowed) in a chunk of the **same cited source at the same
  revision**; the edited draft is then re-reviewed by the full independent compliance reviewer
  (`compliance.reviewer.review`) and must pass. ≤ 3 sentences, exactly one citation (the original),
  footer with the source's current last-checked date. An edit that needs new evidence is rejected:
  a new evidence-backed draft is required instead.
* *Refusal / clarification / insufficient-evidence drafts* — no factual claims can be grounded, so
  edits may not add any: no digits, no links, no advice/recommendation/comparison/performance/
  return language, ≤ 3 sentences. The original educational link (if any) is kept unchanged.
* *Weekly pulse* — only the wording of the three proposed action ideas is editable. Every other
  line (week, period label, counts, ranks, themes, the three verbatim quotes, recurring-question
  counts, data notes) must be unchanged; ≤ 250 words; no new numbers, links or advice language.
* *Canonical explainer* — 1-6 bullets, each located verbatim in a chunk of one of the explainer's
  two official sources at the current verified revision and on the explainer's topic; both sources
  must still support at least one bullet; facts-only language. Title edits are checked for privacy
  and language and may not contain numbers or links.

Privacy (`guard_human_edit`) runs first on every edit and rejects (never silently redacts).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from groww_capstone.errors import AppError, PrivacyViolationError
from groww_capstone.feedback.explainer import _offsets, bullet_language_codes, numbers_have_units
from groww_capstone.knowledge.chunking import Chunk
from groww_capstone.knowledge.source_registry import SourceRegistry
from groww_capstone.models.common import count_sentences, count_words, find_urls
from groww_capstone.models.enums import FactTopic, PlanType, QuestionIntent
from groww_capstone.privacy.guards import guard_human_edit
from groww_capstone.rag.canonical_reuse import ReuseEnvironment, SqliteCanonicalReuse
from groww_capstone.rag.grounding import _strip_scaffolding, split_body
from groww_capstone.rag.topics import topic_matches
from groww_capstone.storage.db import Database
from groww_capstone.timeutils import parse_utc, to_ist

MAX_PULSE_WORDS = 250
MAX_REPLY_SENTENCES = 3
MAX_EXPLAINER_BULLETS = 6
ACTIONS_HEADING = "## Proposed actions"
_ACTION_LINE = re.compile(r"^([1-3])\.\s+(\S.*)$")
_DIGITS = re.compile(r"\d")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


class EditRejected(AppError):
    public_message = "The edit was rejected by validation."

    def __init__(self, codes: list[str]) -> None:
        self.codes = sorted(set(codes))
        super().__init__("The edit was rejected by validation: " + ", ".join(self.codes))


@dataclass(frozen=True)
class EvidenceEnvironment:
    """Read-only official-evidence view (registry, index manifest metadata, chunks)."""

    registry: SourceRegistry
    source_meta: dict[str, dict[str, Any]]
    chunks: tuple[Chunk, ...]
    now: datetime
    freshness_days: int = 30

    def chunk(self, chunk_id: str) -> Chunk | None:
        return next((c for c in self.chunks if c.chunk_id == chunk_id), None)

    def chunks_for(self, source_id: str, revision: int) -> list[Chunk]:
        return [c for c in self.chunks if c.source_id == source_id and
                c.source_revision == revision]

    def reuse_env(self) -> ReuseEnvironment:
        return ReuseEnvironment(registry=self.registry, source_meta=self.source_meta,
                                chunk=self.chunk, now=self.now, freshness_days=self.freshness_days)

    def last_checked(self, source_id: str) -> date | None:
        meta = self.source_meta.get(source_id)
        return to_ist(parse_utc(meta["last_checked_at"])).date() if meta else None

    def source_problem(self, source_id: str, revision: int) -> str | None:
        meta = self.source_meta.get(source_id)
        if self.registry.get(source_id) is None:
            return "source_unregistered"
        if meta is None or meta.get("verification_status") != "verified":
            return "source_unverified"
        if int(meta.get("revision", -1)) != int(revision):
            return "source_revision_outdated"
        if self.now - parse_utc(meta["last_checked_at"]) > timedelta(days=self.freshness_days):
            return "source_stale"
        return None


def evidence_environment_from_knowledge(settings: Any, knowledge: Any,
                                        now: Callable[[], datetime] | None = None
                                        ) -> EvidenceEnvironment | None:
    from groww_capstone.timeutils import utc_now

    index = knowledge.index
    if index is None:
        return None
    return EvidenceEnvironment(
        registry=knowledge.registry,
        source_meta={s["source_id"]: s for s in index.manifest["sources"]},
        chunks=tuple(index.chunks), now=(now or utc_now)(),
        freshness_days=settings.source_freshness_days)


def _guard(text: str) -> None:
    try:
        guard_human_edit(text)
    except PrivacyViolationError:
        raise EditRejected(["privacy_sensitive_content"]) from None


def _ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# ================================================================== approval prerequisites
def approval_blockers(db: Database, snap: Any, env: EvidenceEnvironment | None) -> list[str]:
    """Reason codes that block approving the current revision (empty = approvable)."""
    from groww_capstone.models.enums import TargetType

    codes: list[str] = []
    if not snap.integrity_ok:
        codes.append("content_hash_mismatch")
    blocking = [f for f in snap.findings if f.get("severity") == "blocking"
                and not f.get("passed")]
    if snap.target_type is TargetType.REPLY_DRAFT:
        if snap.reviewer_verdict != "pass":
            codes.append("reviewer_not_passed")
        if blocking:
            codes.append("reviewer_blocking_findings")
        if snap.meta["question_status"] not in ("awaiting_human_review", "failed"):
            codes.append("question_not_awaiting_review")
        if snap.meta["kind"] == "factual":
            if env is None:
                codes.append("evidence_environment_unavailable")
            else:
                cit = snap.citations[0] if snap.citations else None
                if cit is None:
                    codes.append("citation_missing")
                else:
                    problem = env.source_problem(cit["source_id"], int(cit["revision"]))
                    if problem:
                        codes.append(f"citation_{problem}")
                    elif str(env.last_checked(cit["source_id"])) != str(cit["last_updated"]):
                        codes.append("citation_last_updated_changed")
    elif snap.target_type is TargetType.WEEKLY_PULSE:
        if snap.reviewer_verdict != "pass":
            codes.append("reviewer_not_passed")
        if snap.meta["word_count"] > MAX_PULSE_WORDS or count_words(snap.content) > MAX_PULSE_WORDS:
            codes.append("pulse_word_limit")
        if snap.meta["quotes"] != 3:
            codes.append("pulse_quote_count")
        if snap.meta["actions"] != 3:
            codes.append("pulse_action_count")
    else:
        if snap.reviewer_verdict != "pass":
            codes.append("reviewer_not_passed")
        if env is None:
            codes.append("evidence_environment_unavailable")
        else:
            row = db.query("SELECT * FROM canonical_explainers WHERE explainer_id = ? AND"
                           " revision = ?", (snap.target_id, snap.revision))[0]
            checked = SqliteCanonicalReuse(db)._record(row, env.reuse_env(), check_approval=False)
            if isinstance(checked, str):
                codes.append(checked)
    return codes


# ================================================================== reply edits
@dataclass
class ReplyEditResult:
    body: str
    sources_last_updated: str | None
    claims: list[dict[str, Any]] = field(default_factory=list)
    review: Any = None  # ReviewerResult for factual edits


def _locate(sentence: str, chunks: list[Chunk]) -> tuple[Chunk, int, int] | None:
    core = _strip_scaffolding(sentence).rstrip(".")
    if len(core.split()) < 3:
        return None
    for ch in chunks:
        span = _offsets(ch, core)
        if span is not None:
            return ch, span[0], span[1]
    return None


def validate_reply_edit(view: dict[str, Any], new_body: str, env: EvidenceEnvironment | None,
                        *, scope_category: str | None) -> ReplyEditResult:
    """Validate an edited investor draft body. ``view`` is the current revision
    (:func:`approvals.artifacts.reply_revision`)."""
    if not isinstance(new_body, str):
        raise EditRejected(["invalid_input"])
    body = new_body.strip()
    _guard(body)
    codes: list[str] = []
    if len(body) < 10 or len(body) > 900:
        codes.append("body_length")
    if count_sentences(body) > MAX_REPLY_SENTENCES:
        codes.append("too_many_sentences")
    if find_urls(body):
        codes.append("link_in_body")
    if _ws(body) == _ws(view["body"]):
        codes.append("no_change")
    kind = view["kind"]
    if kind != "factual":
        if _DIGITS.search(body):
            codes.append("unsupported_claim_number")
        codes += bullet_language_codes(body)
        if codes:
            raise EditRejected(codes)
        return ReplyEditResult(body=body, sources_last_updated=None)
    if codes:
        raise EditRejected(codes)
    return _validate_factual(view, body, env, scope_category)


def _validate_factual(view: dict[str, Any], body: str, env: EvidenceEnvironment | None,
                      scope_category: str | None) -> ReplyEditResult:
    from groww_capstone.compliance.reviewer import ReviewContext, ReviewInput, review
    from groww_capstone.investor.models import InvestorRoute, OrchestratorDecision
    from groww_capstone.models.enums import ReviewerVerdict
    from groww_capstone.rag.models import ClaimEvidence, EvidenceRef, FactualDraftCandidate

    if env is None:
        raise EditRejected(["evidence_environment_unavailable"])
    sid, rev = view["citation_source_id"], int(view["citation_source_revision"])
    problem = env.source_problem(sid, rev)
    if problem:  # the cited evidence moved on: a new evidence-backed draft is required
        raise EditRejected([f"citation_{problem}", "new_evidence_backed_draft_required"])
    chunks = env.chunks_for(sid, rev)
    claims: list[ClaimEvidence] = []
    codes: list[str] = []
    for i, sentence in enumerate(split_body(body)):
        found = _locate(sentence, chunks)
        if found is None:
            codes.append("sentence_not_grounded_in_cited_source")
            continue
        ch, start, end = found
        claims.append(ClaimEvidence(sentence_index=i, chunk_id=ch.chunk_id, source_id=sid,
                                    start=start, end=end))
    if codes:
        raise EditRejected(codes)
    checked = env.last_checked(sid)
    assert checked is not None
    reg = env.registry.require(sid)
    try:
        cand = FactualDraftCandidate(
            body=body,
            citation=EvidenceRef(source_id=sid, source_revision=rev, official_url=reg.official_url,
                                 title=reg.title, chunk_id=claims[0].chunk_id),
            sources_last_checked=checked, footer=f"Last updated from sources: {checked.isoformat()}",
            claims=claims, topic=FactTopic(view["topic"]), scheme_id=view["scheme_id"],
            plan=PlanType(view["plan_type"]) if view["plan_type"] else None,
            routing_note=view["routing_note"] or "human_edit")
    except (ValueError, AppError):
        raise EditRejected(["edited_draft_invalid"]) from None
    decision = OrchestratorDecision(
        route=InvestorRoute.RAG, category=scope_category or "factual_general",
        reason_code="human_edit", intent=QuestionIntent.FACTUAL, topic=FactTopic(view["topic"]),
        facet=view.get("factual_intent") or view["topic"], scheme_id=view["scheme_id"],
        plan=PlanType(view["plan_type"]) if view["plan_type"] else None)
    result = review(ReviewInput(question=view["question_text"], decision=decision, candidate=cand,
                                evidence_chunk_ids=[c.chunk_id for c in claims]),
                    ReviewContext(registry=env.registry, source_meta=env.source_meta,
                                  chunk=env.chunk, now=env.now,
                                  freshness_days=env.freshness_days))
    if result.verdict is not ReviewerVerdict.PASS:
        raise EditRejected(["reviewer_" + c for c in result.remediation] or ["reviewer_failed"])
    return ReplyEditResult(
        body=body, sources_last_updated=checked.isoformat(),
        claims=[{"sentence_index": c.sentence_index, "chunk_id": c.chunk_id, "source_id": sid,
                 "source_revision": rev, "start": c.start, "end": c.end} for c in claims],
        review=result)


# ================================================================== pulse edits
def _sections(markdown: str) -> tuple[list[str], list[str]]:
    """(protected lines, action texts) of a rendered pulse."""
    protected: list[str] = []
    actions: list[str] = []
    in_actions = False
    for raw in markdown.strip().splitlines():
        line = raw.strip()
        if line.startswith("## "):
            in_actions = line.startswith(ACTIONS_HEADING)
        if in_actions and _ACTION_LINE.match(line):
            actions.append(line)
            continue
        if line:
            protected.append(_ws(line))
    return protected, actions


def validate_pulse_edit(current_body: str, new_body: str) -> tuple[str, list[str]]:
    """Return (normalized new body, three edited action texts) or raise :class:`EditRejected`."""
    if not isinstance(new_body, str):
        raise EditRejected(["invalid_input"])
    body = new_body.replace("\r\n", "\n").strip() + "\n"
    _guard(body)
    codes: list[str] = []
    if count_words(body) > MAX_PULSE_WORDS:
        codes.append("pulse_word_limit")
    old_protected, old_actions = _sections(current_body)
    new_protected, new_actions = _sections(body)
    if new_protected != old_protected:
        codes.append("protected_pulse_content_changed")
    if len(new_actions) != 3 or [m.group(1) for a in new_actions
                                 if (m := _ACTION_LINE.match(a))] != ["1", "2", "3"]:
        codes.append("pulse_action_count")
    texts = [m.group(2).strip() for a in new_actions if (m := _ACTION_LINE.match(a))]
    allowed = set(_NUMBER.findall(current_body))
    for t in texts:
        if not 10 <= len(t) <= 300:
            codes.append("action_length")
        if find_urls(t):
            codes.append("link_in_pulse")
        if any(n not in allowed for n in _NUMBER.findall(t)):
            codes.append("unsupported_number")
        codes += bullet_language_codes(t)
    if body.strip() == current_body.strip():
        codes.append("no_change")
    if codes:
        raise EditRejected(codes)
    return body, texts


# ================================================================== explainer edits
@dataclass
class ExplainerEditResult:
    title: str
    bullets: list[str]
    claims: list[dict[str, Any]]


def validate_explainer_edit(row: Any, sources: list[Any], new_title: str | None,
                            new_bullets: list[str], env: EvidenceEnvironment | None
                            ) -> ExplainerEditResult:
    if env is None:
        raise EditRejected(["evidence_environment_unavailable"])
    title = (new_title if new_title is not None else (row["title"] or row["topic_key"])).strip()
    bullets = [_ws(b).lstrip("-• ").strip() for b in new_bullets if b and b.strip()]
    for text in [title, *bullets]:
        _guard(text)
    codes: list[str] = []
    if not 1 <= len(bullets) <= MAX_EXPLAINER_BULLETS:
        codes.append("bullet_count")
    if len(set(bullets)) != len(bullets):
        codes.append("duplicate_bullet")
    if not 3 <= len(title) <= 160 or _DIGITS.search(title) or find_urls(title):
        codes.append("title_invalid")
    codes += [f"title_{c}" for c in bullet_language_codes(title)]
    if len(sources) != 2:
        codes.append("source_count_invalid")
    for s in sources:
        problem = env.source_problem(s["source_id"], int(s["source_revision"]))
        if problem:
            codes += [problem, "new_evidence_backed_draft_required"]
    if codes:
        raise EditRejected(codes)
    topic = FactTopic(row["factual_topic"])
    claims: list[dict[str, Any]] = []
    used: set[str] = set()
    for i, bullet in enumerate(bullets):
        lang = bullet_language_codes(bullet)
        if lang or find_urls(bullet) or not numbers_have_units(bullet):
            codes += lang or ["bullet_format"]
            continue
        if not topic_matches(bullet, topic):
            codes.append("bullet_off_topic")
            continue
        found = None
        for s in sources:
            found = _locate(bullet, env.chunks_for(s["source_id"], int(s["source_revision"])))
            if found:
                break
        if found is None:
            codes.append("bullet_not_grounded_in_sources")
            continue
        ch, start, end = found
        used.add(ch.source_id)
        claims.append({"bullet_index": i, "chunk_id": ch.chunk_id, "source_id": ch.source_id,
                       "source_revision": ch.source_revision, "start": start, "end": end})
    if not codes and used != {s["source_id"] for s in sources}:
        codes.append("citation_not_supported_by_any_bullet")
    if codes:
        raise EditRejected(codes)
    if title == (row["title"] or row["topic_key"]) and bullets == json.loads(row["bullets_json"]):
        raise EditRejected(["no_change"])
    return ExplainerEditResult(title=title, bullets=bullets, claims=claims)


def evidence_loader(settings: Any) -> Callable[[], EvidenceEnvironment | None]:
    """Lazy, cached evidence environment from the runtime index (no embedder needed)."""
    cache: dict[str, Any] = {}

    def load() -> EvidenceEnvironment | None:
        from groww_capstone.knowledge.index import load_index
        from groww_capstone.knowledge.source_registry import default_registry_path, load_registry
        from groww_capstone.timeutils import utc_now

        if "index" not in cache:
            registry = load_registry(default_registry_path())
            try:
                cache["index"] = load_index(settings.index_dir, registry=registry)
            except AppError:
                cache["index"] = None
            cache["registry"] = registry
        index = cache["index"]
        if index is None:
            return None
        return EvidenceEnvironment(
            registry=cache["registry"],
            source_meta={s["source_id"]: s for s in index.manifest["sources"]},
            chunks=tuple(index.chunks), now=utc_now(),
            freshness_days=settings.source_freshness_days)

    return load
