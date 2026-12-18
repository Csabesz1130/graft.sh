"""Bind a narrow, local JSON Schema subset to the billing tool and account interfaces."""
from __future__ import annotations

import datetime as dt
import math
from typing import Any

from graft.rail_policy import RailError

MONEY = ("refund_invoice", "issue_credit")
CLOSE = ("close_no_action", "close_ticket")
TOOLS = {
    "refund_invoice": {"invoice_id": "string", "amount": "number"},
    "issue_credit": {"invoice_id": "string", "amount": "number"},
    "change_plan": {"plan": "string", "when": "string"},
    "cancel_subscription": {"when": "string"},
    "close_no_action": {"reason_code": "string"},
    "close_ticket": {"resolution": "string"},
}
STATE = {
    "today": "string", "plan": "string", "prices_cents": "object", "given_cents": "integer",
    "reserved_cents": "integer", "changed": "boolean", "pending_action": "string", "invoices": "object",
    "customer_withdrew": "boolean",
}
INVOICE = {
    "period": "string", "kind": "string", "date": "string", "plan": "string", "seats": "integer",
    "paid": "boolean", "disputed": "boolean", "amount_cents": "integer",
    "credited_cents": "integer", "refunded_cents": "integer",
}
PENDING = {"none", "cancel_subscription", "change_plan", "update_seats", "security", "lookup"}
REASONS = {"no_action_needed", "outside_refund_window", "information_only", "policy_does_not_allow",
           "nothing_to_change", "customer_withdrew"}


def _object(value: Any, label: str) -> dict:
    if not isinstance(value, dict):
        raise RailError(f"{label} must be an object")
    return value


