"""Authenticated operator inputs and the Ed25519 standing intent profile."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from graft import signing
from graft.guard import canonical, digest
from graft.ifc.receipt import check_ed, pinned
from graft.ledger import identifier, integer

DOMAIN = b"graft payguard open payment intent v1\n"
PROTOCOLS = ("x402", "mpp", "acp")


def _currency(value):
    if type(value) is not str or not re.fullmatch("[A-Z]{3}", value):
        raise ValueError("use an uppercase three-letter settlement currency")


def _domain(name):
    if (
        type(name) is not str or not 1 <= len(name) <= 253
        or not re.fullmatch("[a-z][a-z0-9-]*", name.rsplit(".", 1)[-1])
        or any(not re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in name.split("."))
    ):
        raise ValueError("expected an exact lowercase DNS name")
    return name


def merchant(url):
    """One canonical HTTPS origin. No escaping, userinfo, alternate ports or dot segments."""
    if (
        type(url) is not str or len(url) > 2048
        or not re.fullmatch(r"https://[a-z0-9.-]+(?:/[a-zA-Z0-9._/-]*)?(?:\?[a-zA-Z0-9=+&._-]+)?", url)
    ):
        raise ValueError("expected a registered HTTPS URL")
    parts = urlsplit(url)
    if "//" in parts.path or any(part in (".", "..") for part in parts.path.split("/")):
        raise ValueError("ambiguous path")
    return _domain(parts.netloc)


@dataclass(frozen=True)
class Subject:
    """Trusted adapter input. The purchase ID survives a changed agent, RPC ID or facilitator retry."""

    human: str
    agent: str
    task: str
    purchase: str

    def __post_init__(self):
        for name in (self.human, self.agent, self.task, self.purchase):
            identifier(name)


@dataclass(frozen=True)
class Quote:
    """A normalized charge. Amount and all limits are integer millionths of settlement currency."""

    protocol: str
    url: str
    sku: str
    category: str
    currency: str
    amount: int
    payee: str
    challenge: str | None = None
    expires: int | None = None
    terms_sha256: str | None = None
    tool: str | None = None

    def __post_init__(self):
        if self.protocol not in PROTOCOLS:
            raise ValueError("unknown payment protocol")
        merchant(self.url)
        for value in (self.sku, self.category, self.payee):
            identifier(value)
        _currency(self.currency)
        integer(self.amount)
        if self.challenge is not None:
            identifier(self.challenge)
        if self.expires is not None:
            integer(self.expires)
        if self.terms_sha256 is not None and not re.fullmatch("[0-9a-f]{64}", self.terms_sha256):
            raise ValueError("invalid terms digest")
        if self.tool is not None:
            identifier(self.tool)

    @property
    def merchant(self):
        return merchant(self.url)

    @property
    def endpoint(self):
        # Query strings, protocol switching and rotated ACP session IDs cannot reset price history.
        path = urlsplit(self.url).path.rstrip("/")
        if self.protocol == "acp":
            path = "/checkout_sessions/" + self.sku
        return digest([self.merchant, path, self.tool, self.currency])


@dataclass(frozen=True)
class Limits:
    per_minute: int
    per_task: int
    price_factor: int = 3
    cycle_seconds: int = 300
    currency: str = "USD"
    z3: bool = True

    def __post_init__(self):
        for n in (self.per_minute, self.per_task, self.price_factor, self.cycle_seconds):
            integer(n)
        _currency(self.currency)
        if type(self.z3) is not bool:
            raise ValueError("expected a Boolean solver setting")


@dataclass(frozen=True)
class Mandate:
    """A reusable user intent over exactly one task, merchant, product and currency."""

    tenant: str
    human: str
    task: str
    merchant: str
    sku: str
    category: str
    currency: str
    maximum: int
    issued: int
    expires: int

    def __post_init__(self):
        for value in (self.tenant, self.human, self.task, self.sku, self.category):
            identifier(value)
        _domain(self.merchant)
        _currency(self.currency)
        integer(self.maximum)
        if integer(self.issued, 0) >= integer(self.expires):
            raise ValueError("empty mandate lifetime")

    def body(self):
        """AP2 open payment content with a Graft constraint for sub-cent amounts and product scope."""
        constraints = [
            {"type": "payment.allowed_payees",
             "allowed": [{"name": self.merchant, "website": "https://" + self.merchant}]},
            {"type": "payment.agent_recurrence", "frequency": "ON_DEMAND"},
            {"type": "graft.payment.intent/1", "tenant": self.tenant, "human": self.human, "task": self.task,
             "sku": self.sku, "category": self.category, "currency": self.currency, "maximum_micros": self.maximum},
        ]
        # Only state an ISO minor-unit amount when the conversion is exact for this profile.
        if self.currency in ("USD", "EUR", "GBP") and self.maximum % 10_000 == 0:
            constraints.append({"type": "payment.amount_range", "currency": self.currency,
                                "min": 0, "max": self.maximum // 10_000})
        return {"vct": "mandate.payment.open.1", "iat": self.issued, "exp": self.expires, "constraints": constraints}

    def signed(self, private):
        ed, _ = signing._crypto()
        if not isinstance(private, ed.Ed25519PrivateKey):
            raise ValueError("expected an Ed25519 user key")
        body = self.body()
        signature = private.sign(DOMAIN + canonical(body))
        return {"body": body, "signature": base64.b64encode(signature).decode()}

    @classmethod
    def verify(cls, envelope, public):
        """Verify against a pinned user key. Never accept a key, algorithm or extra constraints from the sender."""
        try:
            if type(envelope) is not dict or set(envelope) != {"body", "signature"}:
                raise ValueError
            body = envelope["body"]
            terms = body["constraints"]
            intent = terms[2]
            mandate = cls(
                intent["tenant"], intent["human"], intent["task"], terms[0]["allowed"][0]["name"],
                intent["sku"], intent["category"], intent["currency"], intent["maximum_micros"],
                body["iat"], body["exp"],
            )
            expected = canonical(mandate.body())
            encoded = envelope["signature"]
            if type(encoded) is not str or len(encoded) != 88 or expected != canonical(body):
                raise ValueError
            signature = base64.b64decode(encoded, validate=True)
            if len(signature) != 64 or base64.b64encode(signature).decode() != encoded:
                raise ValueError
            pinned(public)
            check_ed(public, signature, DOMAIN + expected)
            return mandate
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError, OverflowError):
            raise PermissionError("invalid payment mandate") from None

    def check_scope(self, tenant, subject, quote, now):
        if not self.issued <= now < self.expires:
            return "mandate_inactive"
        if (self.tenant, self.human, self.task) != (tenant, subject.human, subject.task):
            return "mandate_subject"
        if self.merchant != quote.merchant:
            return "mandate_merchant"
        if (self.sku, self.category) != (quote.sku, quote.category):
            return "mandate_product"
        if self.currency != quote.currency:
            return "mandate_currency"
        return ""

    def check(self, tenant, subject, quote, now):
        why = self.check_scope(tenant, subject, quote, now)
        if why:
            return why
        if quote.amount > self.maximum:
            return "mandate_ceiling"
        return ""
