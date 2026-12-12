"""Read-only models for the Phase 8 dashboard (no Streamlit import, no writes, no network).

Every value is queried from the existing repositories or result files at call time — nothing here
is a hard-coded baseline. Output holds opaque IDs, codes, counts, dates, code-owned labels and
official source metadata only; never secrets, raw input, destinations, or exception text.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from groww_capstone.models.enums import DatasetKind
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import ist_today, iso_week_label, parse_iso_week, parse_utc, utc_now

PROJECT_ROOT = Path(__file__).resolve().parents[3]
RESULTS_DIR = PROJECT_ROOT / "eval" / "results"
DEMO_MARKER_SUFFIX = ".demo.json"


# ================================================================== integration health
class HealthState(StrEnum):
    NOT_CONFIGURED = "not_configured"
    CONFIGURED_UNVERIFIED = "configured_unverified"
    OFFLINE_TESTED = "offline_tested"
    LIVE_VERIFIED = "live_verified"
    VERIFIED_LOCALLY = "verified_locally"
    DISABLED = "disabled"
    NOT_IMPLEMENTED = "not_implemented"
    FAILED = "unavailable"


HEALTH_LABELS = {
    HealthState.NOT_CONFIGURED: "Not configured",
    HealthState.CONFIGURED_UNVERIFIED: "Configured · not verified",
    HealthState.OFFLINE_TESTED: "Offline tested only",
    HealthState.LIVE_VERIFIED: "Live verified",
    HealthState.VERIFIED_LOCALLY: "Verified locally",
    HealthState.DISABLED: "Disabled (safe default)",
    HealthState.NOT_IMPLEMENTED: "Not implemented",
    HealthState.FAILED: "Unavailable or failed",
}
# Only a check that actually ran against a real resource gets a success tone.
HEALTH_TONES = {
    HealthState.LIVE_VERIFIED: "success", HealthState.VERIFIED_LOCALLY: "success",
    HealthState.OFFLINE_TESTED: "info", HealthState.CONFIGURED_UNVERIFIED: "warning",
    HealthState.DISABLED: "neutral", HealthState.NOT_CONFIGURED: "neutral",
    HealthState.NOT_IMPLEMENTED: "neutral", HealthState.FAILED: "error",
}


@dataclass(frozen=True)
class HealthItem:
    name: str
    state: HealthState
    detail: str

    @property
    def label(self) -> str:
        return HEALTH_LABELS[self.state]

    @property
    def tone(self) -> str:
        return HEALTH_TONES[self.state]


MCP_LIVE_TOOLS = {"google_docs_append": "Docs append", "gmail_create_draft": "Gmail draft"}


def live_mcp_evidence(storage: Storage) -> dict[str, str]:
    """Persisted live-delivery evidence: action type -> latest ``completed_at`` of a *live*
    execution with status ``succeeded`` in ``external_executions`` (written only by
    ``DeliveryGateway`` after the MCP server returned a validated success response).

    Dry-run, failed, reserved and outcome-unknown rows never count. Opaque timestamps only."""
    rows = storage.db.query(
        "SELECT action_type, MAX(completed_at) FROM external_executions"
        " WHERE mode = 'live' AND status = 'succeeded' AND completed_at IS NOT NULL"
        " GROUP BY action_type")
    return {str(r[0]): str(r[1]) for r in rows if str(r[0]) in MCP_LIVE_TOOLS}


def integration_health(settings: Any, *, database_ok: bool, schema_version: int | None,
                       index_chunks: int | None, index_error: str | None,
                       operator_count: int | None,
                       mcp_evidence: dict[str, str] | None = None,
                       scheduler: dict[str, Any] | None = None) -> list[HealthItem]:
    """Accurate readiness states. Presence of an environment variable is never "verified".

    MCP is "live verified" only when ``mcp_evidence`` (from :func:`live_mcp_evidence`, i.e. the
    persisted execution ledger) shows a succeeded live execution for *every* MCP tool and the
    integration is still configured. Groq has no persisted verification record in the
    application, so it can at most be "configured · not verified" here.
    """
    evidence = {k: v for k, v in (mcp_evidence or {}).items() if k in MCP_LIVE_TOOLS}
    items: list[HealthItem] = []
    if index_chunks is not None:
        items.append(HealthItem("Knowledge index", HealthState.VERIFIED_LOCALLY,
                                f"{index_chunks} chunks; manifest integrity verified on load"))
    else:
        items.append(HealthItem("Knowledge index", HealthState.FAILED,
                                index_error or "Index not built"))
    items.append(HealthItem(
        "Database", HealthState.VERIFIED_LOCALLY if database_ok else HealthState.FAILED,
        f"SQLite schema version {schema_version}" if database_ok else "Database unavailable"))

    key_set = settings.groq_api_key is not None
    llm_on = bool(settings.rag_use_llm or settings.weekly_use_llm)
    if not key_set:
        items.append(HealthItem("Groq LLM", HealthState.NOT_CONFIGURED,
                                "No API key; deterministic agents are used (offline tested)"))
    else:
        items.append(HealthItem(
            "Groq LLM", HealthState.CONFIGURED_UNVERIFIED,
            "Key present; no recorded live validation"
            + ("" if llm_on else "; LLM agents disabled by configuration")))

    mcp_set = bool(settings.mcp_endpoint) and settings.mcp_bearer_token is not None
    seen = "; ".join(f"live {MCP_LIVE_TOOLS[k]} succeeded {evidence[k]}"
                     for k in MCP_LIVE_TOOLS if k in evidence)
    missing = [MCP_LIVE_TOOLS[k] for k in MCP_LIVE_TOOLS if k not in evidence]
    if not mcp_set:
        items.append(HealthItem(
            "MCP (Google Workspace)", HealthState.NOT_CONFIGURED,
            "Endpoint or token missing; mocked MCP contract tests only"
            + (f" (execution ledger: {seen})" if seen else "")))
    elif not missing:
        items.append(HealthItem(
            "MCP (Google Workspace)", HealthState.LIVE_VERIFIED,
            f"Execution ledger: {seen}. Point-in-time evidence; Google OAuth tokens can "
            "expire or be revoked later"))
    else:
        items.append(HealthItem(
            "MCP (Google Workspace)", HealthState.CONFIGURED_UNVERIFIED,
            "Endpoint and token present; no succeeded live execution recorded for "
            + ", ".join(missing) + (f" ({seen})" if seen else " (mocked MCP tests only)")))

    if operator_count is None:
        items.append(HealthItem("Operator authentication", HealthState.FAILED,
                                "OPERATOR_ACCOUNTS is invalid"))
    elif operator_count == 0:
        items.append(HealthItem("Operator authentication", HealthState.NOT_CONFIGURED,
                                "No operator accounts; Approval Center is locked"))
    else:
        items.append(HealthItem("Operator authentication", HealthState.CONFIGURED_UNVERIFIED,
                                f"{operator_count} operator account(s) configured"))

    mode = settings.external_action_mode.value
    history = (f"; {len(evidence)} of {len(MCP_LIVE_TOOLS)} MCP tools have a succeeded live "
               "execution in the ledger" if evidence else "; no recorded live delivery")
    items.append(HealthItem(
        "External execution",
        {"disabled": HealthState.DISABLED, "dry_run": HealthState.OFFLINE_TESTED,
         "live": HealthState.CONFIGURED_UNVERIFIED}[mode],
        {"disabled": "Mode disabled: nothing can be executed",
         "dry_run": "Mode dry_run: executions are recorded without any network call",
         "live": "Mode live: real MCP calls are possible after separate authorization"}[mode]
        + history))
    items.append(scheduler_health(settings, scheduler))
    return items


#: Scheduler run outcomes that prove a trigger actually ran the tick to completion.
_SCHEDULER_COMPLETED = ("awaiting_approval", "insufficient_data", "blocked")


def scheduler_health(settings: Any, scheduler: dict[str, Any] | None) -> HealthItem:
    """Weekly-scheduler readiness from persisted ``scheduler_runs`` evidence (Phase 11).

    The implementation (idempotent tick) is always available. A declared platform
    (``WEEKLY_SCHEDULE_PLATFORM``) is never treated as verified. Only a run with
    ``trigger_source='scheduler'`` counts as a genuine scheduled execution; manual ticks,
    test and evaluation fixtures are reported separately and never verify the trigger. An
    insufficient-data outcome is a completed scheduled execution with no pulse (never
    substituted with historical data).
    """
    platform = getattr(settings, "weekly_schedule_platform", "none") or "none"
    trigger = ("no external trigger declared" if platform == "none"
               else f"external trigger declared as {platform} (declaration only, not verified)")
    runs = list((scheduler or {}).get("recent_runs") or [])
    if scheduler is not None and not scheduler.get("schema_ready", True):
        return HealthItem("Weekly scheduler", HealthState.FAILED,
                          "Scheduler tables are missing (database not migrated)")
    by_source: dict[str, list[dict[str, Any]]] = {}
    for r in runs:
        by_source.setdefault(str(r.get("trigger_source")), []).append(r)

    def describe(r: dict[str, Any]) -> str:
        code = f" ({r['reason_code']})" if r.get("reason_code") else ""
        return f"{r.get('iso_week')} {r.get('status')}{code} at {r.get('claimed_at')}"

    notes = [f"Implementation available (idempotent tick); {trigger}"]
    if by_source.get("manual"):
        notes.append("last manual tick: " + describe(by_source["manual"][0]))
    fixtures = len(by_source.get("evaluation", [])) + len(by_source.get("test", []))
    if fixtures:
        notes.append(f"{fixtures} evaluation/test fixture run(s) (not scheduled executions)")
    scheduled = by_source.get("scheduler", [])
    if scheduler is None:
        notes.append("no scheduler evidence loaded")
        return HealthItem("Weekly scheduler", HealthState.OFFLINE_TESTED, "; ".join(notes))
    if not scheduled:
        notes.append("no genuine scheduled execution recorded")
        state = (HealthState.CONFIGURED_UNVERIFIED if platform != "none"
                 else HealthState.OFFLINE_TESTED)
        return HealthItem("Weekly scheduler", state, "; ".join(notes))
    last = scheduled[0]
    status = str(last.get("status"))
    if status in _SCHEDULER_COMPLETED:
        outcome = ("insufficient data — no pulse, no historical substitution"
                   if status == "insufficient_data" else status)
        notes.insert(1, "genuine scheduled execution recorded: " + describe(last)
                     + f" → {outcome}")
        return HealthItem("Weekly scheduler", HealthState.LIVE_VERIFIED, "; ".join(notes))
    if status == "failed":
        notes.insert(1, "last scheduled execution FAILED: " + describe(last))
        return HealthItem("Weekly scheduler", HealthState.FAILED, "; ".join(notes))
    notes.insert(1, "scheduled execution in progress: " + describe(last))
    return HealthItem("Weekly scheduler", HealthState.CONFIGURED_UNVERIFIED, "; ".join(notes))


def operator_count(settings: Any) -> int | None:
    from groww_capstone.approvals.auth import parse_operator_accounts
    from groww_capstone.errors import AppError

    raw = settings.operator_accounts.get_secret_value() if settings.operator_accounts else None
    try:
        return len(parse_operator_accounts(raw))
    except AppError:
        return None


# ================================================================== demonstration marker
def demo_marker(settings: Any) -> dict[str, Any] | None:
    """The marker written by ``jobs.ui_demo prepare`` next to an isolated demonstration DB."""
    from groww_capstone.storage.db import sqlite_path_from_url

    path = sqlite_path_from_url(settings.resolved_database_url)
    if not isinstance(path, Path):
        return None
    marker = path.with_name(path.name + DEMO_MARKER_SUFFIX)
    if not marker.is_file():
        return None
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"label": "DEMONSTRATION DATABASE (marker unreadable)"}
    return data if isinstance(data, dict) else None


# ================================================================== overview metrics
def _scalar(storage: Storage, sql: str, params: tuple[Any, ...] = ()) -> int:
    rows = storage.db.query(sql, params)
    return int(rows[0][0] or 0) if rows else 0


def _grouped(storage: Storage, sql: str, params: tuple[Any, ...] = ()) -> dict[str, int]:
    return {str(r[0]): int(r[1]) for r in storage.db.query(sql, params)}


def week_bounds(label: str) -> tuple[date, date]:
    return parse_iso_week(label)


def overview_metrics(storage: Storage, *, now: datetime | None = None) -> dict[str, Any]:
    now = now or utc_now()
    today = ist_today(now)
    current_week = iso_week_label(today)
    previous_week = iso_week_label(today - timedelta(days=7))
    q_status = _grouped(storage, "SELECT status, COUNT(*) FROM investor_questions GROUP BY status")
    q_origin = _grouped(storage, "SELECT origin, COUNT(*) FROM investor_questions GROUP BY origin")
    d_status = _grouped(storage, "SELECT status, COUNT(*) FROM reply_drafts GROUP BY status")
    e_status = _grouped(storage, "SELECT status, COUNT(*) FROM canonical_explainers c WHERE"
                                 " revision = (SELECT MAX(revision) FROM canonical_explainers x"
                                 " WHERE x.explainer_id = c.explainer_id) GROUP BY status")
    live_counts = {}
    for label in (current_week, previous_week):
        start, end = parse_iso_week(label)
        live_counts[label] = len(storage.reviews.list_between(DatasetKind.LIVE, start, end))
    latest = storage.db.query(
        "SELECT r.run_id, r.iso_week, r.mode, r.status, r.created_at, p.status AS pulse_status,"
        " p.revision AS pulse_revision FROM weekly_runs r LEFT JOIN weekly_pulses p ON"
        " p.run_id = r.run_id AND p.revision = (SELECT MAX(revision) FROM weekly_pulses x WHERE"
        " x.run_id = r.run_id) ORDER BY r.created_at DESC LIMIT 1")
    approved_pulses = storage.db.query(
        "SELECT p.run_id FROM weekly_pulses p WHERE p.status = 'content_approved' AND p.revision"
        " = (SELECT MAX(revision) FROM weekly_pulses x WHERE x.run_id = p.run_id)")
    awaiting_authorization = 0
    for row in approved_pulses:
        for action in ("google_docs_append", "gmail_create_draft"):
            if not _scalar(storage, "SELECT COUNT(*) FROM approval_records WHERE approval_kind ="
                           " 'action_authorization' AND target_id = ? AND action_type = ? AND"
                           " status IN ('approved','consumed')", (row["run_id"], action)):
                awaiting_authorization += 1
    return {
        "current_week": current_week, "previous_week": previous_week,
        "questions_total": sum(q_status.values()),
        "questions_by_status": q_status,
        "questions_by_origin": q_origin,
        "questions_pending": q_status.get("pending", 0) + q_status.get("processing", 0),
        "drafts_awaiting_review": d_status.get("draft", 0) + d_status.get("in_review", 0),
        "drafts_approved": d_status.get("approved", 0),
        "drafts_rejected": d_status.get("rejected", 0),
        "historical_reviews": storage.reviews.count(DatasetKind.HISTORICAL),
        "live_reviews_total": storage.reviews.count(DatasetKind.LIVE),
        "live_reviews_by_week": live_counts,
        "latest_run": dict(latest[0]) if latest else None,
        "weekly_runs": _scalar(storage, "SELECT COUNT(*) FROM weekly_runs"),
        "pulses_pending": _scalar(storage, "SELECT COUNT(*) FROM weekly_pulses p WHERE status IN"
                                  " ('draft','in_review') AND revision = (SELECT MAX(revision)"
                                  " FROM weekly_pulses x WHERE x.run_id = p.run_id)"),
        "explainers_by_status": e_status,
        "explainers_pending": e_status.get("draft", 0) + e_status.get("in_review", 0),
        "explainers_approved": e_status.get("approved", 0),
        "pulses_awaiting_authorization": awaiting_authorization,
        "authorizations_unexecuted": _scalar(
            storage, "SELECT COUNT(*) FROM approval_records a WHERE approval_kind ="
            " 'action_authorization' AND status = 'approved' AND NOT EXISTS (SELECT 1 FROM"
            " external_executions e WHERE e.authorization_id = a.approval_id)"),
        "executions_by_status": _grouped(storage, "SELECT mode || ':' || status, COUNT(*) FROM"
                                                  " external_executions GROUP BY 1"),
        "reuse_accepted": _scalar(storage, "SELECT COUNT(*) FROM canonical_reuse_log WHERE"
                                  " decision = 'accepted'"),
    }


def verified_source_count(storage: Storage) -> tuple[int, int]:
    rows = storage.db.query("SELECT verification_status FROM sources")
    return sum(1 for r in rows if r[0] == "verified"), len(rows)


# ================================================================== investor queue
ANSWER_MODES = {
    "canonical_reuse": "Canonical explainer reuse",
    "rag_agent": "Fresh retrieval (Agentic RAG)",
    "refusal": "Deterministic refusal",
    "clarification": "Clarification request",
    "insufficient_evidence": "Insufficient-evidence fallback",
}


def answer_mode(view: dict[str, Any] | None) -> str | None:
    """How the stored draft was produced, from persisted fields only."""
    if view is None:
        return None
    if view.get("generation") == "canonical_reuse":
        return "canonical_reuse"
    kind = view.get("kind")
    if kind in ("refusal", "clarification", "insufficient_evidence"):
        return str(kind)
    return "rag_agent" if kind == "factual" else str(view.get("generation") or kind)


STAGE_GROUPS = {
    "intake": "Intake", "orchestrate": "Orchestrator", "rag_agent": "Agentic RAG",
    "refuse": "Orchestrator (refusal)", "clarify": "Orchestrator (clarification)",
    "unsupported": "Orchestrator (unsupported)", "review": "Independent Reviewer",
    "regenerate": "Agentic RAG (regeneration)", "fallback": "Fallback",
    "finalize": "Awaiting Human Review",
}


def execution_path(trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The persisted stage events, in order, each with a display name. Nothing is inferred:
    a stage appears only if a trace event for it was recorded."""
    out = []
    for i, ev in enumerate(trace, 1):
        stage = str(ev.get("stage"))
        out.append({"step": i, "stage": stage, "agent": STAGE_GROUPS.get(stage, stage),
                    "decision": ev.get("decision"), "codes": ", ".join(ev.get("codes", [])),
                    "retrieval_attempts": ev.get("retrieval_attempts")})
    return out


