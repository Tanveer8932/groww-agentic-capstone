"""MCP tool contract of the reference Google Workspace MCP server (``../mcp-server-4``, read-only).

Inspected in Phase 7 (source: ``src/mcp/tools/registry.ts``, ``src/validation/schemas.ts``,
``src/errors/*.ts``, ``src/http/*.ts``, ``src/mcp/server.ts``):

* Transport: MCP **streamable HTTP**, JSON-RPC 2.0 ``POST`` to the server **root path** ``/``
  (``GET /`` and ``GET /health`` are plain HTTP routes, not health signals). The SDK v2 handler
  serves 2025-era clients statelessly. Bearer auth on every MCP request (server stores SHA-256
  hashes only); missing/invalid token → HTTP 401 ``{"error":"unauthorized"}``.
* Tools (default ``ENABLED_TOOLS``): ``gmail_create_draft`` and ``google_docs_append_content``.
  ``gmail_send_email`` exists but is opt-in on the server — this application never calls it.
* Input schemas are zod ``.strict()`` objects: unknown fields are rejected, so **no idempotency key
  can be passed**; both write tools declare ``idempotentHint: false``.
* Result envelope (``structuredContent`` and the JSON text content):
  success ``{"ok": true, "action", "status": "appended"|"draft_created", ...}``;
  failure ``{"ok": false, "action", "error": {"code", "message", "retryable"}}`` with
  ``isError: true``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from groww_capstone.errors import AppError
from groww_capstone.models.enums import ActionType

DOC_APPEND_TOOL = "google_docs_append_content"
DRAFT_TOOL = "gmail_create_draft"
SEND_TOOL = "gmail_send_email"

#: The only tools this application may ever call (explicit allowlist).
ALLOWED_TOOLS: frozenset[str] = frozenset({DOC_APPEND_TOOL, DRAFT_TOOL})
FORBIDDEN_TOOLS: frozenset[str] = frozenset({SEND_TOOL})

TOOL_FOR_ACTION: Mapping[ActionType, str] = {
    ActionType.GOOGLE_DOCS_APPEND: DOC_APPEND_TOOL,
    ActionType.GMAIL_CREATE_DRAFT: DRAFT_TOOL,
}
EXPECTED_STATUS: Mapping[str, str] = {DOC_APPEND_TOOL: "appended", DRAFT_TOOL: "draft_created"}

#: Exact argument keys we send (all accepted by the server's strict schemas).
ARGUMENT_KEYS: Mapping[str, frozenset[str]] = {
    DOC_APPEND_TOOL: frozenset({"documentId", "content", "ensureLeadingNewline"}),
    DRAFT_TOOL: frozenset({"to", "subject", "body", "bodyType"}),
}
#: Inputs each allowed tool must declare in ``tools/list``, with the JSON-schema type relied on.
REQUIRED_INPUTS: Mapping[str, Mapping[str, str]] = {
    DOC_APPEND_TOOL: {"documentId": "string", "content": "string"},
    DRAFT_TOOL: {"to": "array", "subject": "string", "body": "string"},
}
#: Server error codes (src/errors/codes.ts) that mean its own Google authorization is broken.
GOOGLE_AUTH_CODES = frozenset({"AUTH_NOT_CONFIGURED", "GOOGLE_AUTH_REQUIRED",
                               "GOOGLE_TOKEN_REFRESH_FAILED", "INSUFFICIENT_SCOPE"})

_REAUTH = ("Re-authorize the MCP server's Google account (docs/live-integration-setup.md, "
           "'Google OAuth recovery'), confirm with `approvals mcp-smoke --check-endpoint "
           "--confirm-network`, and only then start a new, deliberate attempt. Nothing is retried "
           "automatically.")
#: Operator guidance per error code (Phase 8.1). Fixed, code-controlled text only.
EXECUTION_GUIDANCE: Mapping[str, str] = {
    "GOOGLE_TOKEN_REFRESH_FAILED": (
        "The MCP server could not refresh its Google OAuth token (the stored refresh token was "
        "rejected, e.g. expired or revoked). The server stops before calling the Google API, so "
        "nothing was written. " + _REAUTH),
    "GOOGLE_AUTH_REQUIRED": (
        "The MCP server has no stored Google authorization, so nothing was written. " + _REAUTH),
    "AUTH_NOT_CONFIGURED": (
        "The MCP server's Google OAuth client is not configured, so nothing was written. "
        + _REAUTH),
    "INSUFFICIENT_SCOPE": (
        "The MCP server's Google authorization lacks the Docs or Gmail scope, so nothing was "
        "written. " + _REAUTH),
    "mcp_auth_rejected": (
        "The MCP server rejected this application's bearer token (MCP_BEARER_TOKEN). Nothing "
        "was written. Check the token configuration; do not retry until the handshake passes."),
    "duplicate_execution_refused": (
        "Refused: another execution of this authorization is in progress or has already "
        "succeeded or has an unknown outcome. Nothing new was sent. The table shows the current "
        "ledger state."),
}


def execution_guidance(error_code: str | None) -> str | None:
    """Actionable, fixed operator guidance for a ledger or refusal code (``None`` if none)."""
    return EXECUTION_GUIDANCE.get(error_code) if error_code else None


class ForbiddenToolError(AppError):
    public_message = "This MCP tool is not allowed."


def assert_allowed(tool: str) -> None:
    if tool not in ALLOWED_TOOLS:
        raise ForbiddenToolError()


def validate_arguments(tool: str, arguments: Mapping[str, Any]) -> None:
    """Our side of the strict request schema (before any I/O)."""
    assert_allowed(tool)
    if set(arguments) != ARGUMENT_KEYS[tool]:
        raise ForbiddenToolError("The MCP tool arguments do not match the allowed schema.")
    if tool == DOC_APPEND_TOOL:
        ok = (isinstance(arguments["documentId"], str) and arguments["documentId"]
              and isinstance(arguments["content"], str) and arguments["content"]
              and isinstance(arguments["ensureLeadingNewline"], bool))
    else:
        ok = (isinstance(arguments["to"], list) and arguments["to"]
              and all(isinstance(x, str) and x for x in arguments["to"])
              and isinstance(arguments["subject"], str) and arguments["subject"]
              and isinstance(arguments["body"], str) and arguments["body"]
              and arguments["bodyType"] == "text")
    if not ok:
        raise ForbiddenToolError("The MCP tool arguments do not match the allowed schema.")


@dataclass
class ContractReport:
    observed_tools: list[str]
    missing_tools: list[str] = field(default_factory=list)
    schema_problems: list[str] = field(default_factory=list)
    forbidden_tools_present: list[str] = field(default_factory=list)

    @property
    def compatible(self) -> bool:
        return not self.missing_tools and not self.schema_problems


def _schema_type(prop: Mapping[str, Any]) -> str | None:
    value = prop.get("type")
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        non_null = [v for v in value if v != "null"]
        return non_null[0] if len(non_null) == 1 else None
    return None


def evaluate_tools(tools: Iterable[Mapping[str, Any]]) -> ContractReport:
    """Compare a ``tools/list`` result with :data:`REQUIRED_INPUTS` (adapted from
    ``groww-review-agent/src/groww_pulse/delivery/contract.py``)."""
    by_name = {str(t.get("name")): t for t in tools if isinstance(t, Mapping)}
    report = ContractReport(observed_tools=sorted(by_name))
    report.forbidden_tools_present = sorted(FORBIDDEN_TOOLS & by_name.keys())
    for tool, required in REQUIRED_INPUTS.items():
        spec = by_name.get(tool)
        if spec is None:
            report.missing_tools.append(tool)
            continue
        schema = spec.get("inputSchema") or {}
        props = schema.get("properties") or {} if isinstance(schema, Mapping) else {}
        for name, expected in required.items():
            prop = props.get(name)
            if not isinstance(prop, Mapping):
                report.schema_problems.append(f"{tool}:missing:{name}")
            elif _schema_type(prop) != expected:
                report.schema_problems.append(f"{tool}:type:{name}")
    return report
