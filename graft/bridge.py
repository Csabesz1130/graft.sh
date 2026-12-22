"""Fixed-destination provider and authenticated REST, function and MCP interception."""

from __future__ import annotations

import http.client
import json
import os
import re
import ssl
from contextlib import contextmanager
from functools import wraps
from urllib.parse import urlsplit

from graft import signing
from graft.evidence import Signer
from graft.gateway import OFFLINE, Gateway, UnknownOutcome, disconnected
from graft.identity import Authority, PolicyGrant, Principal, Request
from graft.ledger import Conflict, Database, Ledger
from graft.policy import compile_policy, strict_json

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26")
DECISIONS = ("CONFIRMED", "WOULD_ALLOW", "SIMULATED")
PENDING = ("DISPATCHED", "UNKNOWN", "RECONCILIATION_REQUIRED")
MAX_REQUEST = 1 << 20


def guarded(gateway, tool):
    """The registered function is the provider. A refusal never falls back to calling it."""
    def decorate(fn):
        @wraps(fn)
        def wrapper(*, request, key, **arguments):
            def provider(tenant, tx, name, args):
                return fn(tenant=tenant, idempotency_key=tx, **args)

            local = gateway
            if gateway.mode not in ("shadow", *OFFLINE):
                local = Gateway(
                    gateway.auth, gateway.policy, provider, mode=gateway.mode,
                    upstream=gateway.upstream, ifc=gateway.ifc,
                )
            return local.call(request, key, {"tool": tool, "arguments": arguments})

        return wrapper

    return decorate


def _endpoint(url, secure):
    if not isinstance(url, str) or any(ord(c) < 33 or c == "\\" for c in url):
        raise ValueError("invalid provider endpoint")
    address = urlsplit(url)
    schemes = ("https",) if secure else ("http", "https")
    if (
        address.scheme not in schemes or not address.hostname or address.username is not None
        or address.fragment or address.port == 0 or (secure and address.query)
    ):
        raise ValueError("invalid provider endpoint")
    return address


def post_json(endpoint, data, *, transaction=None, context=None, timeout=10, token=None):
    """HTTPS for enterprise dispatch, with no redirects, retries, tool-supplied headers or URLs."""
    secure = transaction is not None
    address = _endpoint(endpoint, secure)
    if type(timeout) is not int or not 1 <= timeout <= 30:
        raise ValueError("invalid provider timeout")
    if address.scheme == "https":
        conn = http.client.HTTPSConnection(address.hostname, address.port, timeout=timeout, context=context)
    else:
        conn = http.client.HTTPConnection(address.hostname, address.port, timeout=timeout)
    path = (address.path or "/") + ("?" + address.query if address.query else "")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if secure:
        headers["Idempotency-Key"] = transaction
        if token:
            headers["Authorization"] = "Bearer " + token
    else:
        headers["Accept"] += ", text/event-stream"
    try:
        conn.request("POST", path, json.dumps(data, allow_nan=False).encode(), headers)
        with conn.getresponse() as response:
            if response.status == 202 and not secure:
                return None
            if response.status != 200 or (secure and response.headers.get_content_type() != "application/json"):
                raise ValueError("unconfirmed result")
            limit = 65536 if secure else MAX_REQUEST
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise ValueError("oversized provider acknowledgement")
            return strict_json(raw.decode()) if secure else json.loads(raw)
    except http.client.HTTPException as err:
        raise ValueError("provider unavailable") from err
    finally:
        conn.close()


def rest_provider(endpoint, *, ca_file=None, timeout=10, token=None):
    _endpoint(endpoint, True)
    context = ssl.create_default_context(cafile=ca_file)
    if type(timeout) is not int or not 1 <= timeout <= 30:
        raise ValueError("invalid provider timeout")

    def send(tenant, tx, tool, args):
        data = {"tenant": tenant, "transaction": tx, "tool": tool, "arguments": args}
        return post_json(endpoint, data, transaction=tx, context=context, timeout=timeout, token=token)

    return send


def _meta(metadata):
    if type(metadata) is not dict or set(metadata) != {"auth", "key"}:
        raise ValueError("expected signed request and business key")
    return Request(**metadata["auth"]), metadata["key"]


def _next(status, reason):
    if status in PENDING or reason == "reconciliation_required":
        return "Reconcile the current request before proposing another."
    if status == "FAILED":
        return "The provider did not apply it. Review before proposing a new transaction."
    return {
        "approval_required": "Obtain independent approval for a new proposal.",
        "entitlement_unavailable": "Review the outstanding obligation.",
        "cumulative_limit": "Check the remaining allowance.",
    }.get(reason, "This request is refused. Fix the listed condition and propose it with a new key.")


def _decision(gateway, metadata, message):
    result = gateway.call(*_meta(metadata), message)
    if result["status"] not in DECISIONS:
        result["next"] = _next(result["status"], result.get("reason"))
    return result


def rest(gateway, message):
    """The provider is never accessible by forwarding a client URL or an unrecognized route."""
    try:
        if type(message) is not dict or set(message) != {"auth", "key", "tool", "arguments"}:
            raise ValueError("invalid transaction")
        meta = {k: message[k] for k in ("auth", "key")}
        result = _decision(gateway, meta, {k: message[k] for k in ("tool", "arguments")})
        if result["status"] in PENDING:
            return 409, result
        return (200 if result["status"] in DECISIONS else 403), result
    except UnknownOutcome as error:
        return 503, {"status": "UNAVAILABLE", "tx": error.tx, "reason": "reconcile_before_retry"}
    except PermissionError:
        return 403, {"status": "BLOCKED", "reason": "unauthorized"}
    except Conflict:
        return 409, {"status": "BLOCKED", "reason": "conflict"}
    except (ValueError, KeyError, TypeError, AttributeError):
        return 400, {"status": "BLOCKED", "reason": "invalid_request"}
    except Exception:
        return 503, {"status": "UNAVAILABLE", "reason": "reconcile_before_retry"}


