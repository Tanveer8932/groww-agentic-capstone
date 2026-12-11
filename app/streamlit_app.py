"""Groww Support Intelligence — application shell (Phase 8).

Run: ``python -m streamlit run app/streamlit_app.py``

Independent educational capstone prototype; not operated, endorsed, or deployed by Groww. The shell
only declares navigation; every page lives in ``app/views/`` and calls the existing services.
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from groww_capstone.ui.access import require_app_access
from groww_capstone.ui.components import APP_NAME, APP_SUBTITLE
from groww_capstone.ui.runtime import settings_or_stop, storage_or_stop

VIEWS = Path(__file__).resolve().parent / "views"

st.set_page_config(page_title=APP_NAME, layout="wide", initial_sidebar_state="auto")

# Phase 10: with APP_ACCESS_MODE=operator nothing below (navigation, pages, data) renders until an
# operator has signed in. Every page is reached only through this shell.
_settings = settings_or_stop()
require_app_access(_settings, storage_or_stop(_settings))

PAGES = {
    "Dashboard": [
        st.Page(VIEWS / "overview.py", title="Overview", default=True),
    ],
    "Investor loop": [
        st.Page(VIEWS / "investor_queue.py", title="Investor Queue", url_path="investor-queue"),
    ],
    "Feedback loop": [
        st.Page(VIEWS / "weekly_pulse.py", title="Weekly Pulse", url_path="weekly-pulse"),
        st.Page(VIEWS / "canonical_library.py", title="Canonical Library",
                url_path="canonical-library"),
    ],
    "Governance": [
        st.Page(VIEWS / "approval_center.py", title="Approval Center", url_path="approval-center"),
        st.Page(VIEWS / "official_sources.py", title="Official Sources",
                url_path="official-sources"),
        st.Page(VIEWS / "evaluations.py", title="Evaluations", url_path="evaluations"),
        st.Page(VIEWS / "settings.py", title="Settings", url_path="settings"),
    ],
}

with st.sidebar:
    st.markdown(f"**{APP_NAME}**")
    st.caption(APP_SUBTITLE)

page = st.navigation(PAGES, position="sidebar")
page.run()
