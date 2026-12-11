"""Official source registry (implemented, Phase 2; the registry itself is UNCONFIGURED).

Only explicitly listed source URLs are approved. A URL must:

* be ``https`` with no credentials, no custom port, no fragment, no IP-literal host;
* have a hostname that **exactly** matches an approved host (no suffix/prefix matching, no
  punycode or non-ASCII hosts unless listed exactly, no trailing dot);
* have a path under one of that host's approved path prefixes, with no ``..`` segments,
  backslashes, or encoded separators;
* appear as a source entry in the registry (being on an approved host is not enough).

Redirects are allowed only to a URL on the **same** approved host that is itself approved.

Phase 3: the registry is configured with a **reconstructed** official corpus (the five original
assignment-provided HDFC scheme URLs remain unavailable). Every entry records its
``corpus_origin`` so the corpus can never be presented as the assignment-provided one. Dynamic
state (fetch status, revision, hash, last checked) lives in the database, not in this file.

Query strings are part of a source's identity (AMFI pages are selected by ``?zoneName=``): URLs are
compared exactly, including the query, and never normalized by dropping parameters.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit

import yaml
from pydantic import Field, StringConstraints, ValidationError, field_validator, model_validator

from groww_capstone.errors import SourceRegistryError, SourceUrlNotApprovedError
from groww_capstone.models.common import CapstoneModel, SafeText, SafeToken
from groww_capstone.models.domain import SourceRecord
from groww_capstone.models.enums import CorpusOrigin, PlanType, SourceCategory

_HOST_RE = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class RegistryStatus(StrEnum):
    UNCONFIGURED = "unconfigured"
    CONFIGURED = "configured"


class ApprovedHost(CapstoneModel):
    hostname: Annotated[str, StringConstraints(min_length=4, max_length=253)]
    path_prefixes: Annotated[list[str], Field(min_length=1)]
    publisher: Annotated[SafeText, Field(min_length=2, max_length=200)]

    @field_validator("hostname")
    @classmethod
    def _exact_ascii_host(cls, value: str) -> str:
        if value != value.lower() or not _HOST_RE.match(value) or value.startswith("xn--"):
            raise ValueError("approved hosts must be lower-case ASCII DNS names")
        return value

    @field_validator("path_prefixes")
    @classmethod
    def _prefixes(cls, value: list[str]) -> list[str]:
        for prefix in value:
            if not prefix.startswith("/") or ".." in prefix or "\\" in prefix or "%" in prefix:
                raise ValueError("path prefixes must be absolute and literal")
        return value


class ExtractionProfile(CapstoneModel):
    """Where a page's factual content lives. Anchors are literal heading texts, not selectors."""

    content_root: Literal["main", "body"] = "body"
    #: Content starts at the first heading of this level (breadcrumbs before it are dropped).
    start_heading: Literal["h1", "h2"] = "h1"
    #: Extraction stops at the first heading whose text equals one of these (case-insensitive).
    stop_headings: list[Annotated[str, StringConstraints(min_length=2, max_length=80)]] = Field(
        default_factory=list
    )
    # ---- Phase 4: bounded PDF extraction (official scheme documents only)
    document_format: Literal["html", "pdf"] = "html"
    #: A PDF with more pages than this is rejected (never partially guessed).
    pdf_max_pages: Annotated[int, Field(ge=1, le=60)] = 40
    #: Literal section anchors to extract from a PDF; everything else is ignored.
    pdf_sections: list[PdfSection] = Field(default_factory=list)

    @model_validator(mode="after")
    def _pdf_needs_sections(self) -> ExtractionProfile:
        if self.document_format == "pdf" and not self.pdf_sections:
            raise ValueError("a PDF source must declare the sections to extract")
        if self.document_format == "html" and self.pdf_sections:
            raise ValueError("pdf_sections apply to PDF sources only")
        return self


class PdfSection(CapstoneModel):
    """One section to extract from a PDF: starts at the first line containing ``anchor`` and ends
    at a ``stop`` phrase, the next numbered heading, or ``max_lines`` lines (whichever is first)."""

    anchor: Annotated[str, StringConstraints(min_length=4, max_length=120)]
    label: Annotated[SafeText, Field(min_length=3, max_length=80)]
    stop: list[Annotated[str, StringConstraints(min_length=4, max_length=120)]] = Field(
        default_factory=list)
    max_lines: Annotated[int, Field(ge=1, le=80)] = 20


ExtractionProfile.model_rebuild()