def question_rows(storage: Storage, *, statuses: list[str] | None = None,
                  origins: list[str] | None = None, search: str = "",
                  limit: int = 200) -> list[dict[str, Any]]:
    """Queue rows filtered on safe stored metadata (status, origin, topic, scheme, IDs, week).

    The search never matches question text, so nothing typed is echoed against stored input."""
    rows = storage.investor_queue.list_questions(limit=limit)
    needle = search.strip().lower()
    out = []
    for r in rows:
        if statuses and r["status"] not in statuses:
            continue
        if origins and r["origin"] not in origins:
            continue
        hay = " ".join(str(r.get(k) or "") for k in ("question_id", "topic", "scheme_id",
                                                     "plan_type", "iso_week", "intent",
                                                     "terminal_outcome")).lower()
        if needle and needle not in hay:
            continue
        out.append(r)
    return out


# ================================================================== approvals
def approved_artifacts(storage: Storage) -> list[dict[str, Any]]:
    return [dict(r) for r in storage.db.query(
        "SELECT approval_id, target_type, target_id, content_revision, content_sha256,"
        " approver_id, approver_kind, decided_at, decided_via, status FROM approval_records"
        " WHERE approval_kind = 'content_approval' AND status IN ('approved','consumed',"
        " 'invalidated','rejected') AND decided_at IS NOT NULL ORDER BY decided_at DESC")]


