"""Human approvals.

* :mod:`.binding` (Phase 2) — content hashing, destination fingerprints, binding verification.
* :mod:`.auth` (Phase 7) — operator credentials (PBKDF2) and server-side sessions.
* :mod:`.artifacts` (Phase 7) — exact reviewable content and revision history per artefact.
* :mod:`.validation` (Phase 7) — approval prerequisites and human-edit revalidation.
* :mod:`.service` (Phase 7) — preview / approve / reject / edit / withdraw.

The DB schema enforces immutability, invalidation on edit, and uniqueness.
"""
