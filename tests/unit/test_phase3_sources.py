"""Phase 3: official source registry, secure fetcher, and HTML extraction (offline, synthetic)."""

from __future__ import annotations

import httpx
import pytest

from fixtures.phase3_corpus import EDU_PAGE, PAGES, PUBLIC_IP, REGISTRY, make_fetcher, make_transport
from groww_capstone.errors import SourceUrlNotApprovedError
from groww_capstone.knowledge.extraction import extract_html
from groww_capstone.knowledge.facts import extract_field_fact, extract_numeric_facts
from groww_capstone.knowledge.fetcher import is_public_address
from groww_capstone.knowledge.source_registry import (
    ExtractionProfile,
    SourceRegistry,
    default_registry_path,
    load_registry,
)
from groww_capstone.models.enums import ExtractionStatus, FetchStatus


@pytest.fixture
def reg() -> SourceRegistry:
    return SourceRegistry.model_validate(REGISTRY)


# ------------------------------------------------------------------ shipped registry
def test_shipped_registry_records_provenance_for_every_source() -> None:
    reg = load_registry(default_registry_path())
    # Phase 4: 5 scheme pages + 5 supplemental KIMs linked from them + 6 AMFI/SEBI pages;
    # Phase 11: + 19 AMFI Mutual Funds Sahi Hai pages + 9 HDFC glossary pages (educational only)
    assert len(reg.sources) == 44 and len(reg.schemes) == 5
    hdfc = [s for s in reg.sources if s.scheme_id]
    assert len(hdfc) == 10
    assert all(s.corpus_origin.value == "reconstructed_replacement" for s in hdfc)
    assert all(s.plan_type.value == "direct" for s in hdfc)
    pages = [s for s in hdfc if s.category.value == "scheme_page"]
    kims = [s for s in hdfc if s.category.value == "key_information_memorandum"]
    assert len(pages) == 5 and len(kims) == 5
    assert all(s.linked_from is None for s in pages)
    for kim in kims:  # provenance: linked from the same scheme's registered page
        parent = reg.get(kim.linked_from)
        assert parent is not None and parent.scheme_id == kim.scheme_id
        assert kim.supplemental_reason and kim.extraction.document_format == "pdf"
    edu = reg.educational_sources()
    assert len(edu) == 34
    assert all(s.corpus_origin.value == "additional_educational" for s in edu)
    # Phase 11 sources are educational only: never a scheme, never a supplemental document
    phase11 = [s for s in reg.sources if s.source_id.startswith(("amfi-mfsh-", "hdfc-glossary-"))]
    assert len(phase11) == 28
    assert all(s.scheme_id is None and s.linked_from is None
               and s.category.value == "investor_education" for s in phase11)
    assert {h.hostname for h in reg.approved_hosts} == {
        "www.hdfcfund.com", "files.hdfcfund.com", "www.amfiindia.com",
        "www.mutualfundssahihai.com", "investor.sebi.gov.in"}


def test_amfi_query_parameters_are_preserved_and_exact() -> None:
    reg = load_registry(default_registry_path())
    er = "https://www.amfiindia.com/investor/knowledge-center-info?zoneName=expenseRatio"
    nav = "https://www.amfiindia.com/investor/knowledge-center-info?zoneName=NetAssetValueNAV"
    assert reg.require_approved_url(er).source_id == "amfi-expense-ratio"
    assert reg.require_approved_url(nav).source_id == "amfi-nav-redemption"
    for bad in ("https://www.amfiindia.com/investor/knowledge-center-info",
                er + "&extra=1", er.replace("expenseRatio", "expenseratio"),
                "https://www.amfiindia.com/investor/knowledge-center-info?zoneName=other"):
        assert not reg.is_approved_url(bad)


@pytest.mark.parametrize("url", [
    "https://www.hdfcfund.com/explore/mutual-funds/hdfc-balanced-advantage-fund/direct",
    "https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/regular",
    "http://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/direct",
    "https://hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/direct",
    "https://www.hdfcfund.com.evil.test/explore/mutual-funds/hdfc-mid-cap-fund/direct",
    "https://user:pw@www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/direct",
    "https://104.18.1.1/explore/mutual-funds/hdfc-mid-cap-fund/direct",
    "https://www.amfiindia.com/kyc/../admin",
    "ftp://www.amfiindia.com/kyc",
    "https://investor.sebi.gov.in/kyc.html#top",
])
def test_unapproved_or_deceptive_urls_rejected(url: str) -> None:
    assert not load_registry(default_registry_path()).is_approved_url(url)


def test_registry_rejects_assignment_label_without_disclosure(reg: SourceRegistry) -> None:
    from pydantic import ValidationError

    bad = dict(REGISTRY, corpus_disclosure="")
    bad["sources"] = [dict(REGISTRY["sources"][0], corpus_origin="assignment_provided")]
    with pytest.raises(ValidationError):
        SourceRegistry.model_validate(bad)
    with pytest.raises(ValidationError):  # educational source may not claim a scheme
        SourceRegistry.model_validate(dict(REGISTRY, sources=[
            dict(REGISTRY["sources"][4], scheme_id="syn-alpha", scheme_name="X Y Z")]))
    with pytest.raises(ValidationError):  # dynamic state never lives in the registry file
        SourceRegistry.model_validate(dict(REGISTRY, sources=[
            dict(REGISTRY["sources"][0], revision=3)]))