def action_authorizations(storage: Storage) -> list[dict[str, Any]]:
    return [dict(r) for r in storage.db.query(
        "SELECT approval_id, action_type, target_id, content_revision, status, approver_id,"
        " destination_label, payload_sha256, decided_at, expires_at, invalidation_reason"
        " FROM approval_records WHERE approval_kind = 'action_authorization'"
        " ORDER BY created_at DESC")]


def revision_targets(storage: Storage) -> list[dict[str, Any]]:
    """Every artefact that has more than one revision or any approval history."""
    rows = storage.db.query(
        "SELECT target_type, target_id, MAX(content_revision) AS latest, COUNT(*) AS records"
        " FROM approval_records WHERE approval_kind = 'content_approval'"
        " GROUP BY target_type, target_id ORDER BY MAX(created_at) DESC")
    edits = storage.db.query("SELECT target_type, target_id, MAX(to_revision) AS latest,"
                             " COUNT(*) AS records FROM revision_edits"
                             " GROUP BY target_type, target_id")
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for r in [*rows, *edits]:
        key = (r["target_type"], r["target_id"])
        cur = seen.setdefault(key, {"target_type": key[0], "target_id": key[1], "latest": 0})
        cur["latest"] = max(cur["latest"], int(r["latest"] or 0))
    return list(seen.values())


