"""Reusable Streamlit rendering helpers for Groww Support Intelligence (Phase 8).

Safety rules enforced here:

* Untrusted text (sanitized investor questions, review quotes, model or agent output, reviewer
  codes) is rendered with :func:`plain` / :func:`plain_block` (``st.text`` / ``st.code``) or passed
  through :func:`md_escape` before it is placed inside Markdown. ``unsafe_allow_html`` is used only
  once, for the constant stylesheet in :func:`apply_theme`.
* :func:`safe_error` shows an :class:`~groww_capstone.errors.AppError` public message or a generic
  message — never exception text, request payloads, or stack traces.
* The only CSS selectors are ``st-key-*`` classes that Streamlit documents for keyed containers.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

import streamlit as st

from groww_capstone.errors import AppError

APP_NAME = "Groww Support Intelligence"
APP_SUBTITLE = "Agentic RAG · Investor Support · Product Feedback"
DISCLAIMER = ("Independent educational capstone prototype. Facts-only information from verified "
              "official sources. No investment advice.")
NOT_AFFILIATED = "Not operated, endorsed, or deployed by Groww."

TONE_COLORS = {"success": "green", "warning": "orange", "error": "red", "info": "blue",
               "neutral": "gray", "primary": "primary"}

# Status vocabulary shared by every page: (label, tone).
STATUS = {
    "pending": ("Pending", "neutral"), "processing": ("Processing", "info"),
    "awaiting_human_review": ("Awaiting human review", "warning"),
    "awaiting_approval": ("Awaiting approval", "warning"),
    "draft": ("Draft", "neutral"), "in_review": ("Awaiting approval", "warning"),
    "approved": ("Approved", "success"), "content_approved": ("Content approved", "success"),
    "rejected": ("Rejected", "error"), "failed": ("Failed safely", "error"),
    "completed": ("Completed", "success"), "blocked": ("Blocked", "error"),
    "superseded": ("Superseded", "neutral"), "stale": ("Stale", "warning"),
    "insufficient_data": ("Insufficient data", "warning"),
    "invalidated": ("Invalidated", "neutral"), "consumed": ("Consumed", "neutral"),
    "expired": ("Expired", "neutral"),
    "dry_run_completed": ("Dry run · nothing sent", "info"),
    "succeeded": ("Succeeded", "success"), "outcome_unknown": ("Outcome unknown", "error"),
    "reserved": ("Reserved", "neutral"), "executing": ("Executing", "info"),
    "pass": ("Reviewer pass", "success"), "fail": ("Reviewer fail", "error"),
    "eligible": ("Reusable", "success"), "verified": ("Verified", "success"),
    "unverified": ("Unverified", "warning"), "fresh": ("Fresh", "success"),
    "never_checked": ("Never checked", "neutral"),
}

_CSS = """
<style>
.st-key-app-header {
  background: #FFFFFF; border: 1px solid #E2E8F0; border-left: 4px solid #00B386;
  border-radius: 0.5rem; padding: 0.75rem 1rem 1rem 1rem; margin-bottom: 0.5rem;
}
.st-key-app-disclaimer { color: #64748B; font-size: 0.8rem; }
.st-key-app-disclaimer p { margin-bottom: 0; }
</style>
"""

_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~$:=^])")


def md_escape(text: Any) -> str:
    """Escape Markdown/LaTeX/emoji/color syntax so untrusted text renders literally."""
    return _MD_SPECIAL.sub(r"\\\1", str(text)).replace("\n", " ")


def apply_theme() -> None:
    st.markdown(_CSS, unsafe_allow_html=True)  # constant stylesheet only


def page_header(title: str, description: str) -> None:
    apply_theme()
    with st.container(key="app-header"):
        st.caption(f"{APP_NAME} · {APP_SUBTITLE}")
        st.title(title)
        st.markdown(description)
        disclaimer()
    demo_banner()


def disclaimer() -> None:
    with st.container(key="app-disclaimer"):
        st.caption(f"{DISCLAIMER} {NOT_AFFILIATED}")


def demo_banner() -> None:
    """Show the isolated-demonstration label whenever the configured DB is a demo DB."""
    from groww_capstone.config import load_settings
    from groww_capstone.ui.readmodels import demo_marker

    try:
        marker = demo_marker(load_settings())
    except AppError:
        return
    if marker:
        st.warning("**Isolated demonstration database.** Investor questions here are SYNTHETIC; "
                   "review data is historical (not current). Nothing is genuine investor "
                   "activity, and no external action is live.")


def badge(label: str, tone: str = "neutral") -> None:
    st.badge(label, color=TONE_COLORS.get(tone, "gray"))  # type: ignore[arg-type]


def status_badge(status: str | None) -> None:
    label, tone = STATUS.get(str(status), (str(status or "unknown").replace("_", " "), "neutral"))
    badge(label, tone)


def status_text(status: str | None) -> str:
    return STATUS.get(str(status), (str(status or "unknown").replace("_", " "), ""))[0]


def metric_card(label: str, value: Any, help: str | None = None) -> None:
    st.metric(label, value if value is not None else "—", help=help, border=True)


def empty_state(message: str, hint: str | None = None) -> None:
    st.info(message + (f"  \n{hint}" if hint else ""))


def safe_error(exc: BaseException, fallback: str = "The action could not be completed.") -> None:
    codes = getattr(exc, "codes", None)
    if isinstance(exc, AppError):
        st.error(exc.public_message if not codes else f"{fallback} Reason: {', '.join(codes)}")
    else:
        st.error(fallback)


def plain(text: Any) -> None:
    st.text(str(text))


def plain_block(text: Any, *, height: int | None = None) -> None:
    st.code(str(text), language=None, wrap_lines=True, height=height)


def data_label(kind: str) -> None:
    """Historical / synthetic / live / demonstration data label."""
    labels = {
        "historical": ("HISTORICAL · past period, not current", "info"),
        "synthetic": ("SYNTHETIC · not investor activity", "warning"),
        "live": ("LIVE uploaded data", "neutral"),
        "mocked": ("MOCKED · nothing reached Google", "warning"),
        "dry_run": ("DRY RUN · no network call", "info"),
    }
    label, tone = labels.get(kind, (kind, "neutral"))
    badge(label, tone)


def citation(title: str | None, url: str | None, *, revision: Any = None,
             last_checked: Any = None) -> None:
    if not url:
        st.caption("No official citation.")
        return
    safe_title = md_escape(title or url)
    extra = []
    if revision is not None:
        extra.append(f"revision {md_escape(revision)}")
    if last_checked:
        extra.append(f"last checked {md_escape(last_checked)}")
    st.markdown(f"[{safe_title}]({url})" + (f" · {' · '.join(extra)}" if extra else ""))


def freshness(state: str | None, age_days: int | None = None) -> None:
    label = {"fresh": "Fresh", "stale": "Stale", "never_checked": "Never checked"}.get(
        str(state), str(state))
    tone = {"fresh": "success", "stale": "warning"}.get(str(state), "neutral")
    badge(label + (f" · {age_days} d" if age_days is not None else ""), tone)


def findings_table(findings: Iterable[dict[str, Any]], *, title: str | None = None) -> None:
    rows = list(findings)
    if title:
        st.markdown(f"**{title}**")
    if not rows:
        st.caption("No findings recorded.")
        return
    st.dataframe(rows, hide_index=True, width="stretch")


def reviewer_sections(findings: list[dict[str, Any]]) -> None:
    """Group reviewer findings by concern: compliance, grounding, responsiveness, other."""
    groups: dict[str, list[dict[str, Any]]] = {"Compliance": [], "Grounding and citation": [],
                                               "Responsiveness": [], "Privacy and other": []}
    for f in findings:
        name = str(f.get("check_name") or f.get("check") or "")
        key = ("Compliance" if "compliance" in name or "advice" in name else
               "Grounding and citation" if any(t in name for t in ("ground", "citation",
                                                                   "claim", "source")) else
               "Responsiveness" if "respons" in name else "Privacy and other")
        groups[key].append({"check": name, "code": f.get("detail_code") or f.get("code"),
                            "severity": f.get("severity"),
                            "result": "pass" if f.get("passed") else "flag"})
    cols = st.columns(2)
    for i, (title, rows) in enumerate(groups.items()):
        with cols[i % 2]:
            flagged = sum(1 for r in rows if r["result"] == "flag")
            st.markdown(f"**{title}** · {len(rows)} check(s), {flagged} flagged")
            if rows:
                st.dataframe(rows, hide_index=True, width="stretch")


def agent_path(steps: list[dict[str, Any]]) -> None:
    """Render only persisted stages; nothing is animated or inferred."""
    if not steps:
        st.caption("No execution record yet — the question has not been processed.")
        return
    chain = " → ".join(dict.fromkeys(s["agent"] for s in steps))
    st.markdown(f"**Recorded path:** {md_escape(chain)}")
    st.dataframe(steps, hide_index=True, width="stretch")


def health_list(items: Iterable[Any]) -> None:
    for item in items:
        c1, c2, c3 = st.columns([2, 2, 5], vertical_alignment="center")
        c1.markdown(f"**{item.name}**")
        with c2:
            badge(item.label, item.tone)
        c3.caption(item.detail)


def sha_short(value: str | None, n: int = 16) -> str:
    return f"{value[:n]}…" if value else "—"
