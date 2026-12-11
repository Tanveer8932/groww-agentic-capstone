"""External delivery via MCP (implemented, Phase 7).

* :mod:`.contract` — tool allowlist (Docs append, Gmail draft; never send) and the inspected
  ``mcp-server-4`` contract.
* :mod:`.mcp_client` — minimal streamable-HTTP JSON-RPC client (handshake retries only; never
  retries ``tools/call``).
* :mod:`.payloads` — exact Docs/Gmail payloads, trusted destinations, package manifests.
* :mod:`.gateway` — the only caller of MCP tools: separate action authorizations, re-validation
  before dispatch, the ``external_executions`` ledger, dry-run, unknown-outcome reconciliation.

``EXTERNAL_ACTION_MODE`` defaults to ``disabled``.
"""
