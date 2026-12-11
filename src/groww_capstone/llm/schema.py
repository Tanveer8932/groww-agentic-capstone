"""Provider-compatible structured-output schemas (Phase 8.1).

Groq strict structured outputs (``strict: true``; ``openai/gpt-oss-20b`` / ``-120b``) require
every object property to be listed in ``required`` and every object to set
``additionalProperties: false``; optional values are expressed as a union with ``null``. A
Pydantic field with a default is *not* required in ``model_json_schema()``, and the provider
rejected such schemas with HTTP 400 ``invalid_request_error`` (``param=response_format``) —
the Phase 8 live-smoke root cause for ``rag_plan`` and ``reviewer_second_opinion``.

:func:`provider_schema` transforms a Pydantic JSON schema centrally:

* every property becomes required; a property that was optional becomes ``anyOf [<orig>, null]``;
* every object gets ``additionalProperties: false``;
* ``default`` keywords are dropped (the model must emit the value or ``null``).

:func:`strip_null_optionals` undoes the ``null`` convention before **local** validation: a key
that was optional in the original schema and came back ``null`` is removed so the Pydantic
default applies. Local Pydantic validation, semantic validators and privacy scans are unchanged —
the transform only makes the *request* acceptable; it never relaxes what is accepted.
"""

from __future__ import annotations

import copy
from typing import Any

_NULL = {"type": "null"}


def _is_object(node: dict[str, Any]) -> bool:
    return node.get("type") == "object" or "properties" in node


def _nullable(node: dict[str, Any]) -> dict[str, Any]:
    variants = node.get("anyOf")
    if isinstance(variants, list) and any(v == _NULL for v in variants):
        return node
    if node.get("type") == "null":
        return node
    return {"anyOf": [node, dict(_NULL)]}


def _walk(node: Any, *, names: bool = False) -> Any:
    """``names=True``: ``node`` maps property/definition NAMES to schemas (keep every key)."""
    if isinstance(node, list):
        return [_walk(n) for n in node]
    if not isinstance(node, dict):
        return node
    if names:
        return {k: _walk(v) for k, v in node.items()}
    out = {k: _walk(v, names=k in ("properties", "$defs")) for k, v in node.items()
           if k != "default"}
    if _is_object(out) and isinstance(out.get("properties"), dict):
        required = set(out.get("required", []))
        props = out["properties"]
        out["properties"] = {name: (sch if name in required else _nullable(sch))
                             for name, sch in props.items()}
        out["required"] = list(props)
        out["additionalProperties"] = False
    return out


def provider_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """A strict-mode compatible copy of ``schema`` (the input is not modified)."""
    return _walk(copy.deepcopy(schema))  # type: ignore[no-any-return]


def strict_schema_issues(schema: dict[str, Any]) -> list[str]:
    """Safe issue codes that would make a strict-mode provider reject ``schema`` (empty = ok)."""
    issues: set[str] = set()

    def visit(node: Any, names: bool = False) -> None:
        if isinstance(node, list):
            for n in node:
                visit(n)
            return
        if not isinstance(node, dict):
            return
        if names:
            for value in node.values():
                visit(value)
            return
        if "default" in node:
            issues.add("default_keyword")
        if _is_object(node) and isinstance(node.get("properties"), dict):
            if set(node["properties"]) - set(node.get("required", [])):
                issues.add("optional_property")
            if node.get("additionalProperties") is not False:
                issues.add("additional_properties_not_false")
        for key, value in node.items():
            if key != "default":
                visit(value, key in ("properties", "$defs"))

    visit(schema)
    return sorted(issues)


def _resolve(node: dict[str, Any], root: dict[str, Any]) -> dict[str, Any]:
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        target = root.get("$defs", {}).get(ref.split("/")[-1])
        if isinstance(target, dict):
            return target
    return node


def strip_null_optionals(data: Any, schema: dict[str, Any]) -> Any:
    """Remove ``null`` values for keys that are optional in the ORIGINAL ``schema``."""

    def walk(value: Any, node: dict[str, Any]) -> Any:
        node = _resolve(node, schema)
        if isinstance(value, dict) and isinstance(node.get("properties"), dict):
            required = set(node.get("required", []))
            props = node["properties"]
            return {k: (walk(v, props[k]) if k in props else v) for k, v in value.items()
                    if not (v is None and k in props and k not in required)}
        if isinstance(value, list) and isinstance(node.get("items"), dict):
            return [walk(v, node["items"]) for v in value]
        return value

    return walk(data, schema)