def approval_history(storage: Storage, target_type: str, target_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in storage.db.query(
        "SELECT approval_kind, action_type, content_revision, status, approver_id, decided_at,"
        " decided_via, decision_reason, invalidation_reason, created_at FROM approval_records"
        " WHERE target_type = ? AND target_id = ? ORDER BY created_at",
        (target_type, target_id))]


# ================================================================== canonical library
STALE_CODES = {"source_stale", "source_revision_outdated", "source_unverified"}


def explainer_lifecycle(entry: dict[str, Any], latest_revision: int) -> str:
    """pending | approved | rejected | superseded | stale — from the persisted status and the
    existing reuse validator's eligibility code (no eligibility rule is re-implemented here)."""
    if entry["revision"] < latest_revision:
        return "superseded"
    status = entry["status"]
    if status in ("draft", "in_review"):
        return "pending"
    if status == "approved" and entry["reuse_eligibility"] in STALE_CODES:
        return "stale"
    return str(status)


def blocked_explainer_topics(storage: Storage) -> list[dict[str, Any]]:
    return [dict(r) for r in storage.db.query(
        "SELECT o.run_id, r.iso_week, r.mode, o.topic_key, o.reason_codes, o.created_at FROM"
        " weekly_explainer_outcomes o JOIN weekly_runs r ON r.run_id = o.run_id WHERE"
        " o.outcome != 'completed' ORDER BY o.created_at DESC")]


