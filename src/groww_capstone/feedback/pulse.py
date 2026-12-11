"""Weekly Pulse Agent: deterministic pulse rendering (Phase 5).

The pulse is filled from a fixed template with verified, code-computed content only. Adapted from
``groww-review-agent/report/render.py`` (fixed template; quotes inserted exactly as stored with any
ellipsis outside the quotation marks; optional detail dropped — never quotes, themes, counts or
actions — when the word limit is exceeded).

The 250-word cap applies to the whole stakeholder-facing Markdown (headings, labels, quotes,
actions, notes). Internal evidence metadata (review IDs, offsets, hashes) lives in the structured
record, not in the body. If the body cannot fit at the most compact detail level the pulse is
**incomplete** — quotes are never truncated to make it fit.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from groww_capstone.feedback.actions import ProposedAction
from groww_capstone.feedback.confusion import Confusion
from groww_capstone.feedback.quotes import VerifiedQuote
from groww_capstone.feedback.themes import ThemeCluster
from groww_capstone.models.common import count_words
from groww_capstone.models.domain import MAX_PULSE_WORDS
from groww_capstone.models.enums import DatasetKind

ELLIPSIS = "…"
TITLE = "Groww Weekly Review Pulse"
#: Phase 6: the recurring-investor-question section is computed from question-frequency groups.
QUESTIONS_HEADING = "## Recurring investor questions (5 or more this week)"
QUESTIONS_NONE = "No recurring investor question reached 5 occurrences this week."
QUESTIONS_UNAVAILABLE = "Not available: no investor-question analysis was configured for this run."
QUESTIONS_SYNTHETIC = "Synthetic demonstration questions, not investor activity."
MAX_QUESTION_LINES = 3


@dataclass(frozen=True)
class RecurringQuestionLine:
    group_id: str
    label: str  # code-owned display label
    count: int  # distinct eligible occurrences


@dataclass(frozen=True)
class QuestionSection:
    """Triggered groups (count >= 5) in rank order; ``demonstration`` = synthetic included."""

    triggered: tuple[RecurringQuestionLine, ...]
    demonstration: bool = False


def question_lines(section: QuestionSection | None, detail_level: int) -> list[str]:
    if section is None:
        return [QUESTIONS_HEADING, QUESTIONS_UNAVAILABLE]
    lines = [QUESTIONS_HEADING]
    if not section.triggered:
        lines.append(QUESTIONS_NONE)
    else:
        shown = section.triggered[:MAX_QUESTION_LINES if detail_level == 0 else 1]
        lines += [f"- {q.label}: {q.count} questions" for q in shown]
        rest = len(section.triggered) - len(shown)
        if rest:
            lines.append(f"- {rest} more in the run details.")
    if section.demonstration:
        lines.append(QUESTIONS_SYNTHETIC)
    return lines
CONFUSION_LABELS = {
    "mf_expense_ratio": "Mutual fund expense ratio confusion",
    "mf_exit_load": "Exit load / redemption charge confusion",
    "kyc_documents": "KYC document requirements unclear",
    "trading_charges_unclear": "Charges and deductions unclear",
    "withdrawal_availability": "Withdrawal availability unclear",
    "payment_status": "Payment status unclear",
    "account_verification": "Account verification status unclear",
}
MAX_DETAIL_LEVEL = 2


@dataclass(frozen=True)
class PulseContent:
    iso_week: str
    mode: DatasetKind
    period_label: str
    input_count: int
    eligible_count: int
    theme_count: int
    unclassified_count: int
    top_themes: tuple[ThemeCluster, ...]
    confusion: Confusion | None
    quotes: tuple[VerifiedQuote, ...]
    actions: tuple[ProposedAction, ...]
    clustering_method: str
    notes: tuple[str, ...] = field(default_factory=tuple)
    questions: QuestionSection | None = None


@dataclass(frozen=True)
class RenderedPulse:
    body_markdown: str
    detail_level: int

    @property
    def word_count(self) -> int:
        return count_words(self.body_markdown)


def quote_display(q: VerifiedQuote, review_text_len: int) -> str:
    lead = ELLIPSIS if q.start > 0 else ""
    trail = ELLIPSIS if q.end < review_text_len else ""
    return f'{lead}"{q.text}"{trail}'


def render(c: PulseContent, review_lengths: dict[str, int], detail_level: int = 0
           ) -> RenderedPulse:
    themes_by_id = {t.theme_id: t for t in c.top_themes}
    lines = [f"# {TITLE}: {c.iso_week}", "", f"**{c.period_label}.**"]
    reviews_line = f"Eligible reviews analysed: {c.eligible_count}"
    if c.eligible_count != c.input_count:
        reviews_line += f" of {c.input_count} in the period"
    lines += [reviews_line + " (public Google Play reviews, anonymised).", "", "## Top themes"]
    for t in c.top_themes:
        lines.append(f"{t.rank}. {t.label}: {t.review_count} reviews")
    if detail_level < 2:
        lines.append(f"Themes found: {c.theme_count}; unclassified reviews: "
                     f"{c.unclassified_count}.")
    lines += ["", "## Recurring confusion"]
    if c.confusion is not None:
        lines.append(f"{CONFUSION_LABELS.get(c.confusion.category, c.confusion.category)}: "
                     f"{c.confusion.review_count} reviews (user-reported, not verified).")
    else:
        lines.append("None reached the recurrence threshold this week.")
    lines += ["", "## What users say"]
    for q in c.quotes:
        shown = quote_display(q, review_lengths[q.review_id])
        theme = themes_by_id.get(q.theme_id)
        suffix = f" ({theme.label})" if theme is not None and detail_level < 1 else ""
        lines.append(f"- {shown}{suffix}")
    lines += ["", "## Proposed actions (proposals, not commitments)"]
    for i, a in enumerate(c.actions, start=1):
        lines.append(f"{i}. {a.text}")
    lines += ["", *question_lines(c.questions, detail_level)]
    if c.notes and detail_level < 2:
        lines += ["", "## Data notes", *[f"- {n}" for n in c.notes]]
    return RenderedPulse("\n".join(lines).strip() + "\n", detail_level)


def render_within_limit(c: PulseContent, review_lengths: dict[str, int]) -> RenderedPulse | None:
    for level in range(MAX_DETAIL_LEVEL + 1):
        r = render(c, review_lengths, level)
        if r.word_count <= MAX_PULSE_WORDS:
            return r
    return None


def data_notes(mode: DatasetKind, clustering_method: str, fallback_reason: str | None
               ) -> tuple[str, ...]:
    notes = []
    if mode is DatasetKind.HISTORICAL:
        notes.append("Historical sample; not current data.")
    notes.append("Themes: deterministic lexicon clustering (offline)."
                 if clustering_method == "deterministic_lexicon"
                 else "Themes: model-proposed, code-validated.")
    if fallback_reason:
        notes.append("Model output unavailable; deterministic fallback used.")
    return tuple(notes)
