"""Small, closed x402 exact, Stripe MPP charge and ACP checkout profiles."""

from __future__ import annotations

import base64
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from urllib.parse import urlsplit

from graft.guard import canonical, digest
from graft.ledger import identifier, integer
from graft.policy import strict_json

from .model import Quote, merchant

MAX_BODY = 262_144
MAX_HEADER = 16_384
ADDRESS = r"0x[0-9a-fA-F]{40}"
HASH = r"0x[0-9a-fA-F]{64}"
VERSION = "2026-01-30"
TOKEN = r"spt_[A-Za-z0-9_]{1,150}"


def _require(condition):
    if not condition:
        raise ValueError("unsupported or inconsistent payment data")


def _number(text, *, minimum=1):
    _require(type(text) is str and re.fullmatch(r"0|[1-9][0-9]{0,15}", text))
    return integer(int(text), minimum)


def _time(text):
    _require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z", text))
    return integer(int(datetime.fromisoformat(text).timestamp()), 0)


def _encode(obj, *, url=False):
    data = canonical(obj)
    encoded = base64.urlsafe_b64encode(data).rstrip(b"=") if url else base64.b64encode(data)
    _require(len(encoded) <= MAX_HEADER)
    return encoded.decode("ascii")


def _decode(value, *, url=False):
    _require(type(value) is str and 0 < len(value) <= MAX_HEADER)
    if url:
        data = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        _require(base64.urlsafe_b64encode(data).rstrip(b"=").decode() == value)
    else:
        data = base64.b64decode(value, validate=True)
        _require(base64.b64encode(data).decode() == value)
    return strict_json(data.decode("utf-8"))


def _one(items):
    _require(type(items) is list and len(items) == 1 and type(items[0]) is dict)
    return items[0]


@dataclass(frozen=True)
class Route:
    """Registered merchant endpoint, product mapping and destination. Never derived from a tool argument."""

    protocol: str
    url: str
    sku: str
    category: str
    payee: str
    recipient: str
    currency: str = "USD"
    network: str | None = None
    asset: str | None = None
    payer: str | None = None
    tool: str | None = None
    arguments: bytes = b"{}"

    def __post_init__(self):
        Quote(self.protocol, self.url, self.sku, self.category, self.currency, 1, self.payee)
        identifier(self.recipient)
        _require(type(self.arguments) is bytes and len(self.arguments) <= MAX_HEADER)
        if self.tool is not None:
            _require(re.fullmatch("[a-zA-Z0-9_.-]{1,100}", self.tool))
            _require(type(strict_json(self.arguments.decode("utf-8"))) is dict)
        else:
            _require(self.arguments == b"{}")
        if self.protocol == "x402":
            _require(re.fullmatch("eip155:[1-9][0-9]{0,15}", self.network or ""))
            for account in (self.recipient, self.asset, self.payer):
                _require(re.fullmatch(ADDRESS, account or ""))
        else:
            _require(self.network is None and self.asset is None and self.payer is None)
            _require(self.currency in ("USD", "EUR", "GBP"))
            if self.protocol == "mpp":
                _require(re.fullmatch("profile_[A-Za-z0-9]+", self.recipient))
            else:
                _require(self.tool is None and "?" not in self.url)
                _require(re.fullmatch("/checkout_sessions/[a-zA-Z0-9_-]+", urlsplit(self.url).path))

    @property
    def merchant(self):
        return merchant(self.url)

    @property
    def commitment(self):
        return digest({**asdict(self), "arguments": strict_json(self.arguments)})

    def quote(self, terms, amount, *, challenge=None, expires=None):
        return Quote(
            self.protocol, self.url, self.sku, self.category, self.currency, amount, self.payee,
            challenge, expires, digest([self.commitment, terms]), self.tool,
        )


def _x402(route, terms):
    _require(type(terms) is dict and not terms.keys() - {"x402Version", "resource", "accepts", "error", "extensions"})
    _require(terms["x402Version"] == 2 and terms.get("extensions", {}) == {})
    resource = "mcp://tool/" + route.tool if route.tool else route.url
    _require(terms["resource"]["url"] == resource)
    offer = _one(terms["accepts"])
    _require(not offer.keys() - {"scheme", "network", "asset", "amount", "payTo", "maxTimeoutSeconds", "extra"})
    _require(offer["scheme"] == "exact" and offer["network"] == route.network)
    _require(offer["asset"] == route.asset and offer["payTo"] == route.recipient)
    _require(integer(offer["maxTimeoutSeconds"]) <= 3600)
    extra = offer.get("extra", {})
    _require(type(extra) is dict and not extra.keys() - {"name", "version"})
    return route.quote(terms, _number(offer["amount"]))


