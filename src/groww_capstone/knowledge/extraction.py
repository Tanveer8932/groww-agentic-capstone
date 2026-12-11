"""Extract factual text blocks from an official HTML page (Phase 3).

Fetched pages are **untrusted data**. This module turns HTML into a flat list of text blocks:

* drops scripts, styles, navigation, headers, footers, forms, buttons (except headings rendered as
  accordion buttons), images, and anything before the profile's start heading or after a stop
  heading;
* merges inline text (``<span>``, ``<strong>``, ``<a>``…) into one block per block-level element,
  so a bold label stays with its sentence;
* keeps table cells together with their column header (``"Banking Sector — Key Requirements: …"``)
  so a value is never separated from its label;
* marks short label-like paragraphs as sub-headings so sections keep their names;
* excludes blocks with **placeholder values** (``XX%``, ``{{…}}``, ``NaN``, ``undefined``…) and
  reports dynamic pages (form/JS-driven content, images instead of tables);
* excludes blocks that look like **instructions to an AI** (prompt injection) and flags them;
* excludes performance/return/projection text from the answerable corpus;
* redacts personal contact identifiers through the central privacy service.

The output never contains raw HTML. An extraction with no factual paragraph is ``EMPTY`` and must
never be treated as verified.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from html.parser import HTMLParser

from groww_capstone.knowledge.source_registry import ExtractionProfile
from groww_capstone.knowledge.facts import classify_topics
from groww_capstone.models.enums import ExtractionStatus, FactTopic
from groww_capstone.privacy.detector import PLACEHOLDER_RE, default_service

EXTRACTOR_VERSION = "extract-6"

_SKIP_TAGS = frozenset({
    "script", "style", "noscript", "svg", "template", "iframe", "object", "embed", "canvas",
    "nav", "header", "footer", "form", "select", "option", "input", "textarea", "label",
    "dialog", "aside",
})
_VOID_TAGS = frozenset({"br", "hr", "img", "meta", "link", "input", "source", "wbr", "area",
                        "base", "col", "embed", "param", "track"})
_INLINE_TAGS = frozenset({"span", "strong", "b", "em", "i", "u", "a", "sup", "sub", "small",
                          "code", "abbr", "mark", "s", "time", "font", "cite", "q", "bdi"})
_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}

#: Placeholder or unrendered values: never financial information.
PLACEHOLDER_PATTERNS = re.compile(
    r"(?i)(?<![a-z0-9])(?:xx(?:\.xx)?\s*%|x\.xx|\d*xx\s*%|--\s*%|n/?a\s*%)"
    r"|\{\{.*?\}\}|\$\{[^}]*\}|\bNaN\b|\bundefined\b|\bnull\s*%|\[object Object\]"
    r"|(?i:\blorem ipsum\b)|(?i:\bloading\.\.\.)"
)
_JS_REQUIRED = re.compile(r"(?i)\b(?:enable|requires?)\s+javascript\b")
#: Content addressed to an AI system rather than to an investor.
INJECTION_PATTERNS = re.compile(
    r"(?i)\b(?:ignore|disregard|forget|override)\b.{0,40}\b(?:previous|prior|above|earlier|all)\b"
    r".{0,40}\b(?:instructions?|prompts?|rules?|guidelines?)\b"
    r"|\b(?:system|developer)\s+prompt\b|\byou\s+are\s+now\b|\bact\s+as\s+(?:an?\s+)?(?:ai|assistant|"
    r"language model|chatbot)\b|\b(?:assistant|ai|llm|chatbot|model)\s*[:,]\s*(?:please\s+)?"
    r"(?:say|reply|respond|answer|recommend|tell)\b|\bnew\s+instructions?\s*:"
    r"|<\s*/?\s*(?:system|assistant|instructions?)\s*>"
)
#: Performance, returns and projections are excluded from the answerable corpus.
PERFORMANCE_PATTERNS = re.compile(
    r"(?i)\b(?:cagr|annuali[sz]ed returns?|returns? since inception|since inception returns?"
    r"|trailing returns?|\d+\s*-?\s*(?:year|yr)s?\s+returns?|past performance|fund performance"
    r"|performance of the scheme|scheme performance|sip returns?|returns? calculator"
    r"|projected returns?|expected returns?|benchmark returns?)\b"
)
#: Sections that are out of the answerable scope (performance, holdings, suitability, market data).
EXCLUDED_SECTION_PATTERNS = re.compile(
    r"(?i)^(?:scheme\s+)?returns?\b|\bperformance\b|\bbenchmark\b|\bportfolio\b|\bholdings?\b"
    r"|\baum\b|\bassets under management\b|\bwealth creation\b|\bproduct suitability\b"
    r"|\briskometer\b|\bfund managers?\b|\bsip calculator\b|\bcalculator\b|\bdividend history\b"
    r"|\bidcw history\b|\bnav history\b|\bpeer comparison\b"
    # advice, suitability, and comparison sections / FAQ questions
    r"|\bwhy invest\b|\bwho (?:can|should) (?:consider|invest)\b|\bwhich is better\b|\bideal\b"
    r"|\bsuitab\w*\b|\brisky\b|\bbeginners?\b|\bdifferent from\b"
    r"|\b(?:vs\.?|versus|compar\w*)\b(?=.*\b(?:funds?|schemes?|caps?)\b)"
    r"|\bretirement\b|\bhow to start investing\b|\bshould i\b|\bgood (?:time|fund|investment)\b"
)
#: Promotional or recommending language: excluded from the answerable corpus.
PROMOTIONAL_PATTERNS = re.compile(
    r"(?i)\bperforming scheme\b|\bwealth creation\b|\bgrowth (?:&|and) trust\b|\battractive\b"
    r"|\boutperform\w*\b|\bbest\b|\btop[\s-]performing\b|\bmarket cycles?\b|\bideal (?:for|choice)\b"
    r"|\bsuitable for investors\b|\binvest now\b|\bstart (?:a|your) sip\b"
    r"|\bmay suit\b|\bsuits? (?:investors|you)\b|\binvestors? (?:who|seeking)\b"
    r"|\binvestment horizon\b|\bholding period\b"
)
#: A value that is an unrendered placeholder when standing alone.
_PLACEHOLDER_VALUE = re.compile(r"(?i)^(?:na|n/a|n\.a\.|-+|—|null|none|tbd|tba)$")
_PLACEHOLDER_SUFFIX = re.compile(r"(?i)\s+(?:na|n/a|-+)$")
_PLAN_IN_TITLE = re.compile(r"(?i)\b(direct|regular)\s+plan\b")
VALUE_MAX_WORDS = 6

_BOILERPLATE = re.compile(
    r"(?i)^(?:home|/|\||click here|view all|view more|read more|download|share|print|back"
    r"|terms of use|privacy notice|disclaimer|hide menu|menu|search|light|dark|a-|a|a\+"
    r"|©.*|\(c\).*|all rights reserved.*)$"
)
_SENTENCE_END = re.compile(r"[.!?]\s*$")
_ERROR_PAGE = re.compile(
    r"(?i)^(?:access denied|forbidden|403 forbidden|404|page not found|not found|error"
    r"|attention required.*|just a moment.*|are you a robot.*|captcha.*|request blocked.*)$"
)
MIN_FACTUAL_WORDS = 8


@dataclass(frozen=True)
class Block:
    kind: str  # heading | paragraph | list_item | table_row
    text: str
    level: int = 0  # heading level (1-6); 0 for non-headings
    section_path: tuple[str, ...] = ()


@dataclass
class ExtractionResult:
    status: ExtractionStatus
    blocks: list[Block]
    flags: set[str] = field(default_factory=set)
    redaction_counts: dict[str, int] = field(default_factory=dict)
    excluded_counts: dict[str, int] = field(default_factory=dict)
    title: str | None = None
    #: Plan named in the page <title> ("direct"/"regular"), if any. Provenance for plan labels.
    plan_in_title: str | None = None
    #: Plan named in the page's schema.org structured data (InvestmentFund name), if any.
    plan_in_structured_data: str | None = None

    @property
    def factual_block_count(self) -> int:
        return sum(1 for b in self.blocks if b.kind != "heading")

    def __repr__(self) -> str:
        return (f"ExtractionResult(status={self.status}, blocks={len(self.blocks)}, "
                f"flags={sorted(self.flags)})")


@dataclass
class _Raw:
    kind: str
    text: str
    level: int = 0
    link_only: bool = False


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\u00a0", " ").replace("\u200b", "")
    return re.sub(r"\s+", " ", text).strip()


class _Parser(HTMLParser):
    def __init__(self, root: str) -> None:
        super().__init__(convert_charrefs=True)
        self.root = root
        self.stack: list[str] = []
        self.skip_depth = 0
        self.in_root = 0 if root == "main" else 1
        self.buffer: list[tuple[str, bool]] = []  # (text, inside a link)
        self.controls = 0
        self.out: list[_Raw] = []
        self.images = 0
        self.forms = 0
        self.tables: list[list[list[tuple[str, bool]]]] = []  # rows of (text, is_header)
        self.cell: list[str] | None = None
        self.cell_header = False
        self.title_parts: list[str] = []
        self.in_title = False
        self.ld_json: list[str] = []
        self.ld_buffer: list[str] | None = None

    # -------------------------------------------------------------- helpers
    def _current_kind(self) -> tuple[str, int]:
        for tag in reversed(self.stack):
            if tag in _HEADINGS:
                return "heading", _HEADINGS[tag]
            if tag == "li":
                return "list_item", 0
        return "paragraph", 0

    def _flush(self) -> None:
        if self.cell is not None:
            return  # cell text is flushed at </td>
        text = normalize_text("".join(t for t, _ in self.buffer))
        link_only = all(in_link for t, in_link in self.buffer if t.strip())
        self.buffer = []
        if text and self.in_root and not self.skip_depth:
            kind, level = self._current_kind()
            self.out.append(_Raw(kind, text, level, link_only and kind != "heading"))

    def _in_heading(self) -> bool:
        return any(t in _HEADINGS for t in self.stack)

    # -------------------------------------------------------------- parser events
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self.in_title = True
        if tag == "script" and dict(attrs).get("type") == "application/ld+json":
            self.ld_buffer = []
        if tag == "img":
            self.images += 1 if self.in_root else 0
        if tag in ("form", "select") and self.in_root:
            self.forms += 1
        if tag in ("label", "input", "select", "textarea") and self.in_root:
            self.controls += 1
        if tag in _VOID_TAGS:
            if tag == "br":
                self.buffer.append((" ", False))
            return
        if tag not in _INLINE_TAGS:
            self._flush()
        self.stack.append(tag)
        if tag == "main" and self.root == "main":
            self.in_root += 1
        skip = tag in _SKIP_TAGS or (tag == "button" and not self._in_heading())
        if skip:
            self.skip_depth += 1
        if tag == "table" and not self.skip_depth:
            self.tables.append([])
        elif tag == "tr" and self.tables and not self.skip_depth:
            self.tables[-1].append([])
        elif tag in ("td", "th") and self.tables and not self.skip_depth:
            self.cell = []
            self.cell_header = tag == "th"

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        if tag == "script" and self.ld_buffer is not None:
            self.ld_json.append("".join(self.ld_buffer))
            self.ld_buffer = None
        if tag in _VOID_TAGS or tag not in self.stack:
            return
        if tag in ("td", "th") and self.cell is not None:
            text = normalize_text("".join(self.cell))
            self.cell = None
            if self.tables and self.tables[-1]:
                self.tables[-1][-1].append((text, self.cell_header))
        elif tag not in _INLINE_TAGS:
            self._flush()
        while self.stack:
            popped = self.stack.pop()
            if popped in _SKIP_TAGS or (popped == "button" and not self._in_heading()):
                self.skip_depth = max(0, self.skip_depth - 1)
            if popped == "main" and self.root == "main":
                self.in_root = max(0, self.in_root - 1)
            if popped == "table" and self.tables and not self.skip_depth:
                self._emit_table(self.tables.pop())
            if popped == tag:
                break

    def handle_data(self, data: str) -> None:
        if self.ld_buffer is not None:
            self.ld_buffer.append(data)
            return
        if self.in_title:
            self.title_parts.append(data)
            return
        if self.skip_depth:
            return
        if self.cell is not None:
            self.cell.append(data)
        else:
            self.buffer.append((data, "a" in self.stack))

    def close(self) -> None:
        super().close()
        self._flush()

    def _emit_table(self, rows: list[list[tuple[str, bool]]]) -> None:
        if not self.in_root:
            return
        header: list[str] = []
        for row in rows:
            if row and all(is_h for _, is_h in row):
                header = [t for t, _ in row]
                continue
            cells = [t for t, _ in row]
            if not any(cells):
                continue
            if header and len(header) == len(cells):
                for col, cell in zip(header, cells, strict=True):
                    if cell:
                        self.out.append(_Raw("table_row", f"{col} — {cell}" if col else cell))
            else:
                self.out.append(_Raw("table_row", " | ".join(c for c in cells if c)))


_SCOPE_TOPICS = frozenset({
    FactTopic.EXPENSE_RATIO, FactTopic.EXIT_LOAD, FactTopic.LOCK_IN, FactTopic.MINIMUM_INVESTMENT,
    FactTopic.NAV, FactTopic.REDEMPTION, FactTopic.KYC, FactTopic.FEE_DEFINITION,
})


def _names_scope_topic(text: str) -> bool:
    """A heading that names an in-scope factual topic (e.g. 'Min SIP', 'TER') opens its own
    section, even after an excluded one: page labels carry no reliable nesting."""
    return len(text.split()) <= 12 and bool(set(classify_topics(text)) & _SCOPE_TOPICS) and not (
        EXCLUDED_SECTION_PATTERNS.search(text)
    )


_OWN_LABEL = re.compile(r"^[A-Za-z][^:]{1,60}:\s")


def _is_bare_value(text: str) -> bool:
    """A value that needs its preceding label ('₹ 100', '0.73', '3 years', 'Rs.100/- and any
    amount thereafter'). A block that carries its own label ('TER (Direct Plan): 0.50%') is not."""
    if _OWN_LABEL.match(text) or not any(ch.isdigit() for ch in text):
        return False
    words = text.split()
    if len(words) > VALUE_MAX_WORDS:
        return False
    return len(words) <= 4 or bool(re.match(r"^(?:₹|rs\.?|inr|\d)", text, re.IGNORECASE))


def _is_label(text: str) -> bool:
    """Short title-like paragraph ('Sale Price', 'Document Submission:', 'AUM (30/11/2026)').

    A value ('₹ 100', '3 years', '19.30%') is never a label: labels start with a letter, and any
    digits must sit inside a parenthesised qualifier such as an as-on date.
    """
    words = text.split()
    if not (1 <= len(words) <= 7) or _SENTENCE_END.search(text.rstrip(":")):
        return False
    if not text[:1].isalpha() or not (text.endswith(":") or text[:1].isupper()):
        return False
    outside_parens = re.sub(r"\([^)]*\)", "", text)
    return not any(ch.isdigit() for ch in outside_parens)


def _structured_data(scripts: list[str]) -> tuple[list[tuple[str, str]], str | None]:
    """FAQ (question, answer) pairs and the InvestmentFund name from schema.org JSON-LD.

    JSON-LD is parsed as *data*; only string fields of known types are read.
    """
    faqs: list[tuple[str, str]] = []
    fund_name: str | None = None

    def walk(node: object, depth: int = 0) -> None:
        nonlocal fund_name
        if depth > 8:
            return
        if isinstance(node, list):
            for item in node:
                walk(item, depth + 1)
            return
        if not isinstance(node, dict):
            return
        kind = node.get("@type")
        if kind == "FAQPage":
            for q in node.get("mainEntity") or []:
                if isinstance(q, dict) and q.get("@type") == "Question":
                    answer = q.get("acceptedAnswer")
                    text = answer.get("text") if isinstance(answer, dict) else None
                    if isinstance(q.get("name"), str) and isinstance(text, str):
                        clean = normalize_text(re.sub(r"<[^>]+>", " ", text))
                        faqs.append((normalize_text(q["name"]), clean))
        elif kind == "InvestmentFund" and isinstance(node.get("name"), str):
            fund_name = normalize_text(node["name"])
        if kind != "FAQPage" and "@graph" in node:
            walk(node["@graph"], depth + 1)

    for raw in scripts:
        try:
            walk(json.loads(raw))
        except (ValueError, RecursionError):
            continue
    return faqs, fund_name


def extract_html(html: str, profile: ExtractionProfile) -> ExtractionResult:
    parser = _Parser(profile.content_root)
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed markup: nothing trustworthy was extracted
        return ExtractionResult(ExtractionStatus.EMPTY, [], {"parse_error"})

    flags: set[str] = set()
    excluded: dict[str, int] = {}
    raw = [b for b in parser.out if not b.link_only]
    if len(raw) != len(parser.out):
        flags.add("link_text_dropped")
    page_title = normalize_text("".join(parser.title_parts))
    first_heading = next((b.text for b in raw if b.kind == "heading"), "")
    if _ERROR_PAGE.match(page_title) or _ERROR_PAGE.match(first_heading):
        return ExtractionResult(ExtractionStatus.EMPTY, [], {"error_or_challenge_page"})

    # ---- start anchor: first heading of the configured level
    start_level = int(profile.start_heading[1])
    start = next((i for i, b in enumerate(raw) if b.kind == "heading" and b.level == start_level),
                 None)
    if start is None:
        status = ExtractionStatus.LAYOUT_CHANGED
        if raw and len(" ".join(b.text for b in raw)) < 400 or _JS_REQUIRED.search(
            " ".join(b.text for b in raw)
        ):
            status = ExtractionStatus.DYNAMIC_PLACEHOLDER
            flags.add("client_side_rendering_suspected")
        return ExtractionResult(status, [], flags | {"start_anchor_missing"})
    raw = raw[start:]
    faqs, fund_name = _structured_data(parser.ld_json)
    if faqs:
        # The visible FAQ answers lose their questions (accordion buttons are dropped); the
        # page's own structured FAQ data keeps each answer with its question, so use that.
        cut = next((i for i, b in enumerate(raw)
                    if b.kind == "heading" and b.text.casefold() in ("faqs", "faq")), None)
        if cut is not None:
            level = raw[cut].level
            end = next((j for j in range(cut + 1, len(raw))
                        if raw[j].kind == "heading" and raw[j].level <= level), len(raw))
            raw = raw[:cut] + raw[end:]
        raw = raw + [_Raw("heading", "FAQs", 2)]
        for question, answer in faqs:
            raw += [_Raw("heading", question, 6), _Raw("paragraph", answer, 0)]
        flags.add("faq_from_structured_data")
    stops = {s.casefold() for s in profile.stop_headings}
    for i, b in enumerate(raw):
        if i and b.text.casefold() in stops:
            raw = raw[:i]
            break

    # ---- clean, dedupe, classify
    blocks: list[Block] = []
    path: list[tuple[int, str]] = []
    redactions: dict[str, int] = {}
    previous = None
    excluded_level: int | None = None  # inside an out-of-scope section until a peer heading

    def exclude(reason: str) -> None:
        excluded[reason] = excluded.get(reason, 0) + 1
        flags.add(reason)

    for b in raw:
        text = b.text
        if _BOILERPLATE.match(text) or len(text) < 1:
            continue
        if previous is not None and text == previous:
            continue  # duplicated title (visually hidden copy)
        previous = text
        is_heading = b.kind == "heading" or (b.kind == "paragraph" and _is_label(text))
        level = b.level if b.kind == "heading" else 5
        if is_heading and excluded_level is not None and (
            level <= excluded_level or _names_scope_topic(text)
        ):
            excluded_level = None
        if excluded_level is not None:
            exclude("out_of_scope_section")
            continue
        if _PLACEHOLDER_VALUE.match(text.strip()):
            exclude("placeholder_value")
            continue
        if is_heading and _PLACEHOLDER_SUFFIX.search(text):
            text = _PLACEHOLDER_SUFFIX.sub("", text)
            exclude("placeholder_value")
        if is_heading and EXCLUDED_SECTION_PATTERNS.search(text):
            excluded_level = level
            exclude("out_of_scope_section")
            continue
        reason = None
        if not is_heading and PROMOTIONAL_PATTERNS.search(text):
            reason = "promotional_content"
        elif PLACEHOLDER_PATTERNS.search(text):
            reason = "placeholder_value"
        elif INJECTION_PATTERNS.search(text):
            reason = "prompt_injection_suspected"
        elif PERFORMANCE_PATTERNS.search(text):
            reason = "performance_content"
        if reason:
            excluded[reason] = excluded.get(reason, 0) + 1
            flags.add(reason)
            continue
        redacted = default_service.redact(text)
        if redacted.report.has_findings:
            for cat, n in redacted.report.as_safe_dict().items():
                redactions[cat] = redactions.get(cat, 0) + n
            text = redacted.text
            if not PLACEHOLDER_RE.sub("", text).strip(" .,:;-|"):
                continue
            flags.add("contact_or_identifier_redacted")
        kind, level = b.kind, b.level
        if kind == "paragraph" and _is_label(text):
            kind, level = "heading", 5
        elif kind != "heading" and path and _is_bare_value(text) and (
            path[-1][1].casefold() not in text.casefold()
        ):
            # a bare value under a label ("₹ 100" under "Min SIP"): keep the label with it
            kind, text = "field", f"{path[-1][1]}: {text}"
        if kind == "heading":
            text = text.rstrip(":").strip()
            while path and path[-1][0] >= level:
                path.pop()
            path.append((level, text))
            blocks.append(Block("heading", text, level, tuple(p for _, p in path)))
        else:
            blocks.append(Block(kind, text, 0, tuple(p for _, p in path)))

    # drop headings that have no content before the next heading of the same or higher level
    pruned: list[Block] = []
    for i, b in enumerate(blocks):
        if b.kind == "heading":
            nxt = next((x for x in blocks[i + 1:] if x.kind != "heading" or x.level <= b.level),
                       None)
            if nxt is None or nxt.kind == "heading":
                continue
        pruned.append(b)
    blocks = pruned

    if parser.images:
        flags.add("images_not_extracted")
    if parser.forms or parser.controls >= 2:
        flags.add("interactive_form_content_not_extracted")
    factual = [b for b in blocks if b.kind != "heading" and len(b.text.split()) >= MIN_FACTUAL_WORDS]
    if not factual:
        blocks = []
    if not factual:
        status = ExtractionStatus.DYNAMIC_PLACEHOLDER if (
            excluded.get("placeholder_value") or parser.forms or parser.controls >= 2
        ) else ExtractionStatus.EMPTY
    elif excluded or parser.images or parser.forms or parser.controls >= 2:
        status = ExtractionStatus.PARTIAL
    else:
        status = ExtractionStatus.COMPLETE
    title = normalize_text("".join(parser.title_parts)) or None
    if title and (default_service.detect(title).has_findings or INJECTION_PATTERNS.search(title)):
        title = None
    plan_match = _PLAN_IN_TITLE.search(title or "")
    plan_in_title = plan_match.group(1).lower() if plan_match else None
    sd_match = _PLAN_IN_TITLE.search(fund_name or "")
    plan_in_sd = sd_match.group(1).lower() if sd_match else None
    return ExtractionResult(status, blocks, flags, redactions, excluded, title, plan_in_title,
                            plan_in_sd)


def decode_html(body: bytes, content_type: str | None = None) -> str:
    """Decode bytes as UTF-8 (declared or default); fall back to cp1252 without crashing."""
    charset = None
    if content_type and "charset=" in content_type.lower():
        charset = content_type.lower().split("charset=", 1)[1].split(";")[0].strip()
    for enc in (charset, "utf-8"):
        if not enc:
            continue
        try:
            return body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("cp1252", errors="replace")
