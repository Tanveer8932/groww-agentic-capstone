"""Offline MCP client smoke test (Phase 7): an in-process FAKE transport that answers like the
reference ``mcp-server-4`` (initialize, tools/list, tools/call envelopes). No network, no Google
Workspace, no credentials. Results are labelled MOCKED and are never delivery evidence."""

from __future__ import annotations

import json
from typing import Any

import httpx
from pydantic import SecretStr

from groww_capstone.delivery.contract import ForbiddenToolError
from groww_capstone.delivery.mcp_client import McpClient

_TOKEN = "offline-smoke-token-not-a-secret"
_DOC = "OFFLINEsmoke" + "x" * 20


class RecordingFakeTransport:
    """In-process FAKE MCP server transport that records every outbound ``tools/call``
    (name + exact arguments) for evidence. MOCKED delivery only — never Google Workspace."""

    def __init__(self, token: str = _TOKEN) -> None:
        self.token = token
        self.calls: list[dict[str, Any]] = []
        self.requests: list[str] = []  # raw outbound bodies (for privacy scans)
        names: list[str] = []
        self._handler = _fake_handler(names, token, self)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handler)

    def client(self) -> McpClient:
        return McpClient("https://mcp.fake-transport.invalid/", SecretStr(self.token),
                         transport=self.transport(), sleep=lambda s: None)


def _fake_handler(calls: list[str], token: str = _TOKEN,
                  recorder: RecordingFakeTransport | None = None):  # type: ignore[no-untyped-def]
    def handler(request: httpx.Request) -> httpx.Response:
        if recorder is not None:
            recorder.requests.append(request.content.decode("utf-8"))
        if request.headers.get("authorization") != f"Bearer {token}":
            return httpx.Response(401, json={"error": "unauthorized"})
        msg = json.loads(request.content)
        method = msg.get("method")
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "initialize":
            result: dict[str, Any] = {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "serverInfo": {"name": "fake", "version": "0"}}
        elif method == "tools/list":
            result = {"tools": [
                {"name": "gmail_create_draft", "inputSchema": {"type": "object", "properties": {
                    "to": {"type": "array"}, "subject": {"type": "string"},
                    "body": {"type": "string"}, "bodyType": {"type": "string"}}}},
                {"name": "google_docs_append_content", "inputSchema": {
                    "type": "object", "properties": {
                        "documentId": {"type": "string"}, "content": {"type": "string"},
                        "ensureLeadingNewline": {"type": "boolean"}}}}]}
        else:
            name = msg["params"]["name"]
            calls.append(name)
            if recorder is not None:
                recorder.calls.append({"name": name, "arguments": msg["params"]["arguments"]})
            doc = msg["params"]["arguments"].get("documentId", _DOC)
            env = ({"ok": True, "action": name, "status": "appended", "documentId": doc,
                    "charactersAppended": 10} if name == "google_docs_append_content" else
                   {"ok": True, "action": name, "status": "draft_created", "draftId": "fake"})
            result = {"content": [{"type": "text", "text": json.dumps(env)}],
                      "structuredContent": env}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg.get("id"), "result": result})
    return handler


def offline_smoke() -> dict[str, Any]:
    calls: list[str] = []
    client = McpClient("https://mcp.offline-smoke.invalid/", SecretStr(_TOKEN),
                       transport=httpx.MockTransport(_fake_handler(calls)), sleep=lambda s: None)
    docs = client.call_tool("google_docs_append_content",
                            {"documentId": _DOC, "content": "Offline smoke text",
                             "ensureLeadingNewline": True}, expected_document_id=_DOC)
    draft = client.call_tool("gmail_create_draft", {"to": ["smoke@example.invalid"],
                                                    "subject": "Offline smoke", "body": "Body",
                                                    "bodyType": "text"})
    try:
        client.call_tool("gmail_send_email", {})
        send_refused = False
    except ForbiddenToolError:
        send_refused = True
    return {"label": "MOCKED offline smoke — fake in-process MCP transport; nothing was sent to "
                     "Google Workspace and this is not delivery evidence",
            "contract": client.check(),
            "docs_append": docs.outcome.value, "gmail_draft": draft.outcome.value,
            "tools_called": calls, "gmail_send_email_refused_before_io": send_refused}