def _auth_params(header):
    _require(type(header) is str and len(header) <= MAX_HEADER and header[:8].lower() == "payment ")
    fields = {}
    rest = header[8:]
    while rest:
        match = re.match(r'([A-Za-z][A-Za-z-]*)="([^"\\\x00-\x1f\x7f]*)"', rest)
        _require(match)
        name = match[1].lower()
        _require(name not in fields)
        fields[name] = match[2]
        rest = rest[match.end():]
        if rest:
            _require(rest.startswith(","))
            rest = rest[1:].lstrip(" ")
            _require(rest)
    return fields


def _mpp(route, terms):
    _require(type(terms) is dict)
    _require(not terms.keys() - {"id", "realm", "method", "intent", "request", "expires", "description", "opaque"})
    _require(terms["realm"] == merchant(route.url) and terms["method"] == "stripe" and terms["intent"] == "charge")
    request = terms["request"] if route.tool else _decode(terms["request"], url=True)
    _require(type(request) is dict)
    _require(not request.keys() - {"amount", "currency", "description", "externalId", "recipient", "methodDetails"})
    _require(request["currency"] == route.currency.lower())
    _require(request.get("recipient", route.recipient) == route.recipient)
    details = request["methodDetails"]
    _require(type(details) is dict and not details.keys() - {"networkId", "paymentMethodTypes", "metadata", "livemode"})
    _require(details["networkId"] == route.recipient)
    _require(type(details["paymentMethodTypes"]) is list and "card" in details["paymentMethodTypes"])
    _require(type(details.get("livemode", False)) is bool)
    expires = _time(terms["expires"]) if "expires" in terms else None
    return route.quote(terms, _number(request["amount"]) * 10_000, challenge=identifier(terms["id"]), expires=expires)


def _acp(route, terms, *, completed=False):
    _require(terms["protocol"]["version"] == VERSION)
    _require(terms["status"] == ("completed" if completed else "ready_for_payment"))
    _require(terms["id"] == route.url.rsplit("/", 1)[-1] and terms["currency"] == route.currency.lower())
    _require("exchange_rate" not in terms and terms.get("presentment_currency", terms["currency"]) == terms["currency"])
    handlers = terms["capabilities"]["payment"]["handlers"]
    handler = _one([h for h in handlers if h["id"] == route.recipient])
    _require(handler["name"] == "dev.acp.tokenized.card" and handler["psp"] == "stripe")
    _require(handler.get("requires_pci_compliance", False) is False)
    line = _one(terms["line_items"])
    _require(line["item"]["id"] == route.sku and integer(line["quantity"]) == 1)
    amount = integer(_one([t for t in terms["totals"] if t["type"] == "total"])["amount"])
    expires = min((_time(terms[k]) for k in ("expires_at", "quote_expires_at") if k in terms), default=None)
    return route.quote(terms, amount * 10_000, challenge=terms["id"], expires=expires)


def _rpc(data, request_id):
    message = strict_json(data.decode("utf-8"))
    _require(type(message) is dict and message["jsonrpc"] == "2.0")
    _require(type(message["id"]) is int and message["id"] == request_id)
    _require(set(message) in ({"jsonrpc", "id", "result"}, {"jsonrpc", "id", "error"}))
    return message


@dataclass(frozen=True)
class Offer:
    """An immutable challenge captured by a trusted transport. The quote is re-derived before authorization."""

    route: Route
    data: bytes

    def __post_init__(self):
        _require(type(self.route) is Route and type(self.data) is bytes and len(self.data) <= MAX_BODY)

    @property
    def quote(self):
        handler = {"x402": _x402, "mpp": _mpp, "acp": _acp}[self.route.protocol]
        return handler(self.route, strict_json(self.data.decode("utf-8")))


def challenge(route, status, headers, body):
    """Parse one response. Headers are unique, lowercase names from the transport."""
    _require(len(body) <= MAX_BODY)
    _require("payment-response" not in headers and "payment-receipt" not in headers)
    if route.tool or route.protocol == "acp":
        _require(status == 200 and "payment-required" not in headers and "www-authenticate" not in headers)
        if route.tool:
            message = _rpc(body, 1)
            if route.protocol == "x402":
                result = message["result"]
                _require(result["isError"] is True)
                terms = result["structuredContent"]
                block = _one(result["content"])
                _require(block["type"] == "text" and canonical(strict_json(block["text"])) == canonical(terms))
            else:
                error = message["error"]
                _require(error["code"] == -32042 and error["data"].get("httpStatus", 402) == 402)
                terms = _one(error["data"]["challenges"])
        else:
            terms = strict_json(body.decode("utf-8"))
    elif route.protocol == "x402":
        _require(status == 402 and "www-authenticate" not in headers)
        terms = _decode(headers["payment-required"])
        if body:
            extra = strict_json(body.decode("utf-8"))
            _require(extra == {} or canonical(extra) == canonical(terms))
    else:
        _require(status == 402 and "payment-required" not in headers)
        terms = _auth_params(headers["www-authenticate"])
    return Offer(route, canonical(terms))


