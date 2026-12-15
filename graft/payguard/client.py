"""One-probe, one-credential HTTP/MCP client and an authenticated ASGI gateway."""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import asdict, dataclass
from types import MappingProxyType

from graft.gateway import UnknownOutcome
from graft.guard import canonical
from graft.ledger import Conflict, Decision, identifier
from graft.policy import strict_json

from . import wire
from .model import Quote, Subject

_INVALID = (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError, OverflowError)


@dataclass(frozen=True)
class WalletRequest:
    """The trusted wallet issues one amount-, recipient-, and expiry-limited credential for this transaction."""

    tx: str
    quote: Quote
    offer: wire.Offer
    issued: int
    expires: int


@dataclass(frozen=True)
class PaymentResult:
    decision: Decision
    resource: bytes | None = None


async def _call(callback, *args):
    value = callback(*args)
    return await value if inspect.isawaitable(value) else value


class PaymentClient:
    """Inject a dedicated, authenticated transport, a scoped wallet and an independent settlement verifier."""

    def __init__(self, guard, http, wallet, confirm):
        if not callable(wallet) or not callable(confirm):
            raise TypeError("independent wallet and provider verification required")
        self.guard, self.http, self.wallet, self.confirm = guard, http, wallet, confirm

    async def _send(self, route, **kwargs):
        import httpx

        method, url, headers, data = wire.request(route, **kwargs)
        # Construct a fresh request, bypassing ambient cookies and client default headers.
        request = httpx.Request(method, url, headers=headers, content=data)
        response = await self.http.send(request, follow_redirects=False, auth=None, stream=True)
        try:
            if response.headers.get("content-encoding", "identity") != "identity":
                raise ValueError("compressed payment response")
            fields = {}
            for name in ("payment-required", "www-authenticate", "payment-response", "payment-receipt"):
                values = response.headers.get_list(name)
                if values:
                    if len(values) != 1 or len(values[0]) > wire.MAX_HEADER:
                        raise ValueError("ambiguous payment header")
                    fields[name] = values[0]
            body = bytearray()
            async for chunk in response.aiter_raw():
                if len(body) + len(chunk) > wire.MAX_BODY:
                    raise ValueError("oversized payment response")
                body.extend(chunk)
            return response.status_code, fields, bytes(body)
        finally:
            await response.aclose()

    async def pay(self, subject, route, envelope):
        """Probe an operator-registered route only after verifying mandate scope and read-side permissions."""
        if type(route) is not wire.Route or type(subject) is not Subject:
            raise TypeError("registered route and subject required")
        prior = self.guard._probe(subject, route, envelope)
        if prior is not None:
            return PaymentResult(prior)
        try:
            offer = wire.challenge(route, *await self._send(route))
        except _INVALID:
            return PaymentResult(Decision("", "DENIED", "invalid_challenge", 0))
        return await self.complete(subject, offer, envelope)

    async def complete(self, subject, offer, envelope):
        """Intercept an already-received challenge or complete a probe after an optional human step-up."""
        if type(offer) is not wire.Offer:
            raise TypeError("expected a captured payment challenge")
        try:
            quote = offer.quote
        except _INVALID:
            return PaymentResult(Decision("", "DENIED", "invalid_challenge", 0))
        decision, validity = self.guard._dispatch(subject, quote, envelope, route_sha256=offer.route.commitment)
        if validity is None:
            return PaymentResult(decision)
        issued, expires = validity
        route = offer.route
        try:
            terms = strict_json(offer.data)
            if quote.protocol == "x402":
                expires = min(expires, issued + terms["accepts"][0]["maxTimeoutSeconds"])
            job = WalletRequest(decision.tx, quote, offer, issued, expires)
            proof = await _call(self.wallet, job)
            payment = wire.credential(route, terms, quote, issued, expires, proof)
            if quote.protocol == "x402":
                expires = int(proof["authorization"]["validBefore"])
            # A slow wallet may outlive either authorization. Never forward a stale credential.
            with self.guard.ledger.atomic(self.guard.tenant) as (sql, now):
                row = self.guard.ledger._get(sql, self.guard.tenant, decision.tx)
                if row["status"] != "DISPATCHED" or row["version"] != decision.version or now >= expires:
                    raise Conflict("payment authorization no longer active")
            status, fields, body = await self._send(route, tx=decision.tx, payment=payment)
            reference = wire.receipt(route, quote, status, fields, body)
            ack = await _call(self.confirm, decision.tx, quote, reference)
            if type(ack) is not dict or ack.get("reference") != reference or ack.get("outcome") != "confirmed":
                ack = None
        except asyncio.CancelledError:
            self.guard._finish(decision, quote, None)
            raise
        except Exception:
            # Includes a second 402, redirects, provider timeouts and unverified merchant receipts.
            ack, body = None, None
        final = self.guard._finish(decision, quote, ack)
        return PaymentResult(final, body if final.status == "CONFIRMED" else None)


