"""Exact external delivery payloads for approved weekly packages (Phase 7).

A weekly *package* is the approved pulse of one weekly run plus every canonical explainer that run
completed **and** that is currently approved through the approval service. Explainers that are
pending, rejected, superseded, or blocked are listed as *not included* with their state — never
silently represented as delivered. The manifest binds the exact revision and SHA-256 of every
included artefact.

Destinations come only from trusted configuration (``GOOGLE_DOCS_DOCUMENT_ID``,
``GMAIL_DRAFT_RECIPIENTS``); nothing is inferred from content. The payload is the exact MCP tool
``arguments`` object; ``payload_sha256`` is the SHA-256 of its canonical JSON together with the tool
name. Persistent records hold only fingerprints and hashes, and UIs show masked destinations.

Privacy: ``guard_mcp_payload`` scans the **content** fields (document text, subject, body). The
destination fields (document ID, operator-configured recipient addresses) are not investor
content: they are validated separately against the trusted configuration (exact match, format).
This is a narrowly scoped rule for configured destinations, not a privacy-detector exception.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from groww_capstone.approvals.artifacts import (
    explainer_revision,
    pulse_snapshot,
    render_explainer,
)
from groww_capstone.approvals.binding import content_sha256, destination_fingerprint
from groww_capstone.delivery.contract import DOC_APPEND_TOOL, DRAFT_TOOL, TOOL_FOR_ACTION
from groww_capstone.errors import AppError, PrivacyViolationError
from groww_capstone.models.common import sha256_text
from groww_capstone.models.enums import ActionType
from groww_capstone.privacy.guards import guard_mcp_payload
from groww_capstone.rag.canonical_reuse import APPROVAL_SERVICE_CHANNEL
from groww_capstone.storage.db import Database

_EMAIL = re.compile(r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9\-]{1,63}(?:\.[A-Za-z0-9\-]{1,63})+$")
_DOC_ID = re.compile(r"^[A-Za-z0-9_\-]{20,128}$")
MAX_RECIPIENTS = 10


class DeliveryError(AppError):
    public_message = "The external delivery could not be prepared."


@dataclass(frozen=True)
class Destination:
    action_type: ActionType
    fingerprint: str
    label: str  # safe, persisted (no identifier)
    display: str  # masked, for operator UIs/CLI
    arguments: dict[str, Any] = field(repr=False)  # raw destination arguments (never persisted)


def _mask_email(addr: str) -> str:
    local, _, domain = addr.partition("@")
    host, _, tld = domain.rpartition(".")
    return f"{local[:1]}***@{host[:1]}***.{tld}"


def resolve_destination(settings: Any, action_type: ActionType) -> Destination:
    """The trusted, configured destination for an action (never inferred)."""
    if action_type is ActionType.GOOGLE_DOCS_APPEND:
        if settings.google_docs_document_id is None:
            raise DeliveryError("GOOGLE_DOCS_DOCUMENT_ID is not configured.")
        doc = settings.google_docs_document_id.get_secret_value().strip()
        if not _DOC_ID.match(doc):
            raise DeliveryError("GOOGLE_DOCS_DOCUMENT_ID is not a valid document ID.")
        fp = destination_fingerprint(action_type, document_id=doc)
        return Destination(action_type, fp, "gdoc:configured-document",
                           f"Google Doc …{doc[-4:]} (configured)", {"documentId": doc})
    if action_type is ActionType.GMAIL_CREATE_DRAFT:
        if settings.gmail_draft_recipients is None:
            raise DeliveryError("GMAIL_DRAFT_RECIPIENTS is not configured.")
        raw = [r.strip() for r in settings.gmail_draft_recipients.get_secret_value().split(",")]
        recipients = sorted({r.lower() for r in raw if r})
        if not recipients or len(recipients) > MAX_RECIPIENTS or not all(
                _EMAIL.match(r) for r in recipients):
            raise DeliveryError("GMAIL_DRAFT_RECIPIENTS must list 1-10 valid email addresses.")
        fp = destination_fingerprint(action_type, recipients=recipients)
        return Destination(action_type, fp, f"gmail:configured-recipients-{len(recipients)}",
                           ", ".join(_mask_email(r) for r in recipients) + " (configured)",
                           {"to": recipients})
    raise DeliveryError("Content review has no external destination.")


@dataclass
class PackageItem:
    target_type: str
    target_id: str
    revision: int
    content_sha256: str
    included: bool
    state: str  # approved | pending_approval | rejected | superseded | blocked | ...
    label: str

    def manifest(self) -> dict[str, Any]:
        return {"target_type": self.target_type, "target_id": self.target_id,
                "revision": self.revision, "content_sha256": self.content_sha256}


@dataclass
class DeliveryPayload:
    action_type: ActionType
    tool: str
    run_id: str
    pulse_revision: int
    pulse_sha256: str
    items: list[PackageItem]
    text: str  # exact appended text / exact draft body
    subject: str | None
    destination: Destination
    arguments: dict[str, Any] = field(repr=False)
    payload_sha256: str = ""

    @property
    def manifest_json(self) -> str:
        return json.dumps([i.manifest() for i in self.items if i.included], sort_keys=True)


def payload_hash(tool: str, arguments: dict[str, Any]) -> str:
    return sha256_text(json.dumps({"tool": tool, "arguments": arguments}, sort_keys=True,
                                  separators=(",", ":"), ensure_ascii=False))


def _content_approved(db: Database, target_type: str, target_id: str, revision: int,
                      sha: str) -> bool:
    rows = db.query(
        "SELECT approver_id, decided_via FROM approval_records WHERE approval_kind ="
        " 'content_approval' AND target_type = ? AND target_id = ? AND content_revision = ? AND"
        " content_sha256 = ? AND status = 'approved'", (target_type, target_id, revision, sha))
    return any(r["decided_via"] == APPROVAL_SERVICE_CHANNEL for r in rows)


def package_items(db: Database, run_id: str) -> tuple[Any, list[PackageItem]]:
    pulse = pulse_snapshot(db, run_id)
    if pulse is None:
        raise DeliveryError("This weekly run has no pulse.")
    items = [PackageItem("weekly_pulse", run_id, pulse.revision, pulse.content_sha256,
                         pulse.status == "content_approved" and pulse.integrity_ok and
                         _content_approved(db, "weekly_pulse", run_id, pulse.revision,
                                           pulse.content_sha256),
                         pulse.status, pulse.label)]
    for t in db.query("SELECT * FROM weekly_explainer_topics WHERE run_id = ? ORDER BY position",
                      (run_id,)):
        if t["outcome"] != "completed":
            items.append(PackageItem("canonical_explainer", t["topic_key"], 0, "0" * 64, False,
                                     "blocked:" + (t["reason_codes"] or "unknown"),
                                     f"Explainer topic {t['topic_key']}"))
            continue
        e = explainer_revision(db, t["explainer_id"])
        content = render_explainer(db, e)
        ok = (e["status"] == "approved" and content_sha256(content) == e["content_sha256"]
              and _content_approved(db, "canonical_explainer", e["explainer_id"], e["revision"],
                                    e["content_sha256"]))
        items.append(PackageItem("canonical_explainer", e["explainer_id"], e["revision"],
                                 e["content_sha256"], ok,
                                 "approved" if ok else ("pending_approval" if e["status"] in (
                                     "draft", "in_review") else e["status"]),
                                 f"Explainer {e['topic_key']}"))
    return pulse, items


def render_package_text(db: Database, run_id: str) -> tuple[Any, list[PackageItem], str]:
    pulse, items = package_items(db, run_id)
    if not items[0].included:
        raise DeliveryError("The weekly pulse has no valid content approval.")
    lines = [f"=== Groww weekly review pulse {pulse.meta['iso_week']} — approved revision "
             f"r{pulse.revision} ===", "", pulse.content.strip()]
    for it in items[1:]:
        if it.included:
            e = explainer_revision(db, it.target_id, it.revision)
            lines += ["", f"--- Canonical explainer (approved revision r{it.revision}) ---",
                      render_explainer(db, e).strip()]
    excluded = [it for it in items[1:] if not it.included]
    if excluded:
        lines += ["", "--- Canonical explainers not included ---"]
        lines += [f"- {it.label}: {it.state.replace('_', ' ')}" for it in excluded]
    lines += ["", f"Approved content hash (pulse r{pulse.revision}): "
                  f"{pulse.content_sha256[:16]}"]
    return pulse, items, "\n".join(lines) + "\n"


def build_payload(db: Database, settings: Any, run_id: str, action_type: ActionType
                  ) -> DeliveryPayload:
    dest = resolve_destination(settings, action_type)
    pulse, items, text = render_package_text(db, run_id)
    tool = TOOL_FOR_ACTION[action_type]
    subject = None
    if tool == DOC_APPEND_TOOL:
        # the server prepends one newline (ensureLeadingNewline) before appending ``content``
        args = {"documentId": dest.arguments["documentId"], "content": text,
                "ensureLeadingNewline": True}
        scanned: dict[str, Any] = {"content": args["content"]}
    else:
        label = " (historical dataset)" if pulse.historical else ""
        subject = f"[Draft] Groww weekly review pulse {pulse.meta['iso_week']}{label}"
        args = {"to": list(dest.arguments["to"]), "subject": subject, "body": text,
                "bodyType": "text"}
        scanned = {"subject": subject, "body": text}
    try:
        guard_mcp_payload(scanned)
    except PrivacyViolationError:
        raise DeliveryError("The delivery content failed the privacy check.") from None
    assert tool in (DOC_APPEND_TOOL, DRAFT_TOOL)
    out = DeliveryPayload(action_type, tool, run_id, pulse.revision, pulse.content_sha256, items,
                          text, subject, dest, args)
    out.payload_sha256 = payload_hash(tool, args)
    return out
