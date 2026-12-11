"""Minimal MCP streamable-HTTP client for the reference Google Workspace MCP server (Phase 7).

Implemented on ``httpx`` (already installed) rather than adding the ``mcp`` SDK: JSON-RPC 2.0
``POST`` to the configured endpoint (the server's root URL), ``Authorization: Bearer <token>``,
``Accept: application/json, text/event-stream``. Responses may be JSON or a single SSE stream; both
are parsed. ``Mcp-Session-Id`` is echoed if the server issues one.

One call = ``initialize`` → ``notifications/initialized`` → ``tools/list`` (contract check) →
``tools/call``. Rules (adapted from ``groww-review-agent/src/groww_pulse/delivery/mcp_client.py``):

* **Allowlist and argument schema first** (:mod:`.contract`), before any network I/O.
* **Retries only before a write can have happened**: the handshake is retried (bounded) on
  connection errors, 429 and 5xx. ``tools/call`` is **never** retried (both tools are
  ``idempotentHint=false`` and the server has no idempotency key).
* **Outcome classification** of ``tools/call``: connection never opened → ``failed``
  (``connect_failed``); HTTP 401/403 → ``failed``; ``isError: true`` envelope → ``failed`` with the
  server's error code; timeout or broken connection after the request was sent, HTTP 5xx, or any
  malformed/unexpected result → ``outcome_unknown`` (the write may have happened).
* ``on_dispatch`` is called immediately before the ``tools/call`` request is sent, so the
  execution ledger can move to ``executing`` first.
* Never logs or returns raw responses, bearer tokens, document IDs or recipients: results carry
  codes, the status string and SHA-256 of external references only.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import httpx
from pydantic import SecretStr

from groww_capstone.delivery.contract import (
    EXPECTED_STATUS,
    GOOGLE_AUTH_CODES,
    ContractReport,
    evaluate_tools,
    validate_arguments,
)
from groww_capstone.models.common import sha256_text

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "groww-agentic-capstone", "version": "0.7.0"}
_SAFE_CODE = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789")


class ToolOutcome(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"  # the server definitely did not perform the write
    UNKNOWN = "outcome_unknown"  # the write may or may not have happened


@dataclass(frozen=True)
class ToolCallResult:
    tool: str
    outcome: ToolOutcome
    dispatched: bool
    status: str | None = None
    error_code: str | None = None
    retryable: bool | None = None
    external_ref_sha256: str | None = None
    characters_appended: int | None = None
    contract: ContractReport | None = field(default=None, compare=False)

    @property
    def google_auth_failure(self) -> bool:
        return self.error_code in GOOGLE_AUTH_CODES


class _Handshake(Exception):
    def __init__(self, code: str, transient: bool = False) -> None:
        super().__init__(code)
        self.code, self.transient = code, transient


def _safe_code(value: object) -> str:
    text = str(value or "").upper()[:48]
    return text if text and set(text) <= _SAFE_CODE else "UNRECOGNIZED_ERROR"


class McpClient:
    """Client for one MCP endpoint. ``transport`` lets tests inject a fake server."""

    def __init__(self, endpoint: str, token: SecretStr, *, timeout: float = 30.0,
                 connect_timeout: float = 5.0, handshake_retries: int = 2,
                 backoff_seconds: float = 0.5, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if not isinstance(token, SecretStr) or not token.get_secret_value():
            raise ValueError("an MCP bearer token is required")
        self.endpoint = endpoint
        self._token = token
        self._timeout = httpx.Timeout(timeout, connect=connect_timeout)
        self._retries = handshake_retries
        self._backoff = backoff_seconds
        self._transport = transport
        self._sleep = sleep
        self._next_id = 0

    # ------------------------------------------------------------------ wire
    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=self._timeout, follow_redirects=False,
                            transport=self._transport,
                            headers={"Authorization": f"Bearer {self._token.get_secret_value()}",
                                     "Content-Type": "application/json",
                                     "Accept": "application/json, text/event-stream",
                                     "MCP-Protocol-Version": PROTOCOL_VERSION})

    def _rpc(self, method: str, params: dict[str, Any] | None = None, *,
             notification: bool = False) -> dict[str, Any]:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notification:
            self._next_id += 1
            msg["id"] = self._next_id
        return msg

    @staticmethod
    def _parse(response: httpx.Response, request_id: int | None) -> dict[str, Any] | None:
        ctype = response.headers.get("content-type", "")
        messages: list[Any] = []
        if "text/event-stream" in ctype:
            for block in response.text.split("\n\n"):
                data = "\n".join(line[5:].lstrip() for line in block.splitlines()
                                 if line.startswith("data:"))
                if data:
                    try:
                        messages.append(json.loads(data))
                    except ValueError:
                        continue
        elif response.content:
            try:
                parsed = response.json()
            except ValueError:
                return None
            messages = parsed if isinstance(parsed, list) else [parsed]
        for m in messages:
            if isinstance(m, dict) and m.get("id") == request_id and (
                    "result" in m or "error" in m):
                return m
        return None

    def _post(self, http: httpx.Client, message: dict[str, Any],
              session: dict[str, str]) -> httpx.Response:
        headers = {"Mcp-Session-Id": session["id"]} if session.get("id") else {}
        return http.post(self.endpoint, content=json.dumps(message), headers=headers)

    # ------------------------------------------------------------------ handshake
    def _handshake(self, http: httpx.Client, session: dict[str, str]) -> ContractReport:
        attempt = 0
        while True:
            try:
                return self._handshake_once(http, session)
            except _Handshake as exc:
                if exc.transient and attempt < self._retries:
                    attempt += 1
                    self._sleep(self._backoff * attempt)
                    continue
                raise

    def _handshake_once(self, http: httpx.Client, session: dict[str, str]) -> ContractReport:
        def call(message: dict[str, Any]) -> dict[str, Any]:
            try:
                resp = self._post(http, message, session)
            except httpx.TransportError:
                raise _Handshake("handshake_transport_error", transient=True) from None
            if resp.status_code in (401, 403):
                raise _Handshake("mcp_auth_rejected")
            if resp.status_code == 429 or resp.status_code >= 500:
                raise _Handshake(f"handshake_http_{resp.status_code}", transient=True)
            if resp.status_code >= 400:
                raise _Handshake(f"handshake_http_{resp.status_code}")
            if resp.headers.get("mcp-session-id"):
                session["id"] = resp.headers["mcp-session-id"][:200]
            if "id" not in message:
                return {}
            parsed = self._parse(resp, message["id"])
            if parsed is None or "error" in parsed or not isinstance(parsed.get("result"), dict):
                raise _Handshake("handshake_invalid_response")
            return parsed["result"]

        init = call(self._rpc("initialize", {"protocolVersion": PROTOCOL_VERSION,
                                             "capabilities": {}, "clientInfo": CLIENT_INFO}))
        if not isinstance(init.get("protocolVersion"), str):
            raise _Handshake("handshake_invalid_response")
        call(self._rpc("notifications/initialized", notification=True))
        listed = call(self._rpc("tools/list", {}))
        tools = listed.get("tools")
        if not isinstance(tools, list):
            raise _Handshake("handshake_invalid_response")
        report = evaluate_tools(tools)
        if not report.compatible:
            raise _Handshake("tool_contract_mismatch")
        return report

    def check(self) -> dict[str, Any]:
        """Handshake + ``tools/list`` contract only (no tool call)."""
        session: dict[str, str] = {}
        try:
            with self._client() as http:
                report = self._handshake(http, session)
        except _Handshake as exc:
            return {"healthy": False, "error_code": exc.code}
        return {"healthy": True, "observed_tools": report.observed_tools,
                "forbidden_tools_present": report.forbidden_tools_present}

    # ------------------------------------------------------------------ tools/call
    def call_tool(self, tool: str, arguments: Mapping[str, Any], *,
                  on_dispatch: Callable[[], None] | None = None,
                  expected_document_id: str | None = None) -> ToolCallResult:
        validate_arguments(tool, arguments)  # allowlist + strict schema, before any I/O
        session: dict[str, str] = {}
        with self._client() as http:
            try:
                contract = self._handshake(http, session)
            except _Handshake as exc:
                return ToolCallResult(tool, ToolOutcome.FAILED, False, error_code=exc.code)
            message = self._rpc("tools/call", {"name": tool, "arguments": dict(arguments)})
            if on_dispatch is not None:
                on_dispatch()
            try:
                resp = self._post(http, message, session)
            except (httpx.ConnectError, httpx.ConnectTimeout):  # request never reached the server
                return ToolCallResult(tool, ToolOutcome.FAILED, True, error_code="connect_failed",
                                      contract=contract)
            except httpx.TimeoutException:
                return ToolCallResult(tool, ToolOutcome.UNKNOWN, True,
                                      error_code="timeout_after_dispatch", contract=contract)
            except httpx.TransportError:
                return ToolCallResult(tool, ToolOutcome.UNKNOWN, True,
                                      error_code="transport_error_after_dispatch",
                                      contract=contract)
        return self._classify(tool, resp, message["id"], contract, expected_document_id)

    def _classify(self, tool: str, resp: httpx.Response, request_id: int,
                  contract: ContractReport, expected_document_id: str | None) -> ToolCallResult:
        def unknown(code: str) -> ToolCallResult:
            return ToolCallResult(tool, ToolOutcome.UNKNOWN, True, error_code=code,
                                  contract=contract)

        if resp.status_code in (401, 403):
            return ToolCallResult(tool, ToolOutcome.FAILED, True, error_code="mcp_auth_rejected",
                                  contract=contract)
        if resp.status_code >= 500:
            return unknown(f"http_{resp.status_code}_after_dispatch")
        if resp.status_code >= 400:
            return ToolCallResult(tool, ToolOutcome.FAILED, True,
                                  error_code=f"http_{resp.status_code}", contract=contract)
        parsed = self._parse(resp, request_id)
        if parsed is None:
            return unknown("invalid_response")
        if "error" in parsed:  # JSON-RPC error: params rejected before the handler ran
            err = parsed["error"] if isinstance(parsed["error"], dict) else {}
            if err.get("code") in (-32602, -32601, -32600):
                return ToolCallResult(tool, ToolOutcome.FAILED, True,
                                      error_code=f"jsonrpc_{abs(int(err['code']))}",
                                      contract=contract)
            return unknown("jsonrpc_error")
        result = parsed.get("result")
        if not isinstance(result, dict):
            return unknown("invalid_response")
        payload = result.get("structuredContent")
        if not isinstance(payload, dict):
            for item in result.get("content") or []:
                if isinstance(item, dict) and item.get("type") == "text":
                    try:
                        candidate = json.loads(item.get("text") or "")
                    except ValueError:
                        continue
                    if isinstance(candidate, dict):
                        payload = candidate
                        break
        if result.get("isError") is True:
            error = payload.get("error") if isinstance(payload, dict) else None
            error = error if isinstance(error, dict) else {}
            retry = error.get("retryable")
            return ToolCallResult(tool, ToolOutcome.FAILED, True,
                                  error_code=_safe_code(error.get("code") or "TOOL_ERROR"),
                                  retryable=retry if isinstance(retry, bool) else None,
                                  contract=contract)
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            return unknown("invalid_response")
        if payload.get("action") not in (None, tool):
            return unknown("result_for_other_tool")
        if payload.get("status") != EXPECTED_STATUS[tool]:
            return unknown("unexpected_status")
        if (expected_document_id is not None and "documentId" in payload
                and payload["documentId"] != expected_document_id):
            return unknown("document_mismatch")
        ref = payload.get("draftId") or payload.get("revisionId") or payload.get("documentId")
        chars = payload.get("charactersAppended")
        return ToolCallResult(tool, ToolOutcome.SUCCEEDED, True, status=payload["status"],
                              external_ref_sha256=sha256_text(str(ref)) if ref else None,
                              characters_appended=chars if isinstance(chars, int) else None,
                              contract=contract)
