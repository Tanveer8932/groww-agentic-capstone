"""Application-wide access protection for deployments (Phase 10).

With ``APP_ACCESS_MODE=operator`` every page of the dashboard requires a sign-in against
``OPERATOR_ACCOUNTS`` before anything (data, forms, uploads, analysis, approvals) is rendered. It
reuses the Phase 7 :class:`~groww_capstone.approvals.auth.OperatorAuthenticator` — PBKDF2 hashes,
server-side ``operator_sessions``, lockout after repeated failures — and the same opaque session
token key as the Approval Center, so one sign-in serves both. Approval rules are unchanged: the
Approval Center still re-resolves the token for every decision, and external actions still need
their own authorization.

``APP_ACCESS_MODE=open`` (default) keeps local development unchanged.
"""

from __future__ import annotations

import streamlit as st

from groww_capstone.approvals.auth import OperatorAuthenticator
from groww_capstone.config import AppAccessMode, Settings
from groww_capstone.errors import AppError
from groww_capstone.storage.repositories import Storage

TOKEN_KEY = "operator_token"  # shared with app/views/approval_center.py


def require_app_access(settings: Settings, storage: Storage) -> None:
    """Return when the viewer may see the app; otherwise render the sign-in gate and stop."""
    if settings.app_access_mode is AppAccessMode.OPEN:
        return
    auth = OperatorAuthenticator.from_settings(settings, storage.db)
    if not auth.configured:
        st.error("Access protection is enabled but no operator accounts are configured. "
                 "The application is unavailable until OPERATOR_ACCOUNTS is set.")
        st.stop()
    token = st.session_state.get(TOKEN_KEY)
    if token:
        try:
            auth.resolve(token)
        except AppError:
            st.session_state.pop(TOKEN_KEY, None)
            st.warning("Your session has expired. Sign in again.")
        else:
            with st.sidebar:
                if st.button("Sign out", key="app_access_sign_out"):
                    auth.logout(st.session_state.pop(TOKEN_KEY, None))
                    st.rerun()
            return
    st.title("Groww Support Intelligence")
    st.caption("Independent educational capstone prototype — not operated or endorsed by Groww. "
               "Access is restricted to signed-in operators.")
    with st.form("app_access_login"):
        who = st.text_input("Operator ID")
        pw = st.text_input("Password", type="password")
        if st.form_submit_button("Sign in", type="primary"):
            try:
                st.session_state[TOKEN_KEY] = auth.login(who, pw)
                st.rerun()
            except AppError as exc:
                st.error(exc.public_message)
    st.stop()
