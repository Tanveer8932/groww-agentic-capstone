"""Secure fetcher for registered official HTML pages (Phase 3).

Controls (docs/security.md §12):

* Only a URL that is an exact registry entry is fetched; nothing found inside fetched content is
  ever followed.
* SSRF: the hostname is resolved and every address must be public (no private, loopback,
  link-local, multicast, reserved, or unspecified ranges). Residual risk: the HTTP client resolves
  the name again (DNS rebinding window); documented in docs/security.md.
* Redirects are never followed automatically. Each hop is validated against the registry and must
  stay on the same host and resolve to the same registered source (max 3 hops).
* ``robots.txt`` of the approved host is honoured (it is access policy, not knowledge, and never
  enters the pipeline). A fetch it disallows is not attempted.
* Timeouts, a streamed response-size cap, and a content-type allowlist (HTML only).
* Bounded *transient* retries (timeouts, connection errors, 5xx) with backoff. 4xx responses —
  including anti-bot ``403 Access Denied`` — are final: there is no user-agent spoofing, CAPTCHA
  solving, header tricks, or other bypass.
* A minimum interval between requests to the same host (polite rate limit).

The result carries metadata and raw bytes only; callers extract and sanitize before anything is
persisted. Raw bytes are never written to disk or logs.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import socket
import time
import urllib.robotparser
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpx

from groww_capstone.errors import SourceUrlNotApprovedError
from groww_capstone.knowledge.source_registry import RegistrySource, SourceRegistry
from groww_capstone.logging import log_event
from groww_capstone.models.enums import FetchStatus

_log = logging.getLogger(__name__)

USER_AGENT = "groww-agentic-capstone-source-check/0.3 (educational capstone; official pages only)"
ALLOWED_CONTENT_TYPES = ("text/html", "application/xhtml+xml")
#: Phase 4: accepted only for registry sources declared ``document_format: pdf`` (and the body must
#: start with the PDF magic bytes). HTML sources never accept PDFs and vice versa.
PDF_CONTENT_TYPES = ("application/pdf",)
MAX_REDIRECTS = 3
_TRANSIENT_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})

Resolver = Callable[[str], list[str]]


def system_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    return sorted({info[4][0] for info in infos})


def is_public_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
        or ip.is_reserved or ip.is_unspecified or not ip.is_global
    )


@dataclass(frozen=True)
class FetchResult:
    source_id: str
    status: FetchStatus
    http_status: int | None = None
    content_type: str | None = None
    body: bytes = field(default=b"", repr=False)
    raw_sha256: str | None = None
    attempts: int = 0
    reason_code: str | None = None

    @property
    def ok(self) -> bool:
        return self.status is FetchStatus.FETCHED

    def __repr__(self) -> str:  # never echo the body
        return (f"FetchResult(source_id={self.source_id!r}, status={self.status}, "
                f"http_status={self.http_status}, bytes={len(self.body)})")


class _TooLarge(Exception):
    pass


class SourceFetcher:
    def __init__(
        self,
        registry: SourceRegistry,
        *,
        timeout_seconds: float = 15.0,
        max_bytes: int = 3_000_000,
        max_attempts: int = 2,
        min_interval_seconds: float = 2.0,
        transport: httpx.BaseTransport | None = None,
        resolver: Resolver = system_resolver,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        respect_robots: bool = True,
    ) -> None:
        self._registry = registry
        self._max_bytes = max_bytes
        self._max_attempts = max_attempts
        self._min_interval = min_interval_seconds
        self._resolver = resolver
        self._sleep = sleep
        self._clock = clock
        self._respect_robots = respect_robots
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout_seconds, connect=min(5.0, timeout_seconds)),
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
            transport=transport,
            trust_env=False,  # no proxy or netrc from the environment
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> SourceFetcher:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # ------------------------------------------------------------------ helpers
    def _host_is_public(self, host: str) -> bool:
        try:
            addresses = self._resolver(host)
        except OSError:
            return False
        return bool(addresses) and all(is_public_address(a) for a in addresses)

    def _throttle(self, host: str) -> None:
        last = self._last_request.get(host)
        if last is not None:
            wait = self._min_interval - (self._clock() - last)
            if wait > 0:
                self._sleep(wait)
        self._last_request[host] = self._clock()

    def _robots_allows(self, url: str) -> bool:
        if not self._respect_robots:
            return True
        host = urlsplit(url).hostname or ""
        if host not in self._robots:
            parser: urllib.robotparser.RobotFileParser | None = urllib.robotparser.RobotFileParser()
            try:
                self._throttle(host)
                resp = self._client.get(f"https://{host}/robots.txt")
                if resp.status_code == 200 and len(resp.content) <= 512_000:
                    parser.parse(resp.text.splitlines())
                elif resp.status_code in (401, 403):
                    parser = None  # robots itself denied: treat as disallow-all
                else:
                    parser.parse([])  # 404 etc.: no restrictions published
            except httpx.HTTPError:
                parser.parse([])
            self._robots[host] = parser
        parser = self._robots[host]
        if parser is None:
            return False
        return parser.can_fetch(USER_AGENT, url)

    def _get_once(self, url: str) -> tuple[int, str | None, bytes, str | None]:
        """One request; returns (status, content_type, body, location). Body is size-capped."""
        host = urlsplit(url).hostname or ""
        self._throttle(host)
        with self._client.stream("GET", url) as resp:
            declared = resp.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > self._max_bytes:
                raise _TooLarge
            chunks: list[bytes] = []
            total = 0
            for chunk in resp.iter_bytes():
                total += len(chunk)
                if total > self._max_bytes:
                    raise _TooLarge
                chunks.append(chunk)
            return (resp.status_code, resp.headers.get("content-type"), b"".join(chunks),
                    resp.headers.get("location"))

    # ------------------------------------------------------------------ public
    def fetch(self, source: RegistrySource) -> FetchResult:
        sid = source.source_id

        def done(status: FetchStatus, **kw: object) -> FetchResult:
            result = FetchResult(sid, status, **kw)  # type: ignore[arg-type]
            log_event(_log, "source.fetch", source_id=sid, status=status.value,
                      reason=result.reason_code or "none", attempt=result.attempts)
            return result

        try:
            source = self._registry.require_approved_url(source.official_url)
        except SourceUrlNotApprovedError:
            return done(FetchStatus.REDIRECT_REJECTED, reason_code="not_registered")
        if source.source_id != sid:
            return done(FetchStatus.REDIRECT_REJECTED, reason_code="registry_mismatch")

        url = source.official_url
        host = urlsplit(url).hostname or ""
        if not self._host_is_public(host):
            return done(FetchStatus.SSRF_BLOCKED, reason_code="non_public_address")
        if not self._robots_allows(url):
            return done(FetchStatus.ROBOTS_DISALLOWED, reason_code="robots_txt")

        attempts = 0
        chain: list[str] = []
        current = url
        while True:
            attempts += 1
            try:
                status, ctype, body, location = self._get_once(current)
            except _TooLarge:
                return done(FetchStatus.TOO_LARGE, attempts=attempts, reason_code="max_bytes")
            except (httpx.TimeoutException, httpx.TransportError):
                if attempts < self._max_attempts:
                    self._sleep(min(2.0 * attempts, 8.0))
                    continue
                return done(FetchStatus.NETWORK_ERROR, attempts=attempts, reason_code="transport")

            if status in (301, 302, 303, 307, 308):
                if not location or len(chain) >= MAX_REDIRECTS:
                    return done(FetchStatus.REDIRECT_REJECTED, http_status=status,
                                attempts=attempts, reason_code="redirect_limit")
                target = urljoin(current, location)
                try:
                    self._registry.validate_redirect_chain(url, [*chain, target])
                except SourceUrlNotApprovedError:
                    return done(FetchStatus.REDIRECT_REJECTED, http_status=status,
                                attempts=attempts, reason_code="redirect_unapproved")
                chain.append(target)
                current = target
                continue
            if status in _TRANSIENT_STATUS and attempts < self._max_attempts:
                self._sleep(min(2.0 * attempts, 8.0))
                continue
            if status in (401, 403):
                return done(FetchStatus.ACCESS_DENIED, http_status=status, attempts=attempts,
                            reason_code=f"http_{status}")
            if status != 200:
                return done(FetchStatus.HTTP_ERROR, http_status=status, attempts=attempts,
                            reason_code=f"http_{status}")
            mime = (ctype or "").split(";", 1)[0].strip().lower()
            allowed = (PDF_CONTENT_TYPES if source.extraction.document_format == "pdf"
                       else ALLOWED_CONTENT_TYPES)
            if mime not in allowed or (allowed is PDF_CONTENT_TYPES
                                       and not body.startswith(b"%PDF-")):
                return done(FetchStatus.INVALID_CONTENT_TYPE, http_status=status,
                            attempts=attempts, reason_code="content_type")
            return done(
                FetchStatus.FETCHED, http_status=status, content_type=mime, body=body,
                raw_sha256=hashlib.sha256(body).hexdigest(), attempts=attempts,
            )