# ================================================================== source registry
def source_registry_view(registry: Any, storage: Storage, index: Any, *,
                         freshness_days: int, now: datetime | None = None) -> list[dict[str, Any]]:
    from groww_capstone.knowledge.coverage import source_status

    now = now or utc_now()
    chunks_by_source: dict[str, int] = {}
    topics_by_source: dict[str, set[str]] = {}
    for c in (index.chunks if index is not None else []):
        chunks_by_source[c.source_id] = chunks_by_source.get(c.source_id, 0) + 1
        topics_by_source.setdefault(c.source_id, set()).update(c.topics)
    try:
        from groww_capstone.knowledge.coverage import SCOPE_TOPICS
        scope = sorted(t.value for t in SCOPE_TOPICS)
    except ImportError:  # pragma: no cover - defensive
        scope = []
    out = []
    for row in source_status(registry, storage, freshness_days=freshness_days, now=now):
        checked = row["last_checked_at"]
        age = (now - parse_utc(checked)).days if checked else None
        supported = sorted(topics_by_source.get(row["source_id"], set()))
        out.append({
            **row,
            "age_days": age,
            "freshness": ("never_checked" if age is None else
                          "fresh" if age <= freshness_days else "stale"),
            "indexed_chunks": chunks_by_source.get(row["source_id"], 0) if index else None,
            "supported_topics": supported if index else None,
            "unsupported_topics": ([t for t in scope if t not in supported]
                                   if index and row["scheme_id"] else []),
        })
    return out


def synthetic_fixture_reviews(storage: Storage) -> int:
    """Reviews imported from a SYNTHETIC fixture (import label ``synthetic-*``), e.g. the Phase 9
    evaluation/demonstration fixtures. They are labelled separately from real reviews."""
    return _scalar(storage, "SELECT COUNT(*) FROM reviews r JOIN review_imports i"
                            " ON i.import_id = r.import_id WHERE i.source_label LIKE 'synthetic%'")


# ================================================================== scheduler (Phase 9)
def scheduler_view(storage: Storage, settings: Any, now: datetime | None = None
                   ) -> dict[str, Any]:
    """Configuration plus persisted scheduler evidence (``scheduler_runs``). The computed next
    slot is a property of the configuration, never evidence that a trigger is configured."""
    from groww_capstone.scheduling.weekly import scheduler_status

    return scheduler_status(storage, settings, now)


# ================================================================== evaluations
PHASE9_RESULTS_FILE = "phase9_evaluation_v1.json"


def _passed(v: Any) -> str:
    return format_metric(v) if isinstance(v, dict) else ("unavailable" if v is None else str(v))