class RegistrySource(SourceRecord):
    """A registry entry: a :class:`SourceRecord` plus static provenance and extraction config."""

    corpus_origin: CorpusOrigin  # required in the registry
    extraction: ExtractionProfile = Field(default_factory=ExtractionProfile)
    notes: Annotated[SafeText, Field(max_length=500)] = ""
    #: Phase 4: a supplemental official document is registered only because a registered scheme
    #: page links to it. This names that page (provenance), and ``supplemental_reason`` says why.
    linked_from: SafeToken | None = None
    supplemental_reason: Annotated[SafeText, Field(max_length=300)] = ""

    @model_validator(mode="after")
    def _registry_rules(self) -> RegistrySource:
        scheme_page = self.category in (
            SourceCategory.SCHEME_PAGE, SourceCategory.SCHEME_INFORMATION_DOCUMENT,
            SourceCategory.KEY_INFORMATION_MEMORANDUM, SourceCategory.FACTSHEET,
        )
        if scheme_page and (self.scheme_id is None or self.plan_type is PlanType.NOT_APPLICABLE):
            raise ValueError("scheme documents must declare scheme_id and plan_type")
        if not scheme_page and self.scheme_id is not None:
            raise ValueError("educational sources must not declare a scheme")
        if self.revision or self.snapshot_sha256 or self.last_checked_at:
            raise ValueError("dynamic source state belongs in the database, not the registry")
        if (self.linked_from is None) != (not self.supplemental_reason):
            raise ValueError("a supplemental document needs both linked_from and a reason")
        if self.extraction.document_format == "pdf" and self.linked_from is None:
            raise ValueError("PDF documents are registered only as supplemental documents")
        return self


class SchemeEntry(CapstoneModel):
    """Routing aliases for a scheme. Aliases are names, never financial facts."""

    scheme_id: SafeToken
    display_name: Annotated[SafeText, Field(min_length=3, max_length=200)]
    aliases: Annotated[
        list[Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9 &\-]{1,60}$")]],
        Field(min_length=1),
    ]


class Blocker(CapstoneModel):
    blocker_id: SafeToken
    description: Annotated[SafeText, Field(min_length=10, max_length=500)]


class SourceRegistry(CapstoneModel):
    version: Annotated[int, Field(ge=1)]
    status: RegistryStatus
    corpus_disclosure: Annotated[SafeText, Field(max_length=1000)] = ""
    approved_hosts: list[ApprovedHost] = Field(default_factory=list)
    schemes: list[SchemeEntry] = Field(default_factory=list)
    sources: list[RegistrySource] = Field(default_factory=list)
    blockers: list[Blocker] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistency(self) -> SourceRegistry:
        if self.status is RegistryStatus.UNCONFIGURED and self.sources:
            raise ValueError("an unconfigured registry must not list sources")
        if self.status is RegistryStatus.CONFIGURED and not self.sources:
            raise ValueError("a configured registry must list at least one source")
        hosts = [h.hostname for h in self.approved_hosts]
        if len(hosts) != len(set(hosts)):
            raise ValueError("duplicate approved host")
        ids = [s.source_id for s in self.sources]
        urls = [s.official_url for s in self.sources]
        if len(ids) != len(set(ids)) or len(urls) != len(set(urls)):
            raise ValueError("duplicate source id or URL")
        for source in self.sources:
            try:
                check_url_against_hosts(source.official_url, self.approved_hosts)
            except SourceUrlNotApprovedError:
                raise ValueError("source URL is not on an approved host and path") from None
            if canonical_url(source.official_url) != source.official_url:
                raise ValueError("source URLs must be written in canonical form")
            if source.scheme_id is not None and source.scheme_id not in {
                s.scheme_id for s in self.schemes
            }:
                raise ValueError("source references an unknown scheme")
            if source.linked_from is not None:
                parent = next((s for s in self.sources if s.source_id == source.linked_from), None)
                if (parent is None or parent.category is not SourceCategory.SCHEME_PAGE
                        or parent.scheme_id != source.scheme_id
                        or parent.plan_type is not source.plan_type):
                    raise ValueError("a supplemental document must be linked from a registered "
                                     "scheme page of the same scheme and plan")
        scheme_ids = [s.scheme_id for s in self.schemes]
        if len(scheme_ids) != len(set(scheme_ids)):
            raise ValueError("duplicate scheme id")
        aliases = [a for s in self.schemes for a in s.aliases]
        if len(aliases) != len(set(aliases)):
            raise ValueError("an alias may name only one scheme")
        if self.is_configured and any(
            s.corpus_origin is CorpusOrigin.ASSIGNMENT_PROVIDED for s in self.sources
        ) and "assignment" not in self.corpus_disclosure.lower():
            raise ValueError("assignment-provided sources need an explicit corpus disclosure")
        return self

    # -------------------------------------------------------------- queries
    @property
    def is_configured(self) -> bool:
        return self.status is RegistryStatus.CONFIGURED

    def get(self, source_id: str) -> RegistrySource | None:
        return next((s for s in self.sources if s.source_id == source_id), None)

    def require(self, source_id: str) -> RegistrySource:
        source = self.get(source_id)
        if source is None:
            raise SourceUrlNotApprovedError(
                "The source is not in the official registry.", details={"reason_code": 8}
            )
        return source

    def scheme(self, scheme_id: str) -> SchemeEntry | None:
        return next((s for s in self.schemes if s.scheme_id == scheme_id), None)

    def sources_for_scheme(self, scheme_id: str) -> list[RegistrySource]:
        return [s for s in self.sources if s.scheme_id == scheme_id]

    def educational_sources(self) -> list[RegistrySource]:
        return [s for s in self.sources if s.scheme_id is None]

    def is_approved_url(self, url: str) -> bool:
        try:
            self.require_approved_url(url)
        except SourceUrlNotApprovedError:
            return False
        return True

    def require_approved_url(self, url: str) -> RegistrySource:
        canonical = check_url_against_hosts(url, self.approved_hosts)
        for source in self.sources:
            if canonical_url(source.official_url) == canonical:
                return source
        raise SourceUrlNotApprovedError(details={"reason_code": 7})

    def validate_redirect_chain(self, original: str, chain: Sequence[str]) -> RegistrySource:
        """Every hop must stay on the original host and the final URL must be an approved source."""
        source = self.require_approved_url(original)
        host = urlsplit(original).hostname
        for hop in chain:
            check_url_against_hosts(hop, self.approved_hosts)
            if urlsplit(hop).hostname != host:
                raise SourceUrlNotApprovedError(
                    "Cross-host redirects are not allowed for official sources."
                )
        if chain:
            final = self.require_approved_url(chain[-1])
            if final.source_id != source.source_id:
                raise SourceUrlNotApprovedError(
                    "Redirects must resolve to the same registered source.",
                    details={"reason_code": 9},
                )
            return final
        return source


