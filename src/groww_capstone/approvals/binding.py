"""Approval binding primitives (implemented, Phase 2). The approval *workflow* is Phase 7.

An action authorization binds: action type, target, content revision, content SHA-256, exact
destination fingerprint, approver, and time. Before execution the executor recomputes the content
hash and destination fingerprint from the payload it is about to send and calls
:func:`verify_binding`; any mismatch refuses execution.
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Sequence

from groww_capstone.errors import ApprovalError
from groww_capstone.models.common import digest_id
from groww_capstone.models.domain import ApprovalRecord
from groww_capstone.models.enums import ActionType, ApprovalKind, ApprovalStatus


def content_sha256(content: str) -> str:
    """SHA-256 of NFC-normalised UTF-8 content with normalised line endings."""
    normalised = unicodedata.normalize("NFC", content.replace("\r\n", "\n"))
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


def destination_fingerprint(
    action_type: ActionType,
    *,
    document_id: str | None = None,
    tab_id: str | None = None,
    recipients: Sequence[str] = (),
    cc: Sequence[str] = (),
    bcc: Sequence[str] = (),
) -> str:
    """Fingerprint of an exact destination. Raw destinations (doc IDs, emails) are never stored."""
    if action_type is ActionType.GOOGLE_DOCS_APPEND:
        if not document_id or recipients or cc or bcc:
            raise ApprovalError("A Docs append destination is exactly one document.")
        canonical = f"gdoc|{document_id.strip()}|{(tab_id or '').strip()}"
    elif action_type is ActionType.GMAIL_CREATE_DRAFT:
        if document_id or not recipients:
            raise ApprovalError("A Gmail draft destination needs at least one recipient.")

        def norm(values: Sequence[str]) -> str:
            return ",".join(sorted({v.strip().lower() for v in values if v.strip()}))

        canonical = f"gmail|to={norm(recipients)}|cc={norm(cc)}|bcc={norm(bcc)}"
    else:
        raise ApprovalError("Content review has no destination.")
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def execution_id(record: ApprovalRecord) -> str:
    """Deterministic, unique execution ID for one authorization's exact binding."""
    a = record.action
    canonical = "|".join(
        [
            a.action_type.value,
            a.target_type.value,
            a.target_id,
            str(a.content_revision),
            a.content_sha256,
            a.destination_fingerprint or "",
        ]
    )
    return digest_id("exe", hashlib.sha256(canonical.encode("utf-8")).hexdigest())


def verify_binding(
    record: ApprovalRecord,
    *,
    action_type: ActionType,
    target_id: str,
    current_revision: int,
    payload_content: str,
    payload_destination_fingerprint: str,
) -> None:
    """Raise :class:`ApprovalError` unless ``record`` authorizes exactly this execution."""
    a = record.action
    checks = (
        record.status is ApprovalStatus.APPROVED,
        a.kind is ApprovalKind.ACTION_AUTHORIZATION,
        a.action_type is action_type,
        a.target_id == target_id,
        a.content_revision == current_revision,
        a.content_sha256 == content_sha256(payload_content),
        a.destination_fingerprint == payload_destination_fingerprint,
    )
    if not all(checks):
        raise ApprovalError(details={"failed_check": checks.index(False)})