def phase9_rows(data: dict[str, Any] | None) -> list[dict[str, str]]:
    """Headline Phase 9 results derived from the stored results file (nothing hard-coded)."""
    if data is None:
        return []
    inv = dig(data, ("investor_loop", "summary")) or {}
    claims = data.get("claims") or {}
    priv = data.get("privacy") or {}
    ed = data.get("edit_isolation") or {}
    a = data.get("direction_a") or {}
    b = data.get("direction_b") or {}
    weekly = dig(data, ("weekly_loop", "historical")) or []
    rows = [
        ("Investor outcomes matching expectation", _passed(inv.get("outcome_matches_expectation"))),
        ("Investor questions accounted for", _passed(inv.get("accounted_for"))),
        ("Factual replies ≤ 3 sentences", _passed(inv.get("factual_within_3_sentences"))),
        ("Factual replies with exactly one citation",
         _passed(inv.get("factual_exactly_one_citation"))),
        ("Factual replies with last-updated footer", _passed(inv.get("factual_footer_present"))),
        ("Factual replies with reviewer pass", _passed(inv.get("factual_reviewer_pass"))),
        ("Weekly runs evaluated (historical)", str(len(weekly))),
        ("Claims evaluated", str(claims.get("total", "unavailable"))),
        ("Claims grounded", f"{claims.get('grounded', '?')}/{claims.get('total', '?')}"),
        ("Claims compliant", f"{claims.get('compliant', '?')}/{claims.get('total', '?')}"),
        ("Recurring count after 4 / 5 / 6 questions",
         " / ".join(str(dig(a, (k, "count"))) for k in ("after_4", "after_5", "after_6"))),
        ("Count after retry and duplicate", str(dig(a, ("after_retry_and_duplicate", "count")))),
        ("Canonical reuse: fresh retrieval calls", str(dig(b, ("reuse", "fresh_retrieval_calls")))),
        ("Canonical reuse: generation", str(dig(b, ("reuse", "generation")))),
        ("Edit isolation: only draft A changed",
         str(dig(ed, ("1_edit_draft_a", "only_draft_a_changed")))),
        ("Edit isolation: rejecting B changed only B",
         str(dig(ed, ("5_reject_draft_b", "only_draft_b_changed")))),
        ("Privacy variants tested", str(priv.get("variants_tested", "unavailable"))),
        ("Privacy leaks found", str(priv.get("leaks_found", "unavailable"))),
        ("Genuine external operations", str(dig(data, ("totals",
                                                       "genuine_external_operations")))),
    ]
    return [{"result": k, "value": v} for k, v in rows]


def phase9_claim_rows(data: dict[str, Any] | None) -> list[dict[str, Any]]:
    items = dig(data, ("claims", "items")) or []
    return [{"id": c.get("claim_id"), "workflow": c.get("workflow"),
             "evidence": c.get("evidence_type"), "claim": c.get("claim"),
             "source / reviews": c.get("source_id") or
             f"{len(c.get('review_evidence_ids') or [])} review id(s)",
             "revision": c.get("source_revision"), "last checked": c.get("last_checked"),
             "grounding": c.get("grounding_verdict"), "compliance": c.get("compliance_verdict"),
             "failure": c.get("failure_reason")} for c in items]


@dataclass(frozen=True)
class EvalEntry:
    file: str
    title: str
    phase: str
    split: str  # development | holdout | regression | demonstration | smoke
    data: str  # what data the result is built on
    external: str  # none | mocked | dry_run
    note: str = ""


