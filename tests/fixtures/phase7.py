"""Phase 7 fixtures: isolated test operators, the approval service over the Phase 6 loops, and a
FAKE MCP server (httpx transport) that mimics the reference ``mcp-server-4`` contract.

Everything here is a TEST: test-operator approvals are not production human approvals, and the fake
MCP server is mocked delivery — never Google Workspace."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fixtures.phase6 import KYC_DOCS_PARAPHRASES, Loops, build_loops
from pydantic import SecretStr

from groww_capstone.approvals.auth import AuthenticatedOperator, OperatorAuthenticator
from groww_capstone.approvals.service import ApprovalService
from groww_capstone.approvals.validation import EvidenceEnvironment
from groww_capstone.config import load_settings
from groww_capstone.delivery.gateway import DeliveryGateway
from groww_capstone.delivery.mcp_client import McpClient
from groww_capstone.models.enums import TargetType
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import utc_now

PASSWORDS = {"alice": "alice-test-password-1", "bob": "bob-test-password-22"}
DOC_ID = "DOCtest" + "x" * 30  # synthetic Google Doc ID (fake)
RECIPIENT = "pulse-operator@example.com"  # synthetic configured recipient (fake)
MCP_URL = "https://mcp.test.invalid/"
MCP_TOKEN = "test-bearer-token-not-real-0123456789"


def tool_schemas(include_send: bool = False, drop: str | None = None) -> list[dict[str, Any]]:
    email = {"type": "object", "properties": {
        "to": {"type": "array", "items": {"type": "string"}}, "cc": {"type": "array"},
        "bcc": {"type": "array"}, "subject": {"type": "string"}, "body": {"type": "string"},
        "bodyType": {"type": "string", "enum": ["text", "html"]}},
        "required": ["to", "subject", "body"], "additionalProperties": False}
    tools = [
        {"name": "gmail_create_draft", "inputSchema": email},
        {"name": "google_docs_append_content", "inputSchema": {"type": "object", "properties": {
            "documentId": {"type": "string"}, "content": {"type": "string"},
            "tabId": {"type": "string"}, "ensureLeadingNewline": {"type": "boolean"}},
            "required": ["documentId", "content"], "additionalProperties": False}},
    ]
    if include_send:
        tools.append({"name": "gmail_send_email", "inputSchema": email})
    return [t for t in tools if t["name"] != drop]


@dataclass
class FakeMcpServer:
    """Records every request; ``behaviour`` controls the ``tools/call`` answer."""

    behaviour: str = "ok"
    token: str = MCP_TOKEN
    sse: bool = False
    include_send: bool = False
    drop_tool: str | None = None
    requests: list[dict[str, Any]] = field(default_factory=list)
    handshake_failures: int = 0  # transient 503s before the handshake succeeds

    @property
    def tool_calls(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r.get("method") == "tools/call"]

    def _reply(self, payload: dict[str, Any], status: int = 200) -> httpx.Response:
        if self.sse:
            return httpx.Response(status, text=f"event: message\ndata: {json.dumps(payload)}\n\n",
                                  headers={"content-type": "text/event-stream"})
        return httpx.Response(status, json=payload)

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != f"Bearer {self.token}":
            return httpx.Response(401, json={"error": "unauthorized"})
        msg = json.loads(request.content)
        self.requests.append(msg)
        method = msg.get("method")
        if method == "initialize":
            if self.handshake_failures > 0:
                self.handshake_failures -= 1
                return httpx.Response(503)
            return self._reply({"jsonrpc": "2.0", "id": msg["id"], "result": {
                "protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                "serverInfo": {"name": "google-workspace-mcp-server", "version": "1.0.0"}}})
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "tools/list":
            return self._reply({"jsonrpc": "2.0", "id": msg["id"], "result": {
                "tools": tool_schemas(self.include_send, self.drop_tool)}})
        if method == "tools/call":
            return self._tool(msg)
        return self._reply({"jsonrpc": "2.0", "id": msg["id"],
                            "error": {"code": -32601, "message": "Method not found"}})

    def _tool(self, msg: dict[str, Any]) -> httpx.Response:
        name, args = msg["params"]["name"], msg["params"]["arguments"]
        b = self.behaviour
        if b == "timeout_after_dispatch":
            raise httpx.ReadTimeout("simulated timeout after the request was sent")
        if b == "connect_fail_on_call":
            raise httpx.ConnectError("simulated connection failure")
        if b == "server_500":
            return httpx.Response(500, json={"error": "Internal server error"})
        if b == "invalid_response":
            return self._reply({"jsonrpc": "2.0", "id": msg["id"], "result": {"content": []}})
        if b == "invalid_params":
            return self._reply({"jsonrpc": "2.0", "id": msg["id"],
                                "error": {"code": -32602, "message": "Invalid params"}})
        if b in ("google_auth", "token_refresh_failed"):
            code = ("GOOGLE_AUTH_REQUIRED" if b == "google_auth"
                    else "GOOGLE_TOKEN_REFRESH_FAILED")  # mcp-server-4 src/errors/codes.ts
            env = {"ok": False, "action": name, "error": {
                "code": code, "message": "Google authorization failed.", "retryable": False}}
            return self._reply({"jsonrpc": "2.0", "id": msg["id"], "result": {
                "content": [{"type": "text", "text": json.dumps(env)}],
                "structuredContent": env, "isError": True}})
        if name == "google_docs_append_content":
            env = {"ok": True, "action": name, "status": "appended",
                   "documentId": args["documentId"],
                   "charactersAppended": len(args["content"]) + 1, "revisionId": "rev-fake-1"}
        else:
            env = {"ok": True, "action": name, "status": "draft_created",
                   "draftId": "r-fake-draft-1", "threadId": "t-fake-1"}
        return self._reply({"jsonrpc": "2.0", "id": msg["id"], "result": {
            "content": [{"type": "text", "text": json.dumps(env)}], "structuredContent": env}})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def client(self, token: str | None = None, **kw: Any) -> McpClient:
        return McpClient(MCP_URL, SecretStr(token or self.token), transport=self.transport(),
                         sleep=lambda s: None, **kw)


def phase7_settings(mode: str = "live", **kw: Any):  # type: ignore[no-untyped-def]
    values: dict[str, Any] = {"external_action_mode": mode, "mcp_endpoint": MCP_URL,
                              "mcp_bearer_token": MCP_TOKEN, "google_docs_document_id": DOC_ID,
                              "gmail_draft_recipients": RECIPIENT}
    values.update(kw)
    return load_settings(**values)


def evidence_env(loops: Loops) -> EvidenceEnvironment:
    c = loops.corpus
    return EvidenceEnvironment(registry=c.registry,
                               source_meta={s["source_id"]: s for s in c.index.manifest["sources"]},
                               chunks=tuple(c.index.chunks), now=utc_now(), freshness_days=30)


@dataclass
class Approvals:
    loops: Loops
    storage: Storage
    auth: OperatorAuthenticator
    service: ApprovalService
    run_id: str
    explainer_id: str
    server: FakeMcpServer
    settings: Any
    gateway: DeliveryGateway

    def login(self, who: str = "alice") -> AuthenticatedOperator:
        return self.auth.resolve(self.auth.login(who, PASSWORDS[who]))

    def approve(self, op: AuthenticatedOperator, t: TargetType, tid: str) -> str:
        p = self.service.preview(op, t, tid)
        assert p.approval_id is not None, p.blockers
        return self.service.approve(op, t, tid, approval_id=p.approval_id,
                                    expected_revision=p.snapshot.revision,
                                    expected_sha256=p.snapshot.content_sha256)

    def gateway_for(self, settings: Any, server: FakeMcpServer | None = None) -> DeliveryGateway:
        srv = server or self.server
        return DeliveryGateway(self.service, settings, client_factory=lambda: srv.client())


def build_approvals(tmp_path: Path, storage: Storage, *, mode: str = "live",
                    settings_factory: Callable[..., Any] = phase7_settings) -> Approvals:
    loops = build_loops(tmp_path, storage)
    for q in KYC_DOCS_PARAPHRASES[:5]:
        loops.ask(q)
    out = loops.run_week()
    eid = storage.weekly.list_explainers()[0]["explainer_id"]
    auth = OperatorAuthenticator.for_tests(storage.db, PASSWORDS)
    svc = ApprovalService(storage, auth, evidence=lambda: evidence_env(loops),
                          allow_test_operators=True)
    server = FakeMcpServer()
    settings = settings_factory(mode)
    gw = DeliveryGateway(svc, settings, client_factory=lambda: server.client())
    return Approvals(loops, storage, auth, svc, out.run_id, eid, server, settings, gw)


def table_digest(storage: Storage, table: str, where: str = "", params: tuple[Any, ...] = ()
                 ) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in storage.db.query(
        f"SELECT * FROM {table} {where} ORDER BY 1, 2", params)]  # noqa: S608
