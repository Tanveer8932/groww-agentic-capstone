"""Phase 4: bounded PDF extraction for supplemental scheme documents (SYNTHETIC PDFs, offline)."""

from __future__ import annotations

import copy
from pathlib import Path

import httpx
import pytest
from fixtures.pdfs import FILLER, KIM_PAGES, make_pdf
from fixtures.phase3_corpus import AMC, PAGES, REGISTRY, make_fetcher
from fixtures.phase4 import ask

from groww_capstone.compliance.reviewer import ReviewContext, ReviewInput, review
from groww_capstone.investor.graph import InvestorContext
from groww_capstone.investor.orchestrator import orchestrate
from groww_capstone.knowledge.embeddings import HashingEmbedder
from groww_capstone.knowledge.index import build_index, load_index
from groww_capstone.knowledge.ingestion import ingest_all
from groww_capstone.knowledge.pdf_extraction import extract_pdf
from groww_capstone.knowledge.retrieval import HybridRetriever
from groww_capstone.knowledge.snapshots import SnapshotStore
from groww_capstone.knowledge.source_registry import ExtractionProfile, SourceRegistry
from groww_capstone.models.enums import ExtractionStatus, FetchStatus, PlanType, ReviewerVerdict
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.rag.graph import RagContext
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import utc_now

PROFILE = ExtractionProfile.model_validate({
    "document_format": "pdf", "pdf_max_pages": 5,
    "pdf_sections": [{"anchor": "Actual expenses", "label": "Recurring Expenses",
                      "stop": ["Direct Plan under the Scheme"], "max_lines": 8}]})
KIM_PATH = "/funds/beta/kim.pdf"
BETA_KIM = [
    ["SYNTHETIC KEY INFORMATION MEMORANDUM", "Synthetic Beta Fund", *FILLER],
    [line.replace("1.20%", "1.30%").replace("0.50%", "0.65%") for line in KIM_PAGES[1]],
]


# ------------------------------------------------------------------ extractor
def test_only_the_declared_section_is_extracted_with_page_and_plan_rules() -> None:
    res = extract_pdf(make_pdf(KIM_PAGES), PROFILE, plan_type=PlanType.DIRECT)
    assert res.status is ExtractionStatus.PARTIAL  # the Regular Plan line was excluded
    assert [b.text for b in res.blocks] == [
        "Actual expenses (inclusive of GST on Management fees and additional TER) for the "
        "previous financial year ended March 31, 2026 (Audited): Direct Plan: 0.50% p.a."]
    assert res.blocks[0].kind == "field"
    assert res.blocks[0].section_path == ("Recurring Expenses (page 2)",)
    assert "other_plan_statement" in res.flags
    text = " ".join(b.text for b in res.blocks)
    assert "Regular Plan" not in text and "19.30" not in text and "lower expense" not in text


@pytest.mark.parametrize("body,flag", [
    (b"<html>not a pdf</html>", "not_a_pdf"),
    (b"%PDF-1.4 garbage that is not a document", "pdf_parse_error"),
    (make_pdf([[]] * 6), "pdf_too_many_pages"),
    (make_pdf([["x"]]), "pdf_no_text_layer"),
])
def test_unusable_pdfs_are_rejected_not_guessed(body: bytes, flag: str) -> None:
    res = extract_pdf(body, PROFILE, plan_type=PlanType.DIRECT)
    assert res.status is ExtractionStatus.EMPTY and flag in res.flags and res.blocks == []


def test_missing_section_is_a_layout_change() -> None:
    res = extract_pdf(make_pdf([FILLER, FILLER]), PROFILE, plan_type=PlanType.DIRECT)
    assert res.status is ExtractionStatus.LAYOUT_CHANGED and res.blocks == []


# ------------------------------------------------------------------ registry rules
def _registry_with_kim(**over: object) -> dict:
    reg = copy.deepcopy(REGISTRY)
    entry = {
        "source_id": "syn-beta-kim", "title": "Synthetic Beta Fund - KIM",
        "publisher": "Synthetic AMC", "official_url": f"https://{AMC}{KIM_PATH}",
        "category": "key_information_memorandum", "scheme_id": "syn-beta",
        "scheme_name": "Synthetic Beta Fund", "plan_type": "direct",
        "corpus_origin": "reconstructed_replacement", "linked_from": "syn-beta-direct",
        "supplemental_reason": "States the expense ratio with a unit and period.",
        "extraction": PROFILE.model_dump(),
    }
    entry.update(over)
    reg["sources"] = [*reg["sources"], entry]
    return reg


def test_registry_requires_provenance_for_supplemental_documents() -> None:
    SourceRegistry.model_validate(_registry_with_kim())
    with pytest.raises(ValueError):  # PDF without a linking scheme page
        SourceRegistry.model_validate(_registry_with_kim(linked_from=None, supplemental_reason=""))
    with pytest.raises(ValueError):  # linked from another scheme's page
        SourceRegistry.model_validate(_registry_with_kim(linked_from="syn-alpha-direct"))
    with pytest.raises(ValueError):  # PDF sections on an HTML source
        ExtractionProfile.model_validate({"pdf_sections": PROFILE.model_dump()["pdf_sections"]})