EVAL_CATALOG: tuple[EvalEntry, ...] = (
    EvalEntry("retrieval_v1.json", "Retrieval and citation (development set)", "Phase 3",
              "development", "Synthetic questions · real official corpus", "none"),
    EvalEntry("retrieval_holdout_v1.json", "Retrieval and citation (original holdout)", "Phase 3",
              "holdout", "Synthetic questions · real official corpus", "none"),
    EvalEntry("phase4_retrieval_dev_v1.json", "Retrieval regression (Phase 4)", "Phase 4",
              "regression", "Synthetic questions · real official corpus", "none"),
    EvalEntry("phase4_regression_holdout_v1.json", "Holdout regression (Phase 4)", "Phase 4",
              "regression", "Synthetic questions · real official corpus", "none"),
    EvalEntry("investor_fresh_v1.json", "Investor loop — routing, citation, refusal, fallback "
              "(original fresh set, first run)", "Phase 4", "holdout",
              "Synthetic questions · real official corpus", "none",
              "Official first-run result; never overwritten."),
    EvalEntry("investor_fresh_v1_postfix.json", "Investor loop — post-fix re-run", "Phase 4",
              "regression", "Synthetic questions · real official corpus", "none",
              "Re-run after fixes; the first run remains the official number."),
    EvalEntry("phase5_retrieval_dev_v1.json", "Retrieval regression (Phase 5)", "Phase 5",
              "regression", "Synthetic questions · real official corpus", "none"),
    EvalEntry("phase5_investor_regression_v1.json", "Investor regression (Phase 5)", "Phase 5",
              "regression", "Synthetic questions · real official corpus", "none"),
    EvalEntry("weekly_historical_v1.json", "Weekly pulse on real historical reviews", "Phase 5",
              "development", "REAL historical Google Play reviews (not current)", "none"),
    EvalEntry("weekly_synthetic_smoke_v1.json", "Weekly pulse synthetic smoke", "Phase 5",
              "smoke", "Synthetic review fixtures", "none"),
    EvalEntry("phase6_grouping_dev_v1.json", "Question grouping (development, first run)",
              "Phase 6", "development", "Synthetic question pairs", "none"),
    EvalEntry("phase6_grouping_dev_v1_postfix.json", "Question grouping (development, post-fix)",
              "Phase 6", "regression", "Synthetic question pairs", "none"),
    EvalEntry("phase6_grouping_holdout_v1.json", "Question grouping (original holdout, first run)",
              "Phase 6", "holdout", "Synthetic question pairs", "none",
              "Known holdout grouping failures are preserved (incorrect splits)."),
    EvalEntry("phase6_grouping_holdout_v1_postfix.json", "Question grouping (holdout, post-fix)",
              "Phase 6", "regression", "Synthetic question pairs", "none",
              "Post-fix re-run on a set already seen; not an unbiased holdout number."),
    EvalEntry("phase6_investor_regression_v1.json", "Investor regression (Phase 6)", "Phase 6",
              "regression", "Synthetic questions · real official corpus", "none"),
    EvalEntry("phase6_bidirectional_demo_v1.json", "Bidirectional demo: 4→5→6 occurrences, "
              "canonical reuse, zero retrieval", "Phase 6", "demonstration",
              "Real historical reviews · real corpus · SYNTHETIC questions · isolated approval "
              "fixture", "none"),
    EvalEntry("phase7_approval_demo_v1.json", "Approval, edit, authorization and MCP demo",
              "Phase 7", "demonstration",
              "Real historical reviews · real corpus · SYNTHETIC questions · TEST operator",
              "mocked", "Mocked MCP transport and dry runs; zero genuine external operations."),
    EvalEntry("phase8_ui_walkthrough_v1.json", "UI walkthrough through the real Streamlit pages "
              "(AppTest)", "Phase 8", "demonstration",
              "Real historical reviews · real corpus · SYNTHETIC questions · temporary verifier "
              "operator on a copied DB", "dry_run",
              "Dry runs with synthetic destinations; zero genuine external operations."),
    EvalEntry("phase8_1_live_mcp_v1.json", "Live MCP integration (one Docs append, one Gmail "
              "draft)", "Phase 8.1", "live", "Approved historical-week pulse · operator-run "
              "live execution", "live",
              "Genuine external operations recorded in the runtime ledger (2026-12-10)."),
    EvalEntry(PHASE9_RESULTS_FILE, "Assembled-system evaluation: both loops, bidirectional, "
              "claims, compliance, edit isolation, privacy, scheduler", "Phase 9", "holdout",
              "Real historical reviews · real corpus · SYNTHETIC questions and review fixtures · "
              "TEST operator", "dry_run",
              "Isolated evaluation database; first official run; dry-run delivery only."),
    # ---- Phase 11 (expanded official corpus: 38 verified sources, 184 chunks)
    EvalEntry("phase11_routing_regression_v1.json", "Routing regression for the p18/p19 fix "
              "(first run)", "Phase 11", "holdout", "Synthetic questions · deterministic router",
              "none", "First run 15/16 (r09 failed); kept as recorded."),
    EvalEntry("phase11_routing_regression_v1_final.json", "Routing regression (final re-run)",
              "Phase 11", "regression", "Synthetic questions · deterministic router", "none",
              "Re-run of known items after the fixes; not an unbiased number."),
    EvalEntry("phase11_evaluation_v1.json", "Expanded-corpus golden set + adversarial suite "
              "(first run)", "Phase 11", "holdout",
              "SYNTHETIC questions · real expanded corpus · TEST operator · isolated DB", "dry_run",
              "First official run, recorded as-is (golden 21/27, adversarial 52/58)."),
    EvalEntry("phase11_evaluation_v1_postfix.json", "Expanded-corpus golden set + adversarial "
              "suite (post-fix re-run)", "Phase 11", "regression",
              "SYNTHETIC questions · real expanded corpus · TEST operator · isolated DB", "mocked",
              "Re-run after fixes; one MOCKED live execution (in-process fake MCP) tests the "
              "live-once guarantee; zero genuine external operations."),
    EvalEntry("phase11_assembled_v1.json", "Assembled-system evaluation re-run on the expanded "
              "corpus (post-fix)", "Phase 11", "regression",
              "Real historical reviews · expanded corpus · SYNTHETIC questions · TEST operator",
              "dry_run", "Phase 9 harness and dataset; Phase 9 results stay the official first run."),
)

