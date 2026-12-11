"""Approval-ready previews of weekly artefacts (Phase 5 preparation for Phase 7).

These functions only **render** what a later, separately authorized action would send, and build
the content-approval *binding* (target, exact revision, SHA-256 of the exact content). They never
call Google Docs, Gmail or MCP, never write approval records, and never authorize anything.
Each external action keeps its own binding — Docs append and Gmail draft are never combined.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from groww_capstone.approvals.binding import content_sha256
from groww_capstone.models.domain import ApprovalAction
from groww_capstone.models.enums import ActionType, ApprovalKind, TargetType
from groww_capstone.storage.repositories import Storage

EXTERNAL_ACTIONS_EXECUTED = False  # Phase 5 executes no external action, by construction


@dataclass(frozen=True)
class ArtifactPreview:
    preview_kind: str  # google_docs_append | gmail_draft | explainer_publication
    target_type: TargetType
    target_id: str
    revision: int
    content: str
    content_sha256: str
    status: str  # the artefact's own status, e.g. in_review (pending approval)

    def content_binding(self) -> ApprovalAction:
        """The content-approval binding a human approval (Phase 7) would have to match."""
        return ApprovalAction(kind=ApprovalKind.CONTENT_APPROVAL,
                              action_type=ActionType.CONTENT_REVIEW, target_type=self.target_type,
                              target_id=self.target_id, content_revision=self.revision,
                              content_sha256=self.content_sha256)


def _pulse(storage: Storage, run_id: str):  # type: ignore[no-untyped-def]
    row = storage.weekly.pulse(run_id)
    if row is None:
        raise LookupError("no completed pulse for this run")
    if content_sha256(row["body_markdown"]) != row["content_sha256"]:
        raise ValueError("stored pulse content does not match its hash")
    return row


def docs_append_preview(storage: Storage, run_id: str) -> ArtifactPreview:
    row = _pulse(storage, run_id)
    return ArtifactPreview("google_docs_append", TargetType.WEEKLY_PULSE, run_id, row["revision"],
                           row["body_markdown"], row["content_sha256"], row["status"])


def gmail_draft_preview(storage: Storage, run_id: str) -> ArtifactPreview:
    """Gmail *draft* preview (never send). Subject line is part of the hashed content."""
    row = _pulse(storage, run_id)
    run = storage.weekly.get(run_id)
    assert run is not None
    content = f"Subject: Weekly review pulse {run['iso_week']}\n\n{row['body_markdown']}"
    return ArtifactPreview("gmail_draft", TargetType.WEEKLY_PULSE, run_id, row["revision"],
                           content, content_sha256(content), row["status"])


def explainer_publication_preview(storage: Storage, explainer_id: str, revision: int
                                  ) -> ArtifactPreview:
    import json

    row = storage.weekly.explainer(explainer_id, revision)
    if row is None:
        raise LookupError("unknown explainer revision")
    sources = storage.weekly.explainer_sources(explainer_id, revision)
    content = render_explainer_content(row["title"] or row["topic_key"],
                                       json.loads(row["bullets_json"]), sources)
    if content_sha256(content) != row["content_sha256"]:
        raise ValueError("stored explainer content does not match its hash")
    return ArtifactPreview("explainer_publication", TargetType.CANONICAL_EXPLAINER, explainer_id,
                           revision, content, row["content_sha256"], row["status"])


def render_explainer_content(title: str, bullets: list[str], sources: Any) -> str:
    """The exact explainer text an approver approves; its SHA-256 is the approval binding.
    ``sources`` rows need ``position``, ``title``, ``official_url`` and ``last_checked_at``."""
    lines = [title, ""]
    lines += [f"- {b}" for b in bullets]
    lines += ["", "Official sources:"]
    lines += [f"{s['position']}. {s['title']}: {s['official_url']} (last checked "
              f"{s['last_checked_at']})" for s in sources]
    return "\n".join(lines)
