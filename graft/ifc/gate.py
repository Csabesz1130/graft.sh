"""Atomic information-flow checks shared by tool and payment adapters."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from types import MappingProxyType

from graft.guard import digest
from graft.ledger import Conflict, identifier

from .mandate import WebAuthn, approved, domain_name
from .receipt import (
    CONFIDENTIALITY,
    INTEGRITY,
    ReadTrust,
    hex_digest,
    pinned,
    sha,
    tenant_id,
    verify_read,
)


@dataclass(frozen=True)
class Sink:
    """Trusted adapter metadata. Destinations must be fixed by the provider route."""

    effect: str
    channel: str = "internal"
    domain: str | None = None

    def __post_init__(self):
        if self.effect not in ("money_out", "external_egress", "account_admin", "code_merge", "low_risk"):
            raise ValueError("unrecognized sink effect")
        if self.channel not in ("internal", "domain", "public_webhook", "third_party_email"):
            raise ValueError("unrecognized delivery channel")
        if self.channel == "domain":
            domain_name(self.domain)
        elif self.domain is not None:
            raise ValueError("only a fixed domain route may specify a host")

    def blocks_secret(self, approved_domains):
        if self.channel == "domain":
            return self.domain not in approved_domains
        return self.channel != "internal" or self.effect == "external_egress"


def required(ledger, sql, tenant, policy_sha256):
    """Call inside reserve() when a worker has no IFC configuration."""
    return ledger.fact(sql, tenant, "ifc-policy", policy_sha256) is not None


@dataclass(frozen=True)
class Gate:
    trust: ReadTrust
    tenant: str
    human: str
    session: str
    sinks: Mapping[str, Sink]
    user_key: bytes | None = None
    approved_domains: frozenset[str] = frozenset()
    aggregator: bool = False
    webauthn: WebAuthn | None = None

    def __post_init__(self):
        tenant_id(self.tenant)
        identifier(self.human)
        if not isinstance(self.trust, ReadTrust) or type(self.aggregator) is not bool:
            raise ValueError("invalid IFC authority")
        if type(self.session) is not str or not 1 <= len(self.session.encode()) <= 256:
            raise ValueError("expected an authenticated session ID")
        sinks = {identifier(name): sink for name, sink in self.sinks.items()}
        if not sinks or not all(type(sink) is Sink for sink in sinks.values()):
            raise ValueError("nonempty trusted sink registry required")
        object.__setattr__(self, "sinks", MappingProxyType(sinks))
        if not isinstance(self.approved_domains, frozenset):
            raise ValueError("expected immutable domain allowlist")
        for host in self.approved_domains:
            domain_name(host)
        keys = [self.trust.reader]
        if self.trust.label_authority is not None:
            keys.append(self.trust.label_authority)
        if self.user_key is not None:
            pinned(self.user_key)
            keys.append(self.user_key)
        if self.webauthn is not None:
            if type(self.webauthn) is not WebAuthn:
                raise ValueError("invalid enrolled WebAuthn credential")
            keys.append(self.webauthn.public)
        if len(set(keys)) != len(keys):
            raise ValueError("distinct keys required for each IFC role")

    @property
    def policy(self):
        return digest({
            "format": "graft-ifc-policy/1", "tenant": self.tenant, "reader": sha(self.trust.reader),
            "pq": sha(self.trust.pq_public) if self.trust.pq_public is not None else None,
            "labels": sha(self.trust.label_authority) if self.trust.label_authority is not None else None,
            "scope": self.trust.scope_policy_sha256, "max_age": self.trust.max_age,
            "sinks": {name: asdict(sink) for name, sink in self.sinks.items()},
            "approved_domains": sorted(self.approved_domains),
        })

    @property
    def grant(self):
        return digest({
            "policy": self.policy, "human": self.human, "aggregator": self.aggregator,
            "user_key": sha(self.user_key) if self.user_key is not None else None,
            "webauthn": self.webauthn.fingerprint if self.webauthn is not None else None,
        })

    def pin(self, ledger, sql, policy_sha256, *, persist):
        """Activate per policy, with separately pinned per-human keys and aggregation grants."""
        hex_digest(policy_sha256)
        pins = (
            ("ifc-policy", policy_sha256, self.policy),
            ("ifc-grant", digest([policy_sha256, self.human]), self.grant),
        )
        for namespace, key, fingerprint in pins:
            prior = ledger.fact(sql, self.tenant, namespace, key)
            if prior is None and persist:
                ledger.put(sql, self.tenant, namespace, key, fingerprint)
            elif prior is not None and prior != fingerprint:
                raise Conflict("IFC policy changed without migration")

    def bind(self, receipt: bytes, leaves: bytes, *, labels: bytes | None = None, step_up: bytes | None = None):
        return Bound(self, receipt, leaves, labels, step_up)


@dataclass(frozen=True)
class Bound:
    """One immutable session snapshot. Never accept config or a truth-valued verification flag from the tool."""

    gate: Gate
    receipt: bytes
    leaves: bytes
    labels: bytes | None = None
    step_up: bytes | None = None

    def __post_init__(self):
        if (
            type(self.gate) is not Gate or type(self.receipt) is not bytes or type(self.leaves) is not bytes
            or (self.labels is not None and type(self.labels) is not bytes)
            or (self.step_up is not None and type(self.step_up) is not bytes)
        ):
            raise ValueError("immutable read evidence required")

    @property
    def upstream(self):
        return sha(self.receipt)

    @property
    def commitment(self):
        return digest({
            "format": "graft-ifc-binding/1", "grant": self.gate.grant, "session": self.gate.session,
            "corpus": self.gate.trust.corpus_sha256, "upstream": self.upstream, "leaves": sha(self.leaves),
            "labels": sha(self.labels) if self.labels is not None else None,
            "step_up": sha(self.step_up) if self.step_up is not None else None,
        })

    def install(self, ledger, policy_sha256):
        """Trusted startup hook. Pin authorities and routes, never temporary session material."""
        with ledger.atomic(self.gate.tenant) as (sql, _):
            self.gate.pin(ledger, sql, policy_sha256, persist=True)

    def verify(self):
        return verify_read(
            self.receipt, self.leaves, self.gate.trust, session=self.gate.session, labels=self.labels,
        )

    def _advance(self, ledger, sql, now, read, *, persist):
        """A newer signed session must dominate all previously accepted observations, including denied writes."""
        gate = self.gate
        if not read.created_unix <= now < read.created_unix + gate.trust.max_age:
            return "DENIED_EXPIRED_READ_RECEIPT"
        name = digest(["graft-ifc-head/1", gate.session])
        prior = ledger.fact(sql, gate.tenant, "ifc-head", name)
        current = {
            "corpus": gate.trust.corpus_sha256, "created": read.created_unix,
            "confidentiality": CONFIDENTIALITY.index(read.max_confidentiality_seen),
            "integrity": INTEGRITY.index(read.min_integrity_seen),
            "spans": [digest(span) for span in read.spans],
            "tenants": [digest(tenant) for tenant in read.distinct_tenants_seen],
            "untrusted": list(read.untrusted_artifact_hashes),
            "last": read.last_untrusted if read.last_untrusted is not None else -1,
        }
        if prior and (
            prior["corpus"] != current["corpus"] or prior["created"] > current["created"]
            or prior["confidentiality"] > current["confidentiality"] or prior["integrity"] < current["integrity"]
            or prior["last"] > current["last"]
            or any(not set(prior[k]) <= set(current[k]) for k in ("spans", "tenants", "untrusted"))
        ):
            return "DENIED_READ_ROLLBACK"
        if persist and current != prior:
            ledger.put(sql, gate.tenant, "ifc-head", name, current)
        return ""

    def observe(self, ledger, *, policy_sha256):
        """Publish the complete current read before making bytes visible to any write-capable worker."""
        read = self.verify()
        with ledger.atomic(self.gate.tenant) as (sql, now):
            self.gate.pin(ledger, sql, policy_sha256, persist=True)
            why = self._advance(ledger, sql, now, read, persist=True)
            if why:
                raise Conflict(why)
        return read

    def challenge(self, ledger, *, tool, key, arguments, policy_sha256, ttl=120):
        """Issue a one-use WebAuthn challenge for exactly one operation, from trusted server time."""
        gate = self.gate
        if gate.webauthn is None or tool not in gate.sinks:
            raise ValueError("unregistered WebAuthn user or operation")
        read = self.verify()
        with ledger.atomic(gate.tenant) as (sql, now):
            gate.pin(ledger, sql, policy_sha256, persist=True)
            why = self._advance(ledger, sql, now, read, persist=True)
            if why or (read.last_untrusted is not None and read.last_untrusted >= now):
                raise Conflict(why or "challenge must follow last untrusted read")
            action = {
                "tenant": gate.tenant, "human": gate.human, "session": gate.session, "tool": tool,
                "key": key, "arguments": arguments, "policy_sha256": policy_sha256, "upstream": self.upstream,
            }
            return gate.webauthn.issue(ledger, sql, now, action, ttl)

    def check(
        self, ledger, sql, now, *, tenant, human, key, tool, arguments, policy_sha256,
        require_step_up=False, consume=True, destination_domain=None,
    ):
        """Run in the ledger's tenant transaction before RESERVED. Return a durable reason, or the empty string."""
        gate = self.gate
        if tenant != gate.tenant or human != gate.human:
            return "DENIED_IFC_SUBJECT"
        gate.pin(ledger, sql, policy_sha256, persist=consume)
        try:
            read = self.verify()
        except ValueError:
            return "DENIED_INVALID_READ_RECEIPT"
        why = self._advance(ledger, sql, now, read, persist=consume)
        if why:
            return why
        sink = gate.sinks.get(tool)
        if sink is None:
            return "DENIED_UNREGISTERED_SINK"
        if destination_domain is not None:
            try:
                domain_name(destination_domain)
            except ValueError:
                return "DENIED_UNREGISTERED_SINK"
            if sink.domain is not None and destination_domain != sink.domain:
                return "DENIED_UNREGISTERED_SINK"
        seen = read.distinct_tenants_seen
        if seen and seen != (tenant,) and not (gate.aggregator and len(seen) > 1 and tenant in seen):
            return "DENIED_CROSS_TENANT"
        if read.max_confidentiality_seen in ("CONFIDENTIAL", "SECRET_REDACTED") and (
            sink.blocks_secret(gate.approved_domains)
            or (destination_domain is not None and destination_domain not in gate.approved_domains)
        ):
            return "DENIED_SECRET_EGRESS"
        high = (
            require_step_up or sink.effect != "low_risk" or sink.channel != "internal"
            or destination_domain is not None
        )
        tainted = high and read.last_untrusted is not None
        if self.step_up is not None:
            action = {
                "tenant": tenant, "human": human, "session": gate.session, "tool": tool,
                "key": key, "arguments": arguments, "policy_sha256": policy_sha256, "upstream": self.upstream,
            }
            if approved(ledger, sql, now, gate, read, self.step_up, action, consume=consume):
                return ""
            if not tainted:
                return "DENIED_INVALID_STEP_UP"
        return "DENIED_TAINTED_CONTEXT" if tainted else ""