def credential(route, terms, quote, issued, expires, proof):
    """Validate wallet output before transmission. Signing and spending authority stay in the wallet."""
    if route.protocol == "x402":
        offer = _one(terms["accepts"])
        _require(type(proof) is dict and set(proof) == {"signature", "authorization"})
        _require(re.fullmatch("0x[0-9a-fA-F]{130}", proof["signature"]))
        auth = proof["authorization"]
        _require(set(auth) == {"from", "to", "value", "validAfter", "validBefore", "nonce"})
        _require(auth["from"] == route.payer and auth["to"] == route.recipient)
        _require(_number(auth["value"]) == quote.amount and re.fullmatch(HASH, auth["nonce"]))
        _require(_number(auth["validAfter"], minimum=0) < issued < _number(auth["validBefore"]) <= expires)
        return {"x402Version": 2, "resource": terms["resource"], "accepted": offer, "payload": proof}
    _require(type(proof) is str and re.fullmatch(TOKEN, proof))
    if route.protocol == "mpp":
        return {"challenge": terms, "payload": {"spt": proof}}
    card = {"type": "card", "credential": {"type": "spt", "token": proof}}
    return {"payment_data": {"handler_id": route.recipient, "instrument": card}}


def request(route, *, tx=None, payment=None):
    """Build the free probe or the sole authorized submission. No headers are forwarded from the caller."""
    headers = {"Accept-Encoding": "identity"}
    method, url, data = "GET", route.url, None
    if route.tool:
        params = {"name": route.tool, "arguments": strict_json(route.arguments)}
        if payment is not None:
            key = "x402/payment" if route.protocol == "x402" else "org.paymentauth/credential"
            params["_meta"] = {key: payment}
        method = "POST"
        data = canonical({"jsonrpc": "2.0", "id": 2 if payment else 1, "method": "tools/call", "params": params})
    elif route.protocol == "acp":
        headers["API-Version"] = VERSION
        if payment is not None:
            headers["Idempotency-Key"] = identifier(tx)
            method, url, data = "POST", url + "/complete", canonical(payment)
    elif payment is not None:
        if route.protocol == "x402":
            headers["PAYMENT-SIGNATURE"] = _encode(payment)
        else:
            headers["Authorization"] = "Payment " + _encode(payment, url=True)
    if data is not None:
        headers["Content-Type"] = "application/json"
    return method, url, headers, data


def receipt(route, quote, status, headers, body):
    """Validate the merchant's response shape before independent provider confirmation."""
    _require(status == 200 and len(body) <= MAX_BODY)
    _require("payment-required" not in headers and "www-authenticate" not in headers)
    if route.tool or route.protocol == "acp":
        _require("payment-response" not in headers and "payment-receipt" not in headers)
    if route.protocol == "acp":
        final = strict_json(body.decode("utf-8"))
        _require(_acp(route, final, completed=True).amount == quote.amount)
        order = final["order"]
        _require(order["checkout_session_id"] == quote.challenge and order["status"] == "confirmed")
        return identifier(order["id"])
    if route.tool:
        result = _rpc(body, 2)["result"]
        _require(result.get("isError", False) is False)
        key = "x402/payment-response" if route.protocol == "x402" else "org.paymentauth/receipt"
        proof = result["_meta"][key]
    elif route.protocol == "x402":
        _require("payment-receipt" not in headers)
        proof = _decode(headers["payment-response"])
    else:
        _require("payment-response" not in headers)
        proof = _decode(headers["payment-receipt"], url=True)
    if route.protocol == "x402":
        _require(proof["success"] is True and proof["network"] == route.network)
        _require(re.fullmatch(HASH, proof["transaction"]) and proof.get("payer", route.payer) == route.payer)
        _require("amount" not in proof or _number(proof["amount"]) == quote.amount)
        return proof["transaction"].lower()
    _require(proof["status"] == "success" and proof["method"] == "stripe")
    _require(re.fullmatch("pi_[a-zA-Z0-9]+", proof["reference"]))
    if route.tool or "challengeId" in proof:
        _require(proof["challengeId"] == quote.challenge)
    _time(proof["timestamp"])
    return identifier(proof["reference"])
