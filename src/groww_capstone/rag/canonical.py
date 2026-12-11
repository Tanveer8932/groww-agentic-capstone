"""Read-only canonical explainer lookup (Phase 3 interface, connected to the Phase 5 repository).

The investor loop may reuse an explainer only when it is **approved, current, and applicable**
(direction 2 of the bidirectional loop; the reuse path itself is Phase 6):

* ``status = 'approved'`` with an approval time — pending (``in_review``/``draft``), rejected,
  stale, or superseded explainers are never returned;
* it carries exactly its two official sources, each still registered as ``verified`` and each
  cited at the source's *current* revision (a newer snapshot makes the explainer not current);
* its ``topic_key`` equals the requested key (``<scheme_id|general>.<topic>``), so a general
  explainer never answers a scheme-specific key and vice versa.

The match keeps the original source IDs, revisions and URLs so a reuse cites the explainer's own
official provenance. Phase 5 creates explainers only as *pending*; nothing here approves anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from groww_capstone.storage.db import Database
from groww_capstone.storage.repositories import current_revision_order


@dataclass(frozen=True)
class CanonicalSourceRef:
    source_id: str
    source_revision: int
    official_url: str


@dataclass(frozen=True)
class CanonicalMatch:
    explainer_id: str
    revision: int
    topic_key: str
    sources: tuple[CanonicalSourceRef, ...] = field(default=())


def topic_key(scheme_id: str | None, topic: str) -> str:
    return f"{scheme_id or 'general'}.{topic}"


class CanonicalExplainerLookup(Protocol):
    def find_approved(self, key: str) -> CanonicalMatch | None: ...


class SqliteCanonicalExplainerLookup:
    def __init__(self, db: Database) -> None:
        self._db = db

    def find_approved(self, key: str) -> CanonicalMatch | None:
        rows = self._db.query(
            "SELECT explainer_id, revision, topic_key FROM canonical_explainers"
            " WHERE topic_key = ? AND status = 'approved' AND approved_at IS NOT NULL"
            " ORDER BY revision DESC LIMIT 1",
            (key,),
        )
        if not rows:
            return None
        row = rows[0]
        sources = self._db.query(
            "SELECT es.source_id, sr.revision AS cited_revision, s.official_url,"
            " s.verification_status,"
            " (SELECT r2.revision FROM source_revisions r2 WHERE r2.source_id = es.source_id"
            f"   ORDER BY {current_revision_order('r2')} LIMIT 1) AS current_revision"
            " FROM explainer_sources es"
            " JOIN source_revisions sr ON sr.source_revision_id = es.source_revision_id"
            " JOIN sources s ON s.source_id = es.source_id"
            " WHERE es.explainer_id = ? AND es.revision = ? ORDER BY es.position",
            (row["explainer_id"], row["revision"]),
        )
        if len(sources) != 2:  # an approved explainer must carry its two official sources
            return None
        for s in sources:
            if s["verification_status"] != "verified" or s["cited_revision"] != s["current_revision"]:
                return None  # source no longer verified, or a newer revision exists: not current
        refs = tuple(CanonicalSourceRef(s["source_id"], int(s["cited_revision"]), s["official_url"])
                     for s in sources)
        return CanonicalMatch(row["explainer_id"], row["revision"], row["topic_key"], refs)


class NoCanonicalExplainers:
    """Explicit 'nothing approved yet' lookup."""

    def find_approved(self, key: str) -> CanonicalMatch | None:
        return None
