"""Phase 10: application-wide access protection (``APP_ACCESS_MODE=operator``).

Runs the real application shell (``app/streamlit_app.py``) with AppTest against a temporary
runtime. ``dana`` exists only in this temporary runtime. Nothing reaches the network.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from groww_capstone.approvals.auth import hash_password
from groww_capstone.config import AppAccessMode, load_settings

SHELL = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"
PW = "dana-access-password-1"


def _shell():  # type: ignore[no-untyped-def]
    from streamlit.testing.v1 import AppTest

    return AppTest.from_file(str(SHELL), default_timeout=180)


def _text(at) -> str:  # type: ignore[no-untyped-def]
    parts = []
    for group in ("title", "subheader", "header", "markdown", "caption", "info", "warning",
                  "error", "success", "exception"):
        parts += [str(e.value) for e in getattr(at, group)]
    parts += [f"{m.label} {m.value}" for m in at.metric]
    return "\n".join(parts)


@pytest.fixture
def protected(clean_env: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("APP_ACCESS_MODE", "operator")
    monkeypatch.setenv("OPERATOR_ACCOUNTS", f"dana:{hash_password(PW, iterations=100_000)}")
    return clean_env


def test_default_access_mode_is_open(clean_env: Path) -> None:
    assert load_settings().app_access_mode is AppAccessMode.OPEN


def test_open_mode_renders_overview_without_sign_in(clean_env: Path) -> None:
    at = _shell().run()
    assert not at.exception
    assert "Access is restricted" not in _text(at)
    assert len(at.metric) > 0  # Overview counts rendered


def test_protected_mode_shows_only_the_sign_in_gate(protected: Path) -> None:
    at = _shell().run()
    assert not at.exception
    assert "Access is restricted to signed-in operators" in _text(at)
    assert len(at.metric) == 0          # no internal data rendered
    assert len(at.text_input) == 2      # operator ID + password only
    assert not any("question" in (t.label or "").lower() for t in at.text_area)


def test_protected_mode_rejects_wrong_password(protected: Path) -> None:
    at = _shell().run()
    at.text_input[0].input("dana")
    at.text_input[1].input("wrong-password-xyz")
    at.button[0].click().run()
    assert not at.exception
    assert "Access is restricted to signed-in operators" in _text(at)
    assert len(at.error) >= 1
    assert "wrong-password-xyz" not in _text(at)
    assert len(at.metric) == 0


def test_protected_mode_signs_in_and_renders_overview(protected: Path) -> None:
    at = _shell().run()
    at.text_input[0].input("dana")
    at.text_input[1].input(PW)
    at.button[0].click().run()
    assert not at.exception
    assert "Access is restricted" not in _text(at)
    assert len(at.metric) > 0
    assert at.session_state["operator_token"]
    assert PW not in _text(at)


def test_protected_mode_without_accounts_fails_closed(clean_env: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ACCESS_MODE", "operator")
    at = _shell().run()
    assert not at.exception
    assert "no operator accounts are configured" in _text(at)
    assert len(at.metric) == 0
    assert len(at.text_input) == 0


def test_forged_session_token_is_refused(protected: Path) -> None:
    at = _shell()
    at.session_state["operator_token"] = "forged-token-value"
    at.run()
    assert not at.exception
    assert "Access is restricted to signed-in operators" in _text(at)
    assert len(at.metric) == 0