# ------------------------------------------------------------------ fetcher + ingestion
def _transport(pdf: bytes, *, pdf_type: str = "application/pdf", robots: int = 404):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(robots, text="<Error>AccessDenied</Error>")
        if path == KIM_PATH:
            return httpx.Response(200, content=pdf, headers={"content-type": pdf_type})
        if path in PAGES:
            return httpx.Response(200, text=PAGES[path],
                                  headers={"content-type": "text/html; charset=utf-8"})
        if request.url.query == b"topic=blocked":
            return httpx.Response(403, text="denied")
        return httpx.Response(404, text="nf")
    return httpx.MockTransport(handler)


def test_content_type_rules_per_document_format() -> None:
    reg = SourceRegistry.model_validate(_registry_with_kim())
    kim, page = reg.get("syn-beta-kim"), reg.get("syn-beta-direct")
    with make_fetcher(reg, _transport(make_pdf(BETA_KIM))) as f:
        assert f.fetch(kim).status is FetchStatus.FETCHED
    with make_fetcher(reg, _transport(make_pdf(BETA_KIM), pdf_type="text/html")) as f:
        assert f.fetch(kim).status is FetchStatus.INVALID_CONTENT_TYPE  # HTML is not a PDF
    with make_fetcher(reg, _transport(b"<html>fake</html>")) as f:
        assert f.fetch(kim).status is FetchStatus.INVALID_CONTENT_TYPE  # magic bytes checked
    with make_fetcher(reg, _transport(make_pdf(BETA_KIM))) as f:
        assert f.fetch(page).status is FetchStatus.FETCHED  # the HTML page is unaffected


def test_robots_403_blocks_ingestion_without_bypass() -> None:
    """The real KIM host answers robots.txt with 403; the fetcher treats that as disallow-all."""
    reg = SourceRegistry.model_validate(_registry_with_kim())
    with make_fetcher(reg, _transport(make_pdf(BETA_KIM), robots=403)) as f:
        r = f.fetch(reg.get("syn-beta-kim"))
    assert r.status is FetchStatus.ROBOTS_DISALLOWED and r.body == b""


def test_supplemental_kim_answers_a_ter_question_the_page_cannot(tmp_path: Path,
                                                                  storage: Storage) -> None:
    reg = SourceRegistry.model_validate(_registry_with_kim())
    store = SnapshotStore(tmp_path / "snapshots")
    with make_fetcher(reg, _transport(make_pdf(BETA_KIM))) as fetcher:
        outcomes = {o.source_id: o for o in ingest_all(reg, fetcher=fetcher, storage=storage,
                                                       store=store)}
    assert outcomes["syn-beta-kim"].verification_status.value == "verified"
    row = storage.db.query("SELECT linked_from_source_id, category FROM sources"
                           " WHERE source_id = 'syn-beta-kim'")[0]
    assert row["linked_from_source_id"] == "syn-beta-direct"  # provenance persisted
    emb = HashingEmbedder()
    build_index(tmp_path / "index", registry=reg, storage=storage, store=store, embedder=emb)
    index = load_index(tmp_path / "index", registry=reg)
    kim_chunks = [c for c in index.chunks if c.source_id == "syn-beta-kim"]
    assert len(kim_chunks) == 1 and "expense_ratio" in kim_chunks[0].topics
    assert kim_chunks[0].plan_label_source == "content"
    assert kim_chunks[0].section == "Recurring Expenses (page 2)"

    rag = RagContext(registry=reg, index=index, retriever=HybridRetriever(index, emb),
                     min_score=0.0, max_retries=2)
    run = ask(InvestorContext(rag=rag),
              "What is the expense ratio of Synthetic Beta Fund Direct Plan?")
    t = run.terminal
    assert t.kind == "factual", getattr(t, "reason_code", None)
    assert t.citation.source_id == "syn-beta-kim" and "0.65% p.a." in t.body
    assert "financial year ended March 31, 2026" in t.body  # the period stays attached
    assert run.final_review.verdict is ReviewerVerdict.PASS

    # the reviewer rejects the same value without its period qualifier
    q = "What is the expense ratio of Synthetic Beta Fund Direct Plan?"
    stripped = t.model_copy(update={"body": "For Synthetic Beta Fund (Direct Plan): the Direct "
                                            "Plan expense ratio is 0.65% p.a."})
    r = review(ReviewInput(question=q, decision=orchestrate(guard_investor_question(q), reg,
                                                            knowledge_available=True),
                           candidate=stripped, evidence_chunk_ids=run.evidence_chunk_ids,
                           searched_source_ids=run.searched_source_ids),
               ReviewContext(registry=reg, source_meta=rag.source_meta, chunk=index.by_id,
                             now=utc_now()))
    assert "omitted_period_qualifier" in r.blocking_codes
