"""Out-of-band policy trust and authenticated service credentials. Tool data never names a principal."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from dataclasses import asdict, dataclass

from graft import signing
from graft.guard import canonical, digest
from graft.ledger import Conflict, identifier, integer

POLICY_DOMAIN = b"graft policy grant v1\n"


@dataclass(frozen=True)
class PolicyGrant:
    """Trusted registry record. A gateway accepts exactly one pinned revision per tenant and policy."""

    authority: str
    tenant: str
    audience: str
    name: str
    version: int
    policy_sha256: str
    valid_from: int
    expires: int

    def __post_init__(self):
        for value in (self.authority, self.tenant, self.audience, self.name):
            identifier(value)
        integer(self.version)
        if (
            integer(self.valid_from, 0) >= integer(self.expires)
            or not re.fullmatch(r"[a-f0-9]{64}", self.policy_sha256)
            or self.authority == self.tenant
        ):
            raise ValueError("invalid policy grant")

    @classmethod
    def pin(cls, authority, tenant, audience, policy, valid_from, expires):
        return cls(authority, tenant, audience, policy.name, policy.version, policy.sha256, valid_from, expires)

    def signed(self, private):
        """For the offline policy publisher. Never put this signing key in a service configuration."""
        ed, _ = signing._crypto()
        if not isinstance(private, ed.Ed25519PrivateKey):
            raise ValueError("expected an Ed25519 publisher")
        signature = private.sign(POLICY_DOMAIN + canonical(asdict(self)))
        return {"grant": asdict(self), "signature": base64.b64encode(signature).decode()}

    @classmethod
    def verify(cls, signed, trusted):
        if type(signed) is not dict or set(signed) != {"grant", "signature"}:
            raise PermissionError("missing policy signature")
        grant = cls(**signed["grant"])
        public = trusted.get(grant.authority)
        raw = base64.b64decode(signed["signature"], validate=True)
        if (
            not public
            or base64.b64encode(raw).decode() != signed["signature"]
            or not signing.verify(public, POLICY_DOMAIN + canonical(asdict(grant)), raw)
        ):
            raise PermissionError("untrusted policy")
        return grant

    def matches(self, policy):
        return (policy.name, policy.version, policy.sha256) == (self.name, self.version, self.policy_sha256)


@dataclass(frozen=True)
class Principal:
    tenant: str
    human: str
    agent: str
    service: str
    role: str
    scopes: frozenset[str]
    audience: str
    expires: int
    accounts: frozenset[str]
    per_minute: int = 60

    def __post_init__(self):
        for values in (self.accounts, self.scopes):
            if not isinstance(values, frozenset) or not values:
                raise ValueError("explicit immutable scopes and accounts required")
        for value in (self.tenant, self.human, self.agent, self.service, self.role, self.audience,
                      *self.scopes, *self.accounts):
            identifier(value)
        integer(self.expires)
        integer(self.per_minute)
        if len({self.tenant, self.human, self.agent, self.service}) < 4:
            raise ValueError("distinct registered principals required")
        kinds = set()
        for scope in self.scopes:
            if scope in ("admin", "approve", "review", "reconcile", "audit"):
                if scope != "audit":
                    kinds.add("review" if scope == "reconcile" else scope)
            elif scope.startswith("execute/") and scope[8:]:
                kinds.add("execute")
            else:
                raise ValueError("unknown authority")
        if len(kinds) > 1:
            raise ValueError("separate provisioning, execution, approval and review credentials")

    def require_account(self, account):
        if account not in self.accounts:
            raise PermissionError("account outside credential scope")


@dataclass(frozen=True)
class Authorization:
    human: str
    agent: str
    service: str
    role: str
    policy: str
    owner: str
    approver: str | None


@dataclass(frozen=True)
class Request:
    kid: str
    nonce: str
    timestamp: int
    signature: str


def sign_request(secret, kid, nonce, timestamp, audience, scope, payload):
    """Call only after an adapter has authenticated the user and chosen the business key."""
    if not isinstance(secret, bytes) or len(secret) < 32:
        raise ValueError("use a high entropy service secret of at least 32 bytes")
    message = canonical(["graft-request/2", kid, nonce, timestamp, audience, scope, digest(payload)])
    return Request(kid, nonce, timestamp, hmac.new(secret, message, hashlib.sha256).hexdigest())


class Authority:
    def __init__(self, ledger, audience, credentials, *, grants):
        self.ledger = ledger
        self.audience = identifier(audience)
        self._keys = dict(credentials)
        self._grants = {}
        for grant in grants:
            key = grant.tenant, grant.name
            if key in self._grants or grant.audience != self.audience:
                raise ValueError("ambiguous or mismatched policy grant")
            self._grants[key] = grant
        if not self._keys or not self._grants:
            raise ValueError("a credential registry and a policy grant are required")
        shared = set()
        authorities = {grant.authority for grant in self._grants.values()}
        for kid, (p, secret) in self._keys.items():
            identifier(kid)
            if (
                p.audience != self.audience or not isinstance(secret, bytes) or len(secret) < 32
                or secret in shared or {p.human, p.agent, p.service} & authorities
            ):
                raise ValueError("invalid or reused service binding")
            shared.add(secret)

    def grant(self, principal, policy):
        grant = self._grants.get((principal.tenant, policy.name))
        if not grant or not grant.matches(policy):
            raise PermissionError("unapproved policy")
        return grant

    def rotate(self, kid, replacement, secret):
        """Install a fresh ID for this service. Distribute the registry to all other workers."""
        identifier(replacement)
        if (
            replacement in self._keys or not isinstance(secret, bytes) or len(secret) < 32
            or any(hmac.compare_digest(secret, existing) for _, existing in self._keys.values())
        ):
            raise ValueError("fresh ID and secret required")
        principal, _ = self._keys[kid]
        self.revoke(kid)
        self._keys[replacement] = (principal, secret)

    def revoke(self, kid):
        principal, _ = self._keys[kid]
        with self.ledger.atomic(principal.tenant) as (sql, _):
            self.ledger.put(sql, principal.tenant, "revoked", kid, True)

    def _active(self, sql, now, principal, kid, grant, scope):
        tenant = principal.tenant
        if (
            principal.expires <= now or now < grant.valid_from or now >= grant.expires
            or self.ledger.fact(sql, tenant, "revoked", kid)
        ):
            raise PermissionError("expired, inactive or revoked")
        # A stale worker cannot change the active revision. protect() activates the next one of its own policy. The
        # retired one may then only settle what was already sent under it.
        binding = [grant.authority, grant.version, grant.policy_sha256]
        active = self.ledger.fact(sql, tenant, "policy", grant.name)
        if active is None:
            self.ledger.put(sql, tenant, "policy", grant.name, binding)
        elif active != binding and not (
            scope == "reconcile" and self.ledger.fact(sql, tenant, "policy-retired", grant.policy_sha256) == binding
        ):
            raise Conflict("policy changed without migration")

    @staticmethod
    def subject(principal):
        return digest([principal.tenant, principal.human, principal.agent, principal.service, principal.role])

    def grantee(self, kid, tenant, human, tool, account):
        target = self._keys.get(identifier(kid))
        if not target:
            raise PermissionError("unknown approval grantee")
        executor, _ = target
        if executor.human != human or executor.tenant != tenant or "execute/" + tool not in executor.scopes:
            raise PermissionError("wrong approval grantee")
        executor.require_account(account)
        return executor

    def current_approver(self, sql, now, principal, grant, approval, account, state_hash):
        if not approval or approval["expires"] <= now or approval["record_sha256"] != state_hash:
            return None
        entry = self._keys.get(approval["kid"])
        if not entry:
            return None
        reviewer, _ = entry
        if (
            "approve" not in reviewer.scopes or reviewer.human != approval["human"]
            or reviewer.tenant != principal.tenant or account not in reviewer.accounts
            or reviewer.human in (principal.human, principal.agent, principal.service)
            or reviewer.expires <= now or self.ledger.fact(sql, principal.tenant, "revoked", approval["kid"])
            or approval["policy_sha256"] != grant.policy_sha256 or approval["subject"] != self.subject(principal)
        ):
            return None
        return reviewer.human

    def authenticate(self, request, scope, payload, *, policy):
        if not isinstance(request, Request) or request.kid not in self._keys:
            raise PermissionError("invalid credential")
        principal, secret = self._keys[request.kid]
        grant = self.grant(principal, policy)
        identifier(request.kid)
        if len(identifier(request.nonce)) < 16 or not re.fullmatch(r"[0-9a-f]{64}", request.signature):
            raise PermissionError("invalid authenticator")
        integer(request.timestamp, 0)
        expected = sign_request(secret, request.kid, request.nonce, request.timestamp, self.audience, scope, payload)
        if scope not in principal.scopes or not hmac.compare_digest(expected.signature, request.signature):
            raise PermissionError("unauthorized")

        def consume(sql, now):
            tenant = principal.tenant
            if abs(now - request.timestamp) > 60:
                raise PermissionError("request outside clock tolerance")
            self._active(sql, now, principal, request.kid, grant, scope)
            key = digest([request.kid, request.nonce])
            if self.ledger.fact(sql, tenant, "nonce", key):
                raise PermissionError("replay")
            minute = now // 60
            counts = self.ledger.fact(sql, tenant, "rate", request.kid, {})
            count = counts.get("count", 0) if counts.get("minute") == minute else 0
            if count >= principal.per_minute:
                raise PermissionError("rate exceeded")
            self.ledger.put(sql, tenant, "rate", request.kid, {"minute": minute, "count": count + 1})
            self.ledger.put(sql, tenant, "nonce", key, True)

        return principal, consume