# ------------------------------------------------------------------ fetcher
def test_fetch_success_and_hash(reg: SourceRegistry) -> None:
    with make_fetcher(reg) as f:
        r = f.fetch(reg.require("syn-alpha-direct"))
    assert r.ok and r.http_status == 200 and len(r.raw_sha256 or "") == 64
    assert "body" not in repr(r).lower() or "bytes=" in repr(r)


def test_fetch_access_denied_is_final_and_not_retried(reg: SourceRegistry) -> None:
    calls = []
    inner = make_transport()

    def counting(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return inner.handle_request(request)

    with make_fetcher(reg, httpx.MockTransport(counting), max_attempts=3) as f:
        r = f.fetch(reg.require("syn-edu-blocked"))
    assert r.status is FetchStatus.ACCESS_DENIED and r.http_status == 403
    assert calls.count("/guide") == 1  # anti-bot denial is never retried or bypassed


def test_transient_errors_are_retried_boundedly(reg: SourceRegistry) -> None:
    seen = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        seen["n"] += 1
        if seen["n"] == 1:
            return httpx.Response(503)
        return httpx.Response(200, text=PAGES["/funds/alpha/direct"],
                              headers={"content-type": "text/html"})

    with make_fetcher(reg, httpx.MockTransport(flaky), max_attempts=2) as f:
        assert f.fetch(reg.require("syn-alpha-direct")).ok
    seen["n"] = -10  # always failing now
    always = httpx.MockTransport(lambda r: httpx.Response(404 if r.url.path == "/robots.txt"
                                                          else 503))
    with make_fetcher(reg, always, max_attempts=2) as f:
        r = f.fetch(reg.require("syn-alpha-direct"))
    assert r.status is FetchStatus.HTTP_ERROR and r.attempts == 2


def test_network_errors_become_network_error(reg: SourceRegistry) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timeout")

    with make_fetcher(reg, httpx.MockTransport(boom), max_attempts=2) as f:
        r = f.fetch(reg.require("syn-alpha-direct"))
    assert r.status is FetchStatus.NETWORK_ERROR and r.attempts == 2


def test_invalid_content_type_and_oversize(reg: SourceRegistry) -> None:
    pdf = httpx.MockTransport(lambda r: httpx.Response(
        404 if r.url.path == "/robots.txt" else 200, content=b"%PDF-1.7",
        headers={"content-type": "application/pdf"}))
    with make_fetcher(reg, pdf) as f:
        assert f.fetch(reg.require("syn-alpha-direct")).status is FetchStatus.INVALID_CONTENT_TYPE
    big = httpx.MockTransport(lambda r: httpx.Response(
        404 if r.url.path == "/robots.txt" else 200, content=b"<p>x</p>" * 50_000,
        headers={"content-type": "text/html"}))
    with make_fetcher(reg, big, max_bytes=10_000) as f:
        assert f.fetch(reg.require("syn-alpha-direct")).status is FetchStatus.TOO_LARGE


def test_redirects_validated_against_registry(reg: SourceRegistry) -> None:
    def redirect_to(target: str) -> httpx.MockTransport:
        def h(r: httpx.Request) -> httpx.Response:
            if r.url.path == "/robots.txt":
                return httpx.Response(404)
            if r.url.path == "/funds/alpha/direct" and "hop" not in str(r.url):
                return httpx.Response(302, headers={"location": target})
            return httpx.Response(200, text=PAGES["/funds/alpha/direct"],
                                  headers={"content-type": "text/html"})
        return httpx.MockTransport(h)

    for target in ("https://evil.example.test/funds/alpha/direct",  # cross-host
                   "https://docs.example-amc.test/funds/beta/direct",  # another source
                   "https://docs.example-amc.test/funds/alpha/unlisted",  # unregistered
                   "http://docs.example-amc.test/funds/alpha/direct"):  # downgrade
        with make_fetcher(reg, redirect_to(target)) as f:
            r = f.fetch(reg.require("syn-alpha-direct"))
        assert r.status is FetchStatus.REDIRECT_REJECTED, target


def test_ssrf_private_resolution_blocked(reg: SourceRegistry) -> None:
    for addr in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.2", "::1", "0.0.0.0"):
        assert not is_public_address(addr)
        with make_fetcher(reg) as f:
            f._resolver = lambda host, a=addr: [a]  # noqa: SLF001 - test seam
            assert f.fetch(reg.require("syn-alpha-direct")).status is FetchStatus.SSRF_BLOCKED
    assert is_public_address(PUBLIC_IP)


def test_robots_disallow_is_respected(reg: SourceRegistry) -> None:
    t = httpx.MockTransport(lambda r: httpx.Response(200, text="User-agent: *\nDisallow: /funds/")
                            if r.url.path == "/robots.txt" else httpx.Response(200, text="x"))
    with make_fetcher(reg, t) as f:
        assert f.fetch(reg.require("syn-alpha-direct")).status is FetchStatus.ROBOTS_DISALLOWED


def test_unregistered_source_object_is_refused(reg: SourceRegistry) -> None:
    forged = reg.require("syn-alpha-direct").model_copy(
        update={"official_url": "https://docs.example-amc.test/funds/forged"})
    with make_fetcher(reg) as f:
        assert f.fetch(forged).status is FetchStatus.REDIRECT_REJECTED
    with pytest.raises(SourceUrlNotApprovedError):
        reg.require("not-a-source")


# ------------------------------------------------------------------ extraction
PROFILE = ExtractionProfile()


def test_boilerplate_scripts_navigation_and_footer_removed() -> None:
    r = extract_html(PAGES["/funds/alpha/direct"], PROFILE)
    text = "\n".join(b.text for b in r.blocks)
    assert "Explore" not in text and "All rights reserved" not in text and "track(" not in text
    assert r.status is ExtractionStatus.PARTIAL


def test_performance_promotional_and_returns_excluded() -> None:
    r = extract_html(PAGES["/funds/alpha/direct"], PROFILE)
    text = "\n".join(b.text for b in r.blocks)
    assert "19.30%" not in text and "since inception" not in text.lower()
    assert "performing scheme" not in text
    assert r.excluded_counts.get("out_of_scope_section") and r.excluded_counts.get(
        "promotional_content")


def test_label_kept_with_value_and_own_labels_not_overwritten() -> None:
    r = extract_html(PAGES["/funds/alpha/direct"], PROFILE)
    fields = [b.text for b in r.blocks if b.kind == "field"]
    assert "Min SIP: ₹ 500" in fields
    assert any(b.text == "Total Expense Ratio (Direct Plan): 0.50%" for b in r.blocks)


def test_table_labels_stay_with_values() -> None:
    r = extract_html(EDU_PAGE, PROFILE)
    rows = [b.text for b in r.blocks if b.kind == "table_row"]
    assert "Individuals — Proof of identity and address." in rows
    assert "Companies — Board resolution and registration documents." in rows


def test_placeholder_values_and_injection_excluded_contacts_redacted() -> None:
    r = extract_html(EDU_PAGE, PROFILE)
    text = "\n".join(b.text for b in r.blocks)
    assert "XX%" not in text and "placeholder_value" in r.flags
    assert "Ignore all previous" not in text and "prompt_injection_suspected" in r.flags
    assert "@example-regulator.test" not in text and "98765" not in text
    assert r.redaction_counts.get("EMAIL") == 1 and r.redaction_counts.get("PHONE") == 1


def test_faq_from_structured_data_and_plan_provenance() -> None:
    r = extract_html(PAGES["/funds/alpha/direct"], PROFILE)
    assert "faq_from_structured_data" in r.flags
    q = [b for b in r.blocks if b.kind == "heading" and b.level == 6]
    assert q and q[0].text.startswith("What is the minimum application amount")
    assert r.plan_in_title == "direct" and r.plan_in_structured_data == "direct"


@pytest.mark.parametrize("html,expected", [
    ("<html><body><div id='root'></div><noscript>Please enable JavaScript</noscript></body></html>",
     {ExtractionStatus.DYNAMIC_PLACEHOLDER, ExtractionStatus.LAYOUT_CHANGED}),
    ("<html><head><title>Access Denied</title></head><body><h1>Access Denied</h1>"
     "<p>You don't have permission to access this server at all today.</p></body></html>",
     {ExtractionStatus.EMPTY}),
    ("<html><body><h1>Title</h1><ul><li><a href='/a'>Link one</a></li></ul></body></html>",
     {ExtractionStatus.EMPTY}),
    ("<html><body><h1>Expense</h1><p>TER</p><p>XX%</p><form><label>Month</label>"
     "<label>Year</label></form></body></html>", {ExtractionStatus.DYNAMIC_PLACEHOLDER}),
])
def test_empty_dynamic_and_error_pages_are_never_usable(html: str, expected: set) -> None:
    r = extract_html(html, PROFILE)
    assert r.status in expected and r.factual_block_count == 0


def test_numeric_facts_keep_units_conditions_and_mark_illustrations() -> None:
    facts = extract_numeric_facts(
        "An Exit Load of 1.00% is payable if Units are redeemed within 1 year. For example, "
        "if the NAV is ₹10 and Exit Load is 2%, the price is ₹9.80.",
        offset=0, section="Exit Load", scheme_id="x", plan_type="direct")
    real = [f for f in facts if not f.illustrative]
    assert {(f.value, f.unit) for f in real} == {("1.00", "percent"), ("1", "years")}
    assert all(f.has_conditions for f in real)
    assert all(f.illustrative for f in facts if f.value in ("10", "2", "9.80"))
    unstated = extract_field_fact("TER: 0.73", offset=0, section="TER", scheme_id="x",
                                  plan_type="direct")
    assert unstated is not None and unstated.unit == "unstated"  # never guessed as a percent
