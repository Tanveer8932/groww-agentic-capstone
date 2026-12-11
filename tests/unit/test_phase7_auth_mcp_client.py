"""Phase 7 unit tests: operator authentication and the MCP client against a FAKE MCP server.

Nothing here touches the network or Google Workspace; every MCP result is mocked."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fixtures.phase7 import DOC_ID, MCP_TOKEN, MCP_URL, FakeMcpServer
from pydantic import SecretStr

from groww_capstone.approvals.auth import (
    AuthenticatedOperator,
    AuthenticationError,
    OperatorAuthenticator,
    hash_password,
    parse_operator_accounts,
    verify_password,
)
from groww_capstone.config import load_settings
from groww_capstone.delivery.contract import (
    ForbiddenToolError,
    assert_allowed,
    evaluate_tools,
    validate_arguments,
)
from groww_capstone.delivery.mcp_client import McpClient, ToolOutcome
from groww_capstone.errors import ConfigError
from groww_capstone.storage.db import Database

DOC_ARGS = {"documentId": DOC_ID, "content": "Approved pulse text", "ensureLeadingNewline": True}
DRAFT_ARGS = {"to": ["pulse-operator@example.com"], "subject": "[Draft] pulse", "body": "Body",
              "bodyType": "text"}


@pytest.fixture
def db(tmp_path: Path) -> Database:
    d = Database(tmp_path / "auth.db")
    d.migrate()
    return d


# ------------------------------------------------------------------ passwords and accounts
def test_password_hash_roundtrip_and_rejections() -> None:
    encoded = hash_password("correct-horse-battery")
    assert encoded.startswith("pbkdf2_sha256$") and "correct-horse" not in encoded
    assert verify_password("correct-horse-battery", encoded)
    assert not verify_password("wrong-password-value", encoded)
    assert not verify_password("x", "not-a-hash")
    with pytest.raises(AuthenticationError):
        hash_password("short")


def test_operator_accounts_parsing() -> None:
    h = hash_password("operator-password-1")
    accounts = parse_operator_accounts(f"alice:{h}, bob:{h}")
    assert sorted(accounts) == ["alice", "bob"] and accounts["alice"].kind == "operator"
    for bad in ("alice", f"Alice Smith:{h}", "alice:plaintext", f"alice:{h},alice:{h}"):
        with pytest.raises(AuthenticationError):
            parse_operator_accounts(bad)


def test_settings_keep_operator_accounts_secret(clean_env: Path) -> None:
    h = hash_password("operator-password-1")
    s = load_settings(operator_accounts=f"alice:{h}")
    assert s.safe_summary()["operator_accounts_set"] is True
    assert h not in repr(s) and h not in str(s.safe_summary())


def test_live_mode_requires_https_endpoint_and_token(clean_env: Path) -> None:
    with pytest.raises(ConfigError):
        load_settings(external_action_mode="live", mcp_endpoint="http://example.test/",
                      mcp_bearer_token="x" * 20)
    with pytest.raises(ConfigError):
        load_settings(external_action_mode="live", mcp_endpoint=MCP_URL)
    assert load_settings().external_action_mode.value == "disabled"  # default


# ------------------------------------------------------------------ sessions
def test_login_resolve_logout(db: Database) -> None:
    auth = OperatorAuthenticator.for_tests(db, {"alice": "alice-test-password-1"})
    token = auth.login("alice", "alice-test-password-1")
    op = auth.resolve(token)
    assert op.operator_id == "alice" and op.is_test and op.approver_id == "test-operator:alice"
    stored = db.query("SELECT token_sha256 FROM operator_sessions")[0][0]
    assert token not in stored and len(stored) == 64  # only the hash is stored
    auth.logout(token)
    with pytest.raises(AuthenticationError):
        auth.resolve(token)
    with pytest.raises(AuthenticationError):
        auth.require_active(op)


def test_wrong_password_unknown_operator_and_forged_tokens(db: Database) -> None:
    auth = OperatorAuthenticator.for_tests(db, {"alice": "alice-test-password-1"})
    for who, pw in (("alice", "wrong-password-xx"), ("mallory", "alice-test-password-1"),
                    ("", ""), ("alice; drop", "x")):
        with pytest.raises(AuthenticationError):
            auth.login(who, pw)
    for token in (None, "", "forged-token", "x" * 500):
        with pytest.raises(AuthenticationError):
            auth.resolve(token)


def test_client_cannot_construct_an_operator_identity() -> None:
    with pytest.raises(TypeError):
        AuthenticatedOperator("alice", "operator", "ses_abcdefghij", datetime.now(UTC))


def test_session_expiry(db: Database) -> None:
    clock = {"t": datetime(2026, 12, 7, 6, 0, tzinfo=UTC)}
    auth = OperatorAuthenticator.for_tests(db, {"alice": "alice-test-password-1"},
                                           now=lambda: clock["t"],
                                           session_ttl=timedelta(minutes=30))
    token = auth.login("alice", "alice-test-password-1")
    auth.resolve(token)
    clock["t"] += timedelta(minutes=31)
    with pytest.raises(AuthenticationError):
        auth.resolve(token)


def test_lockout_after_repeated_failures(db: Database) -> None:
    auth = OperatorAuthenticator.for_tests(db, {"alice": "alice-test-password-1"})
    for _ in range(5):
        with pytest.raises(AuthenticationError):
            auth.login("alice", "wrong-password-xx")
    with pytest.raises(AuthenticationError, match="Too many failed attempts"):
        auth.login("alice", "alice-test-password-1")


def test_sessions_are_immutable(db: Database) -> None:
    import sqlite3

    auth = OperatorAuthenticator.for_tests(db, {"alice": "alice-test-password-1"})
    auth.login("alice", "alice-test-password-1")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE operator_sessions SET operator_id = 'mallory'")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE operator_sessions SET expires_at = '2099-01-01T00:00:00Z'")


# ------------------------------------------------------------------ contract
def test_allowlist_rejects_send_and_unknown_tools() -> None:
    for tool in ("gmail_send_email", "drive_delete", ""):
        with pytest.raises(ForbiddenToolError):
            assert_allowed(tool)
    assert_allowed("gmail_create_draft")
    assert_allowed("google_docs_append_content")


def test_argument_schema_is_strict() -> None:
    validate_arguments("google_docs_append_content", DOC_ARGS)
    validate_arguments("gmail_create_draft", DRAFT_ARGS)
    bad = [("google_docs_append_content", {**DOC_ARGS, "tabId": "t1"}),
           ("google_docs_append_content", {**DOC_ARGS, "content": ""}),
           ("gmail_create_draft", {**DRAFT_ARGS, "cc": ["x@example.com"]}),
           ("gmail_create_draft", {**DRAFT_ARGS, "bodyType": "html"}),
           ("gmail_create_draft", {**DRAFT_ARGS, "to": []}),
           ("gmail_send_email", DRAFT_ARGS)]
    for tool, args in bad:
        with pytest.raises(ForbiddenToolError):
            validate_arguments(tool, args)


def test_contract_evaluation() -> None:
    from fixtures.phase7 import tool_schemas

    ok = evaluate_tools(tool_schemas(include_send=True))
    assert ok.compatible and ok.forbidden_tools_present == ["gmail_send_email"]
    missing = evaluate_tools(tool_schemas(drop="gmail_create_draft"))
    assert not missing.compatible and missing.missing_tools == ["gmail_create_draft"]
    broken = tool_schemas()
    broken[1]["inputSchema"]["properties"]["content"] = {"type": "number"}
    assert evaluate_tools(broken).schema_problems == ["google_docs_append_content:type:content"]


# ------------------------------------------------------------------ MCP client (mocked server)
def test_successful_docs_append_and_gmail_draft() -> None:
    server = FakeMcpServer()
    client = server.client()
    dispatched: list[bool] = []
    r = client.call_tool("google_docs_append_content", DOC_ARGS,
                         on_dispatch=lambda: dispatched.append(True), expected_document_id=DOC_ID)
    assert r.outcome is ToolOutcome.SUCCEEDED and r.status == "appended" and dispatched == [True]
    assert r.external_ref_sha256 and DOC_ID not in str(r)
    r2 = client.call_tool("gmail_create_draft", DRAFT_ARGS)
    assert r2.outcome is ToolOutcome.SUCCEEDED and r2.status == "draft_created"
    methods = [m["method"] for m in server.requests]
    assert methods.count("initialize") == 2 and methods.count("tools/list") == 2
    assert [c["params"]["name"] for c in server.tool_calls] == [
        "google_docs_append_content", "gmail_create_draft"]


def test_sse_responses_are_parsed() -> None:
    server = FakeMcpServer(sse=True)
    assert server.client().call_tool("gmail_create_draft", DRAFT_ARGS).outcome is (
        ToolOutcome.SUCCEEDED)


def test_authentication_failure_is_definite_and_never_calls_the_tool() -> None:
    server = FakeMcpServer()
    r = server.client(token="wrong-token-value-xxxxxxxx").call_tool(
        "google_docs_append_content", DOC_ARGS)
    assert r.outcome is ToolOutcome.FAILED and r.error_code == "mcp_auth_rejected"
    assert not r.dispatched and server.tool_calls == []


def test_missing_credentials_rejected_at_construction() -> None:
    with pytest.raises(ValueError):
        McpClient(MCP_URL, SecretStr(""))


def test_contract_mismatch_blocks_before_dispatch() -> None:
    server = FakeMcpServer(drop_tool="google_docs_append_content")
    r = server.client().call_tool("google_docs_append_content", DOC_ARGS)
    assert r.outcome is ToolOutcome.FAILED and r.error_code == "tool_contract_mismatch"
    assert server.tool_calls == []


def test_unapproved_tool_rejected_before_any_io() -> None:
    server = FakeMcpServer(include_send=True)
    with pytest.raises(ForbiddenToolError):
        server.client().call_tool("gmail_send_email", DRAFT_ARGS)
    assert server.requests == []


def test_handshake_retries_are_bounded_and_only_before_dispatch() -> None:
    server = FakeMcpServer(handshake_failures=2)
    assert server.client(handshake_retries=2).call_tool(
        "gmail_create_draft", DRAFT_ARGS).outcome is ToolOutcome.SUCCEEDED
    server = FakeMcpServer(handshake_failures=5)
    r = server.client(handshake_retries=2).call_tool("gmail_create_draft", DRAFT_ARGS)
    assert r.outcome is ToolOutcome.FAILED and r.error_code == "handshake_http_503"
    assert server.tool_calls == []


def test_network_failure_before_handshake_is_definite_failure() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = McpClient(MCP_URL, SecretStr(MCP_TOKEN), transport=httpx.MockTransport(refuse),
                       sleep=lambda s: None)
    r = client.call_tool("gmail_create_draft", DRAFT_ARGS)
    assert r.outcome is ToolOutcome.FAILED and not r.dispatched


@pytest.mark.parametrize(("behaviour", "outcome", "code"), [
    ("timeout_after_dispatch", ToolOutcome.UNKNOWN, "timeout_after_dispatch"),
    ("server_500", ToolOutcome.UNKNOWN, "http_500_after_dispatch"),
    ("invalid_response", ToolOutcome.UNKNOWN, "invalid_response"),
    ("connect_fail_on_call", ToolOutcome.FAILED, "connect_failed"),
    ("invalid_params", ToolOutcome.FAILED, "jsonrpc_32602"),
    ("google_auth", ToolOutcome.FAILED, "GOOGLE_AUTH_REQUIRED"),
])
def test_tools_call_outcome_classification(behaviour: str, outcome: ToolOutcome, code: str
                                           ) -> None:
    server = FakeMcpServer(behaviour=behaviour)
    r = server.client().call_tool("google_docs_append_content", DOC_ARGS)
    assert (r.outcome, r.error_code) == (outcome, code)
    # exactly one tools/call attempt (the fake records it before simulating the failure):
    # the tools/call is never retried, whatever happened
    assert len(server.tool_calls) == 1


def test_document_mismatch_is_unknown_not_success() -> None:
    server = FakeMcpServer()
    r = server.client().call_tool("google_docs_append_content", DOC_ARGS,
                                  expected_document_id="another-document-id-xxxxxxxx")
    assert r.outcome is ToolOutcome.UNKNOWN and r.error_code == "document_mismatch"