def rpc(gateway, message):
    response = {"jsonrpc": "2.0", "id": None}
    try:
        if type(message) is not dict or message.get("jsonrpc") != "2.0":
            raise ValueError("invalid version")
        method = message["method"]
        if method == "notifications/initialized" and "id" not in message:
            return None
        if type(message.get("id")) not in (int, str):
            raise ValueError("invalid request ID")
        response["id"] = message["id"]
        if method == "initialize":
            version = message.get("params", {}).get("protocolVersion")
            return dict(
                response,
                result={
                    "protocolVersion": version if version in PROTOCOLS else PROTOCOLS[0],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "graft", "version": "1"},
                },
            )
        if method == "ping":
            return dict(response, result={})
        if method == "tools/list":
            schema = {
                "type": "object", "required": ["resource", "amount", "unit"], "additionalProperties": False,
                "properties": {
                    "resource": {"type": "string"}, "amount": {"type": "integer", "minimum": 1},
                    "unit": {"type": "string", "const": gateway.policy.unit},
                },
            }
            return dict(response, result={"tools": [{"name": t, "inputSchema": schema} for t in gateway.policy.rules]})
        if method != "tools/call":
            return dict(response, error={"code": -32601, "message": "unsupported method"})
        meta = message["params"]["_meta"]
        if type(meta) is not dict or set(meta) != {"graft"}:
            raise ValueError("unexpected metadata")
        result = _decision(gateway, meta["graft"], message)
        ok = result["status"] in DECISIONS
        return dict(response, result={
            "isError": not ok, "content": [{"type": "text", "text": json.dumps(result)}], "structuredContent": result,
        })
    except UnknownOutcome as error:
        return dict(response, error={"code": -32603, "message": str(error), "data": {"tx": error.tx}})
    except (ValueError, KeyError, TypeError, PermissionError, AttributeError):
        return dict(response, error={"code": -32602, "message": "invalid or unauthorized request"})
    except Exception:
        return dict(response, error={"code": -32603, "message": "outcome unavailable, reconcile before retry"})


def _environment(name):
    if not isinstance(name, str) or not re.fullmatch(r"GRAFT_[A-Z0-9_]{1,96}", name):
        raise ValueError("expected a GRAFT_ environment variable name")
    value = os.environ.get(name)
    if not value:
        raise ValueError("missing adapter secret")
    return value


def _registry(config):
    credentials = {}
    for kid, row in config["credentials"].items():
        if type(row) is not dict or set(row) != {"principal", "secret_env"}:
            raise ValueError("invalid service registry")
        fields = dict(row["principal"])
        for attr in ("scopes", "accounts"):
            if not isinstance(fields[attr], list):
                raise ValueError("registry requires explicit lists")
            fields[attr] = frozenset(fields[attr])
        credentials[kid] = (Principal(**fields), bytes.fromhex(_environment(row["secret_env"])))
    return credentials


@contextmanager
def configured(path, mode, *, publisher, key=None, execution_key=None, endpoint=None, upstream=None, ifc=None):
    """Only trusted operators supply a service file, a separate publisher pin and a provider endpoint."""
    if not publisher or path.is_symlink() or path.stat().st_size > MAX_REQUEST:
        raise ValueError("missing publisher pin or invalid configuration")
    config = strict_json(path.read_bytes())
    required = {"format", "database", "audience", "policy", "grants", "credentials"}
    if (
        type(config) is not dict or config["format"] != "graft-service/1"
        or not required <= config.keys() or config.keys() - required - {"provider"}
    ):
        raise ValueError("invalid configuration")
    policy = compile_policy(config["policy"])
    public = signing.read_public(str(publisher))
    grants = [PolicyGrant.verify(grant, {grant["grant"]["authority"]: public}) for grant in config["grants"]]
    if not grants or any(not grant.matches(policy) for grant in grants):
        raise PermissionError("missing policy approval")
    credentials = _registry(config)
    provider = None
    if mode in ("shadow", *OFFLINE):
        if endpoint:
            raise ValueError("disconnected modes cannot have an upstream")
    else:
        route = config["provider"]
        if not isinstance(route, dict) or route.keys() - {"endpoint", "ca_file", "timeout", "token_env"}:
            raise ValueError("unknown provider option")
        if endpoint and route["endpoint"] != endpoint:
            raise ValueError("provider not pinned")
        token = _environment(route["token_env"]) if "token_env" in route else None
        provider = rest_provider(route["endpoint"], ca_file=route.get("ca_file"),
                                 timeout=route.get("timeout", 10), token=token)
    signer = None
    if mode == "enforce+receipt":
        if not key or not execution_key:
            raise ValueError("two private signing keys required")
        signer = Signer.load(key, execution_key)
        if public in (signer.public, signer.execution_public):
            raise PermissionError("independent publisher key required")
    elif key or execution_key:
        raise ValueError("signing keys require signed enforcement")
    db = Database(config["database"], create=False)
    if mode in OFFLINE and db.postgres:
        raise ValueError("offline mode requires SQLite")
    ledger = Ledger(db, signer=signer, initialize=False)
    auth = Authority(ledger, config["audience"], credentials, grants=grants)
    if mode in OFFLINE:
        with disconnected(auth, policy, mode, upstream=upstream, ifc=ifc) as gateway:
            yield gateway
    else:
        yield Gateway(auth, policy, provider, mode=mode, upstream=upstream, ifc=ifc)
