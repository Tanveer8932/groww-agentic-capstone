"""Semantic question-frequency analysis (Phase 6, direction A: investor questions → weekly pulse).

Input: the *eligible* investor-question occurrences of one Asia/Kolkata ISO week, as persisted by
the Phase 4 queue (sanitized text + the orchestrator's topic, facet, scheme and plan). Output: groups
of occurrences that seek **substantially the same factual answer**, with distinct-occurrence
counts and the five-occurrence trigger.

Algorithm (deterministic; embedding similarity is never used alone):

1. **Exact partition** — occurrences are partitioned by ``(topic, facet, scheme or general, plan or
   unspecified)``. Two questions about different schemes, plans, topics or facets (exit load vs
   expense ratio, minimum SIP vs minimum lump sum, a general definition vs a scheme-specific value,
   Direct vs Regular) can never share a group, however similar their wording.
2. **Lexical normalisation** — scheme names and plan words are masked, text is casefolded and
   reduced to letters/digits. Identical normalised text is an exact match (similarity 1.0).
3. **Semantic check** — within a partition, sanitized texts (masked) are embedded with the existing
   FastEmbed BGE model (``BAAI/bge-small-en-v1.5``; no new vector store, embeddings are never
   persisted). Grouping is **complete-linkage**: an occurrence joins a group only if its cosine
   similarity to *every* member is ≥ the calibrated threshold (stricter for the topic-less
   ``general`` partition). Ambiguous intent therefore splits rather than merges (conservative).
4. **Counting** — a group's count is the number of *distinct opaque occurrence IDs*. Privacy-rejected
   input, duplicate submissions and queue retries never created occurrences (Phase 4); advice,
   account-specific, prompt-injection, out-of-scope and unsupported-topic questions are excluded by
   the scope filter; synthetic fixtures are excluded unless a labelled demonstration asks for them.
5. **Trigger** — ``count >= 5`` (:data:`FREQUENCY_THRESHOLD`). Ranking: count ↓, then the earliest
   occurrence, then group ID (deterministic).

Identifiers: the group ID is derived from the week, the partition key and the earliest member's
opaque occurrence ID (never from text or personal identifiers), so it stays stable when later
occurrences join. The analysis fingerprint hashes the eligible occurrence set (opaque IDs, text
hashes, metadata), the grouping version and the synthetic flag.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np

from groww_capstone.models.common import stable_id
from groww_capstone.privacy.detector import default_service
from groww_capstone.rag.scope import INJECTION
from groww_capstone.storage.question_frequency import QuestionOccurrence

FREQUENCY_THRESHOLD = 5
GROUPING_VERSION = "qfreq-1"
METHOD = "partition+bge_complete_linkage"
#: Calibrated on eval/datasets/question_pairs_v1.yaml with BGE (see docs/question-frequency-analysis.md).
BGE_SIMILARITY_THRESHOLD = 0.85
#: The topic-less ``general`` partition has no topic/facet constraint, so it needs more agreement.
GENERAL_PARTITION_THRESHOLD = 0.90

_PLAN_WORDS = re.compile(r"(?i)\b(?:direct|regular)(?:\s+plan)?\b|\bplan\b|\bgrowth\b|\boption\b")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


class TextEmbedder(Protocol):
    name: str

    def embed_passages(self, texts: Sequence[str]) -> np.ndarray: ...


# ------------------------------------------------------------------ labels (code-owned)
FACET_LABELS: dict[str, str] = {
    "exit_load": "Exit load", "exit_load.period": "Exit-load period",
    "expense_ratio": "Expense ratio", "minimum_investment": "Minimum investment",
    "minimum_investment.sip": "Minimum SIP amount",
    "minimum_investment.lumpsum": "Minimum lump-sum amount", "lock_in": "Lock-in period",
    "kyc": "KYC process", "kyc.documents": "KYC documents", "redemption": "Redemption process",
    "nav": "NAV", "fee_definition": "Fees and charges", "scheme_category": "Scheme category",
    "plan_identity": "Direct vs Regular plan meaning", "scheme_restriction": "Scheme restrictions",
    "scheme_identity": "Scheme details", "general": "General mutual fund question",
}


def display_label(topic: str, facet: str, scheme_name: str | None, plan_type: str | None) -> str:
    base = FACET_LABELS.get(facet) or FACET_LABELS.get(topic) or topic.replace("_", " ").title()
    if scheme_name:
        plan = f", {plan_type.title()} Plan" if plan_type else ", plan not specified"
        return f"{base} ({scheme_name}{plan})"
    return f"{base} (general)"


# ------------------------------------------------------------------ data
@dataclass
class QuestionGroup:
    group_id: str
    iso_week: str
    partition: tuple[str, str, str, str]
    occurrences: list[QuestionOccurrence]
    representative_question: str = ""
    display_label: str = ""
    rank: int = 0
    confidence: dict[str, Any] = field(default_factory=dict)
    method: str = METHOD

    @property
    def topic(self) -> str:
        return self.partition[0]

    @property
    def facet(self) -> str:
        return self.partition[1]

    @property
    def scheme_id(self) -> str | None:
        return None if self.partition[2] == "general" else self.partition[2]

    @property
    def plan_type(self) -> str | None:
        return None if self.partition[3] == "unspecified" else self.partition[3]

    @property
    def occurrence_ids(self) -> list[str]:
        return sorted({o.occurrence_id for o in self.occurrences})

    @property
    def count(self) -> int:
        return len(self.occurrence_ids)  # distinct opaque occurrence IDs

    @property
    def synthetic_count(self) -> int:
        return len({o.occurrence_id for o in self.occurrences if o.synthetic})

    @property
    def triggered(self) -> bool:
        return self.count >= FREQUENCY_THRESHOLD

    @property
    def normalized_intent(self) -> str:
        return "|".join(self.partition)

    def summary(self) -> dict[str, Any]:
        return {"group_id": self.group_id, "rank": self.rank, "label": self.display_label,
                "topic": self.topic, "facet": self.facet, "scheme_id": self.scheme_id,
                "plan_type": self.plan_type, "count": self.count,
                "synthetic_count": self.synthetic_count, "triggered": self.triggered,
                "occurrence_ids": self.occurrence_ids}


@dataclass
class FrequencyAnalysis:
    iso_week: str
    include_synthetic: bool
    fingerprint: str
    eligible_count: int
    groups: list[QuestionGroup]
    embedder: str
    similarity_threshold: float
    grouping_version: str = GROUPING_VERSION
    threshold: int = FREQUENCY_THRESHOLD

    @property
    def analysis_id(self) -> str:
        return stable_id("qfa", self.iso_week, str(int(self.include_synthetic)),
                         self.grouping_version, self.fingerprint)

    @property
    def triggered(self) -> list[QuestionGroup]:
        return [g for g in self.groups if g.triggered]

    @property
    def has_synthetic(self) -> bool:
        return any(g.synthetic_count for g in self.groups)


# ------------------------------------------------------------------ normalisation
def partition_key(o: QuestionOccurrence) -> tuple[str, str, str, str]:
    return (o.topic, o.facet or o.topic, o.scheme_id or "general", o.plan_type or "unspecified")


#: Financial synonyms → one canonical phrase (lexical normalisation before embedding). Each entry
#: only rewrites wording that names the *same* concept; it never merges different facts.
_I = re.IGNORECASE
SYNONYMS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bexit[\s-]?loads?\b", _I), " exit load "),
    (re.compile(r"\b(?:early\s+)?(?:redemption|withdrawal|exit)\s+(?:charges?|fees?|penalt(?:y|ies))"
                r"\b", _I), " exit load "),
    (re.compile(r"\b(?:charges?|fees?|penalt(?:y|ies))\s+(?:(?:applies|apply|applicable|levied|"
                r"charged)\s+)?(?:for|on|if|when|while)\s+(?:i\s+)?(?:early\s+)?(?:redeem\w*|"
                r"redemption|withdraw\w*|exit\w*|sell\w*)\b", _I), " exit load "),
    (re.compile(r"\btotal\s+expense\s+ratio\b|\bter\b|\bexpense\s+ratios?\b"
                r"|\b(?:annual\s+)?fund\s+(?:management\s+)?(?:expenses?|fees?|charges?)\b"
                r"|\bmanagement\s+(?:fees?|charges?)\b", _I), " expense ratio "),
    (re.compile(r"\bproofs?\b|\bpapers?\b|\bdocuments?\b", _I), " documents "),
    (re.compile(r"\bknow\s+your\s+customer\b", _I), " kyc "),
    (re.compile(r"\b(?:smallest|lowest|least|minimum|min\.?)\s+(?:monthly\s+)?(?:sip|systematic"
                r"\s+investment\s+plan)(?:\s+instal+ments?|\s+amount)?\b", _I), " minimum sip "),
    (re.compile(r"\b(?:smallest|lowest|least|minimum|min\.?)\s+(?:one[\s-]time|lump\s?sum|initial)"
                r"(?:\s+investment|\s+amount|\s+purchase)*\b", _I), " minimum lump sum "),
    (re.compile(r"\block[\s-]?in(?:\s+period)?\b|\blocked\s+in\b", _I), " lock in "),
)
#: Answer-changing qualifiers: two questions whose qualifier sets differ never share a group
#: (e.g. an exit-load question about *switching*, or KYC *modification* vs KYC documents).
QUALIFIERS: dict[str, re.Pattern[str]] = {
    "switch": re.compile(r"\bswitch\w*\b", _I),
    "sip_instalment": re.compile(r"\b(?:each|every|per)\s+(?:sip|instal+ment)\b", _I),
    "nri": re.compile(r"\bnri\b|\bnon[\s-]?resident\b|\boverseas\b|\bforeign\b", _I),
    "minor": re.compile(r"\bminors?\b|\bchild(?:ren)?\b", _I),
    "joint": re.compile(r"\bjoint\b", _I),
    "entity": re.compile(r"\bcompany\b|\bcorporate\b|\bhuf\b|\btrust\b|\bpartnership\b", _I),
    "tax_gst": re.compile(r"\bgst\b|\btax\w*\b", _I),
    "timing": re.compile(r"\bcut[\s-]?off\b|\bwhat\s+time\b|^\s*when\b|\bwhen\s+(?:is|are|does|do|will|can)\b"
                         r"|\bdeclared\b|\bpublished\b"
                         r"|\bhow\s+long\b|\bdays?\b|\btake\b", _I),
    "modification": re.compile(r"\bmodif\w*\b|\bupdat\w*\b|\bchang\w*\b|\bcorrect\w*\b", _I),
    "calculation": re.compile(r"\bcalculat\w*\b|\bcomput\w*\b|\bformula\b", _I),
    "portability": re.compile(r"\bacross\b|\bsame\s+kyc\b|\bone\s+kyc\b|\breuse\w*\b", _I),
    "status": re.compile(r"\bstatus\b|\bverif\w*\b|\brejected\b|\bpending\b", _I),
    "mandatory": re.compile(r"\bmandatory\b|\bcompulsory\b|\bmust\s+i\b", _I),
}


def qualifiers(text: str) -> frozenset[str]:
    return frozenset(k for k, rx in QUALIFIERS.items() if rx.search(text))


def canonicalize(text: str) -> str:
    t = text
    for rx, repl in SYNONYMS:
        t = rx.sub(repl, t)
    return t


def normalize(text: str, scheme_names: Sequence[str] = ()) -> str:
    """Casefolded letters/digits with scheme names and plan words masked (scheme and plan identity
    are enforced by the partition, so they must not dominate text similarity) and financial
    synonyms canonicalised."""
    t = text
    for name in sorted({n for n in scheme_names if n}, key=len, reverse=True):
        t = re.sub(re.escape(name), " fund ", t, flags=re.IGNORECASE)
    t = re.sub(r"(?i)\bhdfc\b", " ", t)
    t = _PLAN_WORDS.sub(" ", t)
    t = canonicalize(t)
    return _NON_ALNUM.sub(" ", t.casefold()).strip()


def fingerprint(occurrences: Sequence[QuestionOccurrence], include_synthetic: bool,
                version: str = GROUPING_VERSION) -> str:
    """Stable fingerprint of the exact eligible occurrence set (opaque IDs and hashes only)."""
    items = sorted(
        (o.occurrence_id, o.text_sha256 or hashlib.sha256(o.text.encode("utf-8")).hexdigest(),
         o.topic, o.facet, o.scheme_id or "", o.plan_type or "", o.origin)
        for o in occurrences)
    raw = json.dumps({"v": version, "synthetic": include_synthetic, "items": items},
                     sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _scheme_aliases(o: QuestionOccurrence, aliases: Callable[[str], Sequence[str]]) -> list[str]:
    names = [o.scheme_name or ""]
    if o.scheme_id:
        names += list(aliases(o.scheme_id))
    return names


# ------------------------------------------------------------------ grouping
def compatible(norm_a: str, norm_b: str, qual_a: frozenset[str], qual_b: frozenset[str],
               similarity: float, threshold: float) -> bool:
    """Pair rule inside one exact partition: equal answer-changing qualifiers AND (identical
    normalised text OR cosine similarity >= threshold)."""
    if qual_a != qual_b:
        return False
    return norm_a == norm_b or similarity >= threshold


def _cluster(members: list[QuestionOccurrence], norm: list[str], quals: list[frozenset[str]],
             vectors: np.ndarray, threshold: float) -> list[tuple[list[int], list[float]]]:
    """Complete-linkage greedy clustering in deterministic (time, ID) order."""
    sims = vectors @ vectors.T if len(members) else np.zeros((0, 0))
    clusters: list[list[int]] = []
    for i in range(len(members)):
        placed = False
        for c in clusters:
            if all(compatible(norm[i], norm[j], quals[i], quals[j], float(sims[i, j]), threshold)
                   for j in c):
                c.append(i)
                placed = True
                break
        if not placed:
            clusters.append([i])
    out = []
    for c in clusters:
        pair_sims = [1.0 if norm[a] == norm[b] else float(sims[a, b])
                     for x, a in enumerate(c) for b in c[x + 1:]]
        out.append((c, pair_sims))
    return out


def _representative(group: list[QuestionOccurrence], vectors: np.ndarray, idx: list[int]) -> str:
    """Medoid among members whose sanitized text was never redacted and carries no injection
    phrase; re-scanned for identifiers. Falls back to the code-owned label (returned as '')."""
    best, best_score = "", -2.0
    for k, i in enumerate(idx):
        o = group[k]
        if o.was_redacted or INJECTION.search(o.text) or default_service.contains_sensitive(o.text):
            continue
        if len(o.text) > 300:
            continue
        score = float(np.mean([float(vectors[i] @ vectors[j]) for j in idx]))
        if score > best_score + 1e-9:
            best, best_score = o.text.strip(), score
    return best


def analyse(occurrences: Sequence[QuestionOccurrence], *, iso_week: str, include_synthetic: bool,
            embedder: TextEmbedder, threshold: float = BGE_SIMILARITY_THRESHOLD,
            general_threshold: float = GENERAL_PARTITION_THRESHOLD,
            scheme_aliases: Callable[[str], Sequence[str]] = lambda _s: ()) -> FrequencyAnalysis:
    occ = [o for o in occurrences if o.iso_week == iso_week
           and (include_synthetic or not o.synthetic)]
    # distinct occurrences only (defensive: duplicate rows can never inflate counts)
    seen: dict[str, QuestionOccurrence] = {}
    for o in sorted(occ, key=lambda o: (o.received_at, o.occurrence_id)):
        seen.setdefault(o.occurrence_id, o)
    occ = list(seen.values())
    fp = fingerprint(occ, include_synthetic)
    partitions: dict[tuple[str, str, str, str], list[QuestionOccurrence]] = {}
    for o in occ:
        partitions.setdefault(partition_key(o), []).append(o)

    groups: list[QuestionGroup] = []
    for key in sorted(partitions):
        members = partitions[key]
        norm = [normalize(o.text, _scheme_aliases(o, scheme_aliases)) for o in members]
        vectors = (embedder.embed_passages([n or "question" for n in norm]) if members
                   else np.zeros((0, 1)))
        quals = [qualifiers(o.text) for o in members]
        tau = general_threshold if key[0] == "general" else threshold
        for idx, pair_sims in _cluster(members, norm, quals, vectors, tau):
            items = [members[i] for i in idx]
            first = items[0]
            g = QuestionGroup(
                group_id=stable_id("qgr", iso_week, "|".join(key), first.occurrence_id),
                iso_week=iso_week, partition=key, occurrences=items)
            g.display_label = display_label(key[0], key[1], first.scheme_name, g.plan_type)
            g.representative_question = _representative(items, vectors, idx) or g.display_label
            exact = sum(1 for x, a in enumerate(idx) for b in idx[x + 1:] if norm[a] == norm[b])
            g.confidence = {
                "partition": "|".join(key), "similarity_threshold": tau,
                "min_pair_similarity": round(min(pair_sims), 4) if pair_sims else 1.0,
                "mean_pair_similarity": round(float(np.mean(pair_sims)), 4) if pair_sims else 1.0,
                "exact_normalized_pairs": exact, "embedder": embedder.name,
                "qualifiers": sorted(quals[idx[0]]),
                "representative": "member_text" if g.representative_question != g.display_label
                else "code_owned_label",
            }
            groups.append(g)
    groups.sort(key=lambda g: (-g.count, min(o.received_at for o in g.occurrences), g.group_id))
    for rank, g in enumerate(groups, start=1):
        g.rank = rank
    return FrequencyAnalysis(iso_week=iso_week, include_synthetic=include_synthetic,
                             fingerprint=fp, eligible_count=len(occ), groups=groups,
                             embedder=embedder.name, similarity_threshold=threshold)


# ------------------------------------------------------------------ service
class QuestionFrequencyService:
    """Loads eligible occurrences from storage and analyses one explicit ISO week."""

    def __init__(self, storage: Any, embedder_factory: Callable[[], TextEmbedder], *,
                 threshold: float = BGE_SIMILARITY_THRESHOLD,
                 scheme_aliases: Callable[[str], Sequence[str]] = lambda _s: ()) -> None:
        self.storage = storage
        self._embedder_factory = embedder_factory
        self._embedder: TextEmbedder | None = None
        self.threshold = threshold
        self.scheme_aliases = scheme_aliases

    @property
    def embedder(self) -> TextEmbedder:
        if self._embedder is None:
            self._embedder = self._embedder_factory()
        return self._embedder

    def occurrences(self, iso_week: str, include_synthetic: bool) -> list[QuestionOccurrence]:
        return self.storage.question_frequency.occurrences(iso_week,
                                                           include_synthetic=include_synthetic)

    def revision(self, iso_week: str, include_synthetic: bool) -> str:
        """Question-dataset revision (no embedding needed): used in the weekly run identity."""
        return fingerprint(self.occurrences(iso_week, include_synthetic), include_synthetic)

    def analyse(self, iso_week: str, include_synthetic: bool = False) -> FrequencyAnalysis:
        return analyse(self.occurrences(iso_week, include_synthetic), iso_week=iso_week,
                       include_synthetic=include_synthetic, embedder=self.embedder,
                       threshold=self.threshold, scheme_aliases=self.scheme_aliases)

    def analyse_and_store(self, iso_week: str, include_synthetic: bool = False
                          ) -> FrequencyAnalysis:
        a = self.analyse(iso_week, include_synthetic)
        self.storage.question_frequency.save_analysis(a)
        return a
