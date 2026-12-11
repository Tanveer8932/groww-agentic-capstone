"""Verbatim quote selection and verification (Phase 5).

Adapted from ``groww-review-agent/analysis/quotes.py`` (quotes are chosen and cut by code; a span
is whole sentences; one per top theme then round-robin; each review quoted once; fewer than three
fails closed; every quote re-verified). Differences: no TF-IDF representativeness (spans are
ranked by the theme's lexicon signal, then length, then review ID), and provenance is checked
against the stored *sanitized* text because no raw store exists here by design.

A quote must:

* come from an eligible review that is ``quote_eligible`` (never redacted) and a primary member of
  the quoted theme;
* be an exact substring ``text[start:end]`` of the stored privacy-safe text, whose SHA-256 still
  matches ``reviews.text_sha256``;
* contain no redaction placeholder, no detectable identifier, no URL, and no prompt-injection
  pattern (review text is untrusted data);
* be unchanged by the ingestion normaliser (so normalisation cannot have altered its wording);
* be :data:`QUOTE_MIN_WORDS`–:data:`QUOTE_MAX_WORDS` words, so it fits the 250-word pulse.

Known limitation (documented): ingestion stores only sanitized, whitespace-normalised text, so
provenance can be proven against the stored review, not against the original Play Store bytes.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from groww_capstone.feedback.ingestion import normalize_review_text
from groww_capstone.feedback.themes import AREA_BY_KEY, ClusteringResult, ThemeCluster
from groww_capstone.models.common import count_words, find_urls, sha256_text
from groww_capstone.models.domain import PULSE_QUOTES, ReviewRecord
from groww_capstone.privacy.detector import default_service
from groww_capstone.rag.scope import INJECTION

QUOTE_MIN_WORDS = 6
QUOTE_MAX_WORDS = 24
_PLACEHOLDER = re.compile(r"\[[A-Z_]{2,20}\]")
_SENTENCE_END = re.compile(r"[.!?]+[\"'’”)\]]*(?=\s)")


@dataclass(frozen=True)
class VerifiedQuote:
    review_id: str
    theme_id: str
    text: str
    start: int
    end: int
    review_text_sha256: str

    @property
    def partial(self) -> bool:
        return self.start > 0


_ABBREVIATIONS = frozenset({"e.g.", "i.e.", "eg.", "ie.", "etc.", "vs.", "rs.", "mr.", "mrs.",
                            "ms.", "dr.", "no.", "approx."})


def _is_abbreviation(text: str, end: int) -> bool:
    token = text[:end].rsplit(None, 1)[-1].lower().lstrip("(\"'")
    return token in _ABBREVIATIONS or (len(token) == 2 and token[0].isalpha())


def sentence_spans(text: str) -> list[tuple[int, int]]:
    spans, start = [], 0
    for m in _SENTENCE_END.finditer(text):
        if _is_abbreviation(text, m.end()):
            continue  # "e.g." / "Rs." do not end a sentence
        spans.append((start, m.end()))
        start = m.end()
        while start < len(text) and text[start].isspace():
            start += 1
    if start < len(text):
        spans.append((start, len(text)))
    return spans


def candidate_spans(text: str) -> list[tuple[int, int]]:
    if QUOTE_MIN_WORDS <= count_words(text) <= QUOTE_MAX_WORDS:
        return [(0, len(text))]
    sentences = sentence_spans(text)
    out = []
    for i, (s, _) in enumerate(sentences):
        for _, e in sentences[i:]:
            n = count_words(text[s:e])
            if n > QUOTE_MAX_WORDS:
                break
            if n >= QUOTE_MIN_WORDS:
                out.append((s, e))
    return out


def span_is_safe(span: str) -> bool:
    return not (
        _PLACEHOLDER.search(span) or find_urls(span) or INJECTION.search(span)
        or default_service.contains_sensitive(span) or normalize_review_text(span) != span
    )


def _signal(span: str, theme: ThemeCluster) -> int:
    area = AREA_BY_KEY.get(theme.key)
    if area is None:  # LLM-proposed theme: no lexicon; prefer spans of complete reviews
        return 0
    return sum(1 for _, rx in area.terms if rx.search(span))


def _candidates(theme: ThemeCluster, reviews: dict[str, ReviewRecord]
                ) -> list[tuple[tuple[int, int, int, str], VerifiedQuote]]:
    out = []
    for rid in theme.review_ids:
        r = reviews[rid]
        if not r.quote_eligible or r.was_redacted:
            continue
        for s, e in candidate_spans(r.text):
            span = r.text[s:e]
            if not span_is_safe(span):
                continue
            q = VerifiedQuote(rid, theme.theme_id, span, s, e, r.text_sha256)
            key = (-_signal(span, theme), int(s > 0), -count_words(span), rid)
            out.append((key, q))
    out.sort(key=lambda kv: kv[0])
    return out


def select_quotes(clustering: ClusteringResult, reviews: Sequence[ReviewRecord]
                  ) -> list[VerifiedQuote]:
    """Up to three quotes: one per top theme in rank order, then round-robin over the top themes.
    Returns fewer than three when not enough safe verbatim text exists (the caller then reports an
    incomplete pulse)."""
    by_id = {r.review_id: r for r in reviews}
    pools = [_candidates(t, by_id) for t in clustering.top]
    chosen: list[VerifiedQuote] = []
    used: set[str] = set()
    progress = True
    while len(chosen) < PULSE_QUOTES and progress:
        progress = False
        for pool in pools:  # rank order; each round takes the best unused span per theme
            if len(chosen) >= PULSE_QUOTES:
                break
            q = next((q for _, q in pool if q.review_id not in used), None)
            if q is not None:
                chosen.append(q)
                used.add(q.review_id)
                progress = True
    return chosen


def verify_quote(q: VerifiedQuote, review: ReviewRecord | None, clustering: ClusteringResult
                 ) -> list[str]:
    """Independent re-verification. Returns finding codes (empty = verified)."""
    if review is None:
        return ["quote_review_unknown"]
    codes = []
    if review.text[q.start:q.end] != q.text or q.text not in review.text:
        codes.append("quote_not_verbatim")
    if sha256_text(review.text.casefold()) != review.text_sha256 or \
            q.review_text_sha256 != review.text_sha256:
        codes.append("quote_source_hash_mismatch")
    if not review.quote_eligible or review.was_redacted:
        codes.append("quote_review_ineligible")
    theme = clustering.theme_of(review.review_id)
    if theme is None or theme.theme_id != q.theme_id:
        codes.append("quote_theme_mismatch")
    if not span_is_safe(q.text):
        codes.append("quote_unsafe")
    n = count_words(q.text)
    if n < QUOTE_MIN_WORDS or n > QUOTE_MAX_WORDS:
        codes.append("quote_length")
    return codes