def canonical_url(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path or "/"
    query = f"?{parts.query}" if parts.query else ""
    return f"https://{parts.hostname}{path}{query}"


def check_url_against_hosts(url: str, hosts: Sequence[ApprovedHost]) -> str:
    """Return the canonical URL if it is on an approved host and path, else raise."""

    def reject(code: int) -> SourceUrlNotApprovedError:
        return SourceUrlNotApprovedError(details={"reason_code": code})

    if not isinstance(url, str) or len(url) > 2048 or any(c.isspace() for c in url):
        raise reject(1)
    if "\\" in url or "@" in url.split("?", 1)[0]:
        raise reject(2)
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise reject(3) from None
    if parts.scheme != "https" or parts.username or parts.password or port not in (None, 443):
        raise reject(3)
    if parts.fragment:
        raise reject(4)
    raw_host = parts.netloc.rsplit("@", 1)[-1].split(":", 1)[0]
    host = parts.hostname or ""
    if not host or raw_host != host or host.endswith(".") or not host.isascii():
        raise reject(5)  # upper-case, trailing dot, or non-ASCII host spellings
    try:
        ipaddress.ip_address(host.strip("[]"))
        raise reject(5)
    except ValueError:
        pass
    approved = next((h for h in hosts if h.hostname == host), None)
    if approved is None:
        raise reject(6)
    decoded = unquote(parts.path)
    if (
        ".." in decoded.split("/")
        or "//" in parts.path
        or "%2f" in parts.path.lower()
        or "%5c" in parts.path.lower()
    ):
        raise reject(2)
    if not any(parts.path.startswith(prefix) for prefix in approved.path_prefixes):
        raise reject(6)
    return canonical_url(url)


def load_registry(path: Path) -> SourceRegistry:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        raise SourceRegistryError("The source registry file could not be read.") from None
    try:
        return SourceRegistry.model_validate(data)
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in e["loc"]) or "registry" for e in exc.errors()})
        raise SourceRegistryError(
            "The source registry is invalid: " + ", ".join(fields)[:300]
        ) from None


def default_registry_path() -> Path:
    return Path(__file__).resolve().parents[3] / "sources" / "registry.yaml"