class PaymentGateway:
    """ASGI payment-only boundary. authenticate(scope, raw_body) supplies a trusted Subject and signed mandate."""

    def __init__(self, client, routes, authenticate):
        self.client, self.routes = client, MappingProxyType(dict(routes))
        if not self.routes or not callable(authenticate):
            raise ValueError("registered payment routes and caller authentication required")
        for key, route in self.routes.items():
            identifier(key)
            if not isinstance(route, wire.Route):
                raise TypeError("registered payment route required")
        self.authenticate = authenticate

    async def _handle(self, scope, receive):
        if scope["method"] != "POST" or scope["path"] not in ("/pay", "/mcp"):
            return 404, {"error": "unknown operation"}
        raw = bytearray()
        while True:
            event = await receive()
            if event["type"] != "http.request":
                raise ValueError("incomplete request")
            chunk = event.get("body", b"")
            if len(raw) + len(chunk) > wire.MAX_HEADER:
                return 413, {"error": "request too large"}
            raw.extend(chunk)
            if not event.get("more_body", False):
                break
        data = bytes(raw)
        subject, envelope = await _call(self.authenticate, scope, data)
        obj = strict_json(data.decode("utf-8"))
        if scope["path"] == "/mcp":
            if (
                set(obj) != {"jsonrpc", "method", "id", "params"} or obj["jsonrpc"] != "2.0"
                or obj["method"] != "tools/call" or type(obj["id"]) not in (str, int)
                or set(obj["params"]) != {"name", "arguments"} or obj["params"]["arguments"] != {}
            ):
                raise ValueError("unsupported MCP payment call")
            # Reject unencodable IDs before a payment could succeed and its response fail to serialize.
            if isinstance(obj["id"], str) and len(obj["id"].encode("utf-8")) > 256:
                raise ValueError("MCP request ID too long")
            name = obj["params"]["name"]
        else:
            if set(obj) != {"product"}:
                raise ValueError("unsupported payment request")
            name = obj["product"]
        result = await self.client.pay(subject, self.routes[identifier(name)], envelope)
        decision = asdict(result.decision)
        if scope["path"] == "/mcp":
            rpc = {"structuredContent": decision, "isError": result.decision.status != "CONFIRMED",
                   "content": [{"type": "text", "text": canonical(decision).decode()}]}
            return 200, {"jsonrpc": "2.0", "id": obj["id"], "result": rpc}
        return {"CONFIRMED": 200, "DENIED": 403, "FAILED": 409}.get(result.decision.status, 202), decision

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            raise ValueError("HTTP required")
        try:
            status, payload = await self._handle(scope, receive)
        except PermissionError:
            status, payload = 403, {"error": "authentication failed"}
        except UnknownOutcome as exc:
            status, payload = 503, {"error": "lookup required", "tx": exc.tx}
        except Conflict:
            status, payload = 409, {"error": "payment conflict"}
        except _INVALID:
            status, payload = 400, {"error": "invalid payment request"}
        except Exception:
            status, payload = 503, {"error": "payment service unavailable"}
        headers = [(b"content-type", b"application/json"), (b"cache-control", b"no-store")]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": canonical(payload)})