def _resolve(root, item, path):
    """Expand only local JSON pointers and reject cycles. Never open a URL or file from a schema."""
    item = _object(item, "schema")
    if "$ref" not in item:
        return item, path
    ref = item["$ref"]
    if len(item) != 1 or not isinstance(ref, str) or not ref.startswith("#/") or ref in path or len(path) > 10:
        raise RailError("expected an acyclic, local $ref with no siblings")
    target = root
    for part in ref[2:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(target, dict) or key not in target:
            raise RailError(f"unresolved local reference {ref!r}")
        target = target[key]
    return _resolve(root, target, (*path, ref))


def _normalize(root, raw, path=(), depth=0):
    """Retain the constraints that the interpreter actually checks. Reject unsupported restrictions."""
    node, path = _resolve(root, raw, path)
    kind = node.get("type")
    if depth > 4 or kind not in ("object", "integer", "number", "string", "boolean"):
        raise RailError("unsupported schema depth or type")
    meta = {"$schema", "$defs", "definitions", "title", "description", "example", "examples", "type"}
    result = {"type": kind}
    if kind == "object":
        meta.update(("properties", "required", "additionalProperties"))
        props = _object(node.get("properties", {}), "properties")
        required = node.get("required", [])
        if (not isinstance(required, list) or not all(isinstance(k, str) and k in props for k in required)
                or len(required) != len(set(required)) or len(props) > 32):
            raise RailError("invalid or overly broad object schema")
        extra = node.get("additionalProperties", False)
        if isinstance(extra, dict) and not props:
            result["additionalProperties"] = _normalize(root, extra, path, depth + 1)
        elif extra is not False:
            raise RailError("untyped additional properties are unsupported")
        result["properties"] = {k: _normalize(root, v, path, depth + 1) for k, v in props.items()}
        result["required"] = sorted(required)
    if kind == "string":
        meta.update(("enum", "format"))
        if "enum" in node:
            vals = node["enum"]
            if not isinstance(vals, list) or not vals or not all(isinstance(v, str) and v.strip() for v in vals):
                raise RailError("expected a nonempty string enum")
            result["enum"] = sorted(set(vals))
        if "format" in node:
            if node["format"] != "date":
                raise RailError("only ISO date format is supported")
            result["format"] = "date"
    if kind in ("integer", "number"):
        for bound in ("minimum", "maximum"):
            meta.add(bound)
            if bound in node:
                if type(node[bound]) not in (int, float):
                    raise RailError(f"numeric {bound} required")
                result[bound] = node[bound]
    if unknown := set(node) - meta:
        raise RailError(f"unsupported schema keywords: {sorted(unknown)}")
    return result


def _entries(doc):
    if isinstance(doc, dict) and "openapi" in doc:
        if not str(doc["openapi"]).startswith("3."):
            raise RailError("expected OpenAPI 3")
        for raw in _object(doc.get("paths"), "OpenAPI paths").values():
            path, _ = _resolve(doc, raw, ())
            for method, raw_op in path.items():
                if method not in ("get", "post", "put", "patch", "delete"):
                    continue
                op = _object(raw_op, "operation")
                name = op.get("operationId")
                if name not in TOOLS:
                    raise RailError(f"unsupported operation {name!r}, supply only billing operations")
                if path.get("parameters") or op.get("parameters"):
                    raise RailError("use a JSON body for all billing arguments")
                body, _ = _resolve(doc, op.get("requestBody"), ())
                content = _object(body.get("content"), "requestBody.content")
                if set(content) != {"application/json"}:
                    raise RailError("only application/json request bodies are supported")
                yield name, _object(content["application/json"], "JSON media type").get("schema"), doc
        return
    if isinstance(doc, dict):
        doc = _object(doc.get("result", doc), "MCP result").get("tools")
    if not isinstance(doc, list):
        raise RailError("expected MCP tools, function tools or OpenAPI 3 paths")
    for item in doc:
        item = _object(item, "tool")
        spec = _object(item.get("function", item), "function")
        schema = spec.get("inputSchema", spec.get("parameters"))
        yield spec.get("name"), schema, schema


def _bind(schema: dict, fields: dict, label: str, *, state=False):
    if schema["type"] != "object":
        raise RailError(f"{label} requires an object")
    for field, expected in fields.items():
        if schema["properties"].get(field, {}).get("type") != expected:
            raise RailError(f"{label}.{field} requires {expected}")
        if state and field not in schema["required"]:
            raise RailError(f"{label}.{field} must be required")


def bind_tools(doc: Any) -> dict:
    contracts = {}
    for name, raw, root in _entries(doc):
        if not isinstance(name, str) or name not in TOOLS or name in contracts:
            raise RailError(f"unknown or duplicate billing tool {name!r}")
        schema = _normalize(root, raw)
        fields = TOOLS[name].copy()
        props = schema.get("properties", {})
        if name in MONEY and "amount_cents" in props:
            del fields["amount"]
            fields["amount_cents"] = "integer"
        _bind(schema, fields, name)
        optional = {"reason"} if name in MONEY else {"note"} if name == "close_no_action" else set()
        if set(props) - fields.keys() - optional or any(props[k]["type"] != "string" for k in optional & props.keys()):
            raise RailError(f"unbound argument in {name}")
        # A schema may allow a credit without invoice_id. The policy still requires a named invoice.
        schema["required"] = sorted(set(schema["required"]) | fields.keys())
        if name == "close_no_action":
            reasons = props["reason_code"].get("enum")
            if not reasons or not set(reasons) <= REASONS:
                raise RailError("close_no_action.reason_code needs an enum of supported billing reasons")
        contracts[name] = schema
    if missing := set(TOOLS) - {"close_ticket"} - contracts.keys():
        raise RailError(f"missing billing tools: {sorted(missing)}")
    return contracts


def bind_state(doc: Any) -> dict:
    schema = _normalize(doc, doc)
    _bind(schema, STATE, "account", state=True)
    props = schema["properties"]
    invoice = props["invoices"].get("additionalProperties")
    price = props["prices_cents"].get("additionalProperties")
    if not invoice or not price or price["type"] != "integer":
        raise RailError("expected per-id invoices and integer prices_cents")
    _bind(invoice, INVOICE, "invoice", state=True)
    return schema


def validate(value: Any, schema: dict, label: str) -> None:
    """Check the closed wire contract before interpreting the policy, including Python bool vs int."""
    kind = schema["type"]
    if kind == "object":
        if not isinstance(value, dict) or not set(schema["required"]).issubset(value):
            raise RailError(f"{label}: missing required fields or invalid object")
        for field, item in value.items():
            sub = schema["properties"].get(field, schema.get("additionalProperties"))
            if not sub or not isinstance(field, str) or not field.strip():
                raise RailError(f"{label}: unexpected field")
            validate(item, sub, f"{label}.{field}")
        return
    if kind == "string":
        if not isinstance(value, str) or not value.strip() or ("enum" in schema and value not in schema["enum"]):
            raise RailError(f"{label}: invalid string")
        if "format" in schema:
            parse_day(value)
        return
    if kind == "boolean":
        if type(value) is not bool:
            raise RailError(f"{label}: expected boolean")
        return
    if (type(value) is not int and not (kind == "number" and type(value) is float and math.isfinite(value))
            or value < schema.get("minimum", 0) or value > schema.get("maximum", 2**53 - 1)):
        raise RailError(f"{label}: invalid number")


def parse_day(value: str) -> dt.date:
    try:
        date = dt.date.fromisoformat(value)
        if date.isoformat() == value:
            return date
    except ValueError:
        pass
    raise RailError("expected an ISO calendar date (YYYY-MM-DD)")