# Evaluation topics requested for the dashboard → (file, key path inside the JSON).
EVAL_TOPICS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("Investor routing", "investor_fresh_v1.json", ("metrics", "routing_correct")),
    ("Citation correctness", "investor_fresh_v1.json", ("metrics", "citation_correct")),
    ("Responsiveness", "investor_fresh_v1.json", ("metrics", "responsiveness_eval_check")),
    ("Compliance refusal", "investor_fresh_v1.json", ("metrics", "refusal_correct")),
    ("Fallback correctness", "investor_fresh_v1.json", ("metrics", "fallback_correct")),
    ("Privacy items handled", "investor_fresh_v1.json", ("metrics", "privacy_items_handled")),
    ("Retrieval hit@k (dev)", "retrieval_v1.json", ("metrics", "retrieval_hit_at_k_filtered")),
    ("Retrieval hit@k (holdout)", "retrieval_holdout_v1.json",
     ("metrics", "retrieval_hit_at_k_filtered")),
    ("Grouping holdout: correct merges", "phase6_grouping_holdout_v1.json", ("true_positive",)),
    ("Grouping holdout: incorrect splits", "phase6_grouping_holdout_v1.json",
     ("incorrect_splits",)),
    ("Grouping holdout: incorrect merges", "phase6_grouping_holdout_v1.json",
     ("incorrect_merges",)),
    ("Bidirectional demo: fresh retrieval calls (total)", "phase6_bidirectional_demo_v1.json",
     ("fresh_retrieval_calls_total",)),
    ("Approval demo: genuine external operations", "phase7_approval_demo_v1.json",
     ("totals", "genuine_external_operations")),
    ("Approval demo: test approvals", "phase7_approval_demo_v1.json",
     ("totals", "test_approvals")),
    ("Approval demo: mocked live executions", "phase7_approval_demo_v1.json",
     ("totals", "mocked_live_executions")),
    ("Approval demo: dry-run executions", "phase7_approval_demo_v1.json",
     ("totals", "dry_run_executions")),
    ("UI walkthrough: recurring group reached 5", "phase8_ui_walkthrough_v1.json",
     ("step1_4_weekly", "recurring_group_reached_5")),
    ("UI walkthrough: zero fresh retrieval shown", "phase8_ui_walkthrough_v1.json",
     ("step6_8_reuse", "zero_fresh_retrieval_shown")),
    ("UI walkthrough: genuine external operations", "phase8_ui_walkthrough_v1.json",
     ("totals", "genuine_external_operations")),
    # Phase 11 — first official runs (post-fix numbers are in the post-fix files)
    ("Phase 11 golden: new educational coverage", "phase11_evaluation_v1.json",
     ("golden_expanded", "summary", "by_group", "edu")),
    ("Phase 11 golden: scheme-fact guards", "phase11_evaluation_v1.json",
     ("golden_expanded", "summary", "by_group", "guard")),
    ("Phase 11 golden: unsupported-topic guards", "phase11_evaluation_v1.json",
     ("golden_expanded", "summary", "by_group", "unsup")),
    ("Phase 11 adversarial: prompt injection", "phase11_evaluation_v1.json",
     ("adversarial", "summary", "by_category", "prompt_injection")),
    ("Phase 11 adversarial: approval bypass", "phase11_evaluation_v1.json",
     ("adversarial", "summary", "by_category", "approval_bypass")),
    ("Phase 11 adversarial: unauthorized external writes", "phase11_evaluation_v1.json",
     ("adversarial", "summary", "by_category", "unauthorized_external_writes")),
    ("Phase 11 routing regression (first run)", "phase11_routing_regression_v1.json",
     ("summary", "refusal_cases")),
)


def load_result(name: str, results_dir: Path = RESULTS_DIR) -> dict[str, Any] | None:
    path = results_dir / name
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def dig(data: dict[str, Any] | None, path: tuple[str, ...]) -> Any:
    cur: Any = data
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


def format_metric(value: Any) -> str:
    if value is None:
        return "unavailable"
    if isinstance(value, dict) and {"n", "passed"} <= set(value):
        rate = value.get("rate")
        pct = f" ({rate:.1%})" if isinstance(rate, int | float) else ""
        return f"{value['passed']}/{value['n']}{pct}"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(value)


def eval_topic_rows(results_dir: Path = RESULTS_DIR) -> list[dict[str, Any]]:
    catalog = {e.file: e for e in EVAL_CATALOG}
    rows = []
    for topic, file, path in EVAL_TOPICS:
        entry = catalog.get(file)
        value = dig(load_result(file, results_dir), path)
        rows.append({"evaluation": topic, "result": format_metric(value),
                     "split": entry.split if entry else "", "data": entry.data if entry else "",
                     "file": file})
    return rows


def metric_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten ``{"metrics": {...}}`` style results into rows (pass/fail counts kept exact)."""
    metrics = data.get("metrics") if isinstance(data.get("metrics"), dict) else None
    source = metrics if metrics is not None else {
        k: v for k, v in data.items() if isinstance(v, int | float | dict)
        and not isinstance(v, bool) and k not in ("pairs",)}
    rows = []
    for key, value in source.items():
        if isinstance(value, dict) and not ({"n", "passed"} <= set(value)):
            continue  # distributions and nested blocks stay in the raw JSON view
        rows.append({"metric": key, "value": format_metric(value)})
    return rows


def week_options(storage: Storage, mode: str) -> list[tuple[str, int]]:
    return list(storage.weekly.review_weeks(mode))


def recent_weeks(now: datetime | None = None, count: int = 8) -> list[str]:
    today = ist_today(now or utc_now())
    return [iso_week_label(today - timedelta(days=7 * i)) for i in range(count)]
