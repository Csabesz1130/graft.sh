"""One-action Ed25519 mandates and a narrow WebAuthn assertion profile for enrolled credentials."""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass

from graft.guard import canonical, digest
from graft.ledger import identifier, integer

from .receipt import INVALID, check_ed, decode, encode, hex_digest, parse, pinned, record, sha, tenant_id

MANDATE_DOMAIN = b"graft ifc human mandate v1\n"


def domain_name(name):
    if (
        type(name) is not str or len(name) > 253 or "." not in name
        or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in name.split("."))
    ):
        raise ValueError("expected exact lower-case ASCII DNS name")
    return name


def _claims(*, tenant, human, session, tool, key, arguments, policy_sha256, upstream, issued_at, expires):
    if integer(issued_at, 0) >= integer(expires):
        raise ValueError("invalid mandate validity interval")
    return {
        "format": "graft-ifc-mandate/1", "tenant": tenant_id(tenant), "human": identifier(human),
        "session": session, "tool": identifier(tool), "key": identifier(key), "arguments_sha256": digest(arguments),
        "policy_sha256": hex_digest(policy_sha256), "upstream_read_receipt_sha256": hex_digest(upstream),
        "issued_at": issued_at, "expires": expires,
    }


def sign_step_up(private, *, tenant, human, session, tool, key, arguments, policy_sha256, upstream, issued_at, expires):
    """Call on the trusted user side after displaying the full operation and destination."""
    body = _claims(
        tenant=tenant, human=human, session=session, tool=tool, key=key, arguments=arguments,
        policy_sha256=policy_sha256, upstream=upstream, issued_at=issued_at, expires=expires,
    )
    return canonical({"body": body, "signature": encode(private.sign(MANDATE_DOMAIN + canonical(body)))})


def _current(body, now, read):
    return (
        body["issued_at"] <= now < body["expires"]
        and (read.last_untrusted is None or body["issued_at"] > read.last_untrusted)
    )


@dataclass(frozen=True)
class WebAuthn:
    """A previously enrolled, single-device Ed25519 credential for https://<rp_id>."""

    public: bytes
    credential_id: bytes
    rp_id: str

    def __post_init__(self):
        pinned(self.public)
        if type(self.credential_id) is not bytes or not 1 <= len(self.credential_id) <= 1023:
            raise ValueError("invalid WebAuthn credential ID")
        domain_name(self.rp_id)

    @property
    def fingerprint(self):
        return digest([self.public.hex(), encode(self.credential_id), self.rp_id])

    def issue(self, ledger, sql, now, action, ttl):
        if integer(ttl) > 300:
            raise ValueError("challenge validity exceeds five minutes")
        body = _claims(**action, issued_at=now, expires=now + ttl)
        nonce = secrets.token_bytes(32)
        ledger.put(sql, action["tenant"], "ifc-challenge", sha(nonce), {
            "issued_at": now, "expires": now + ttl, "intent": digest(body), "credential": self.fingerprint,
        })
        return encode(nonce)

    def verify(self, ledger, sql, tenant, assertion, action, now, read, *, consume):
        obj = record(assertion, ("type", "id", "response"))
        response = record(obj["response"], ("authenticatorData", "clientDataJSON", "signature"))
        if obj["type"] != "public-key" or obj["id"] != encode(self.credential_id):
            raise ValueError("wrong credential")
        raw = decode(response["clientDataJSON"])
        client = parse(raw, 4096)
        if (
            type(client) is not dict or client.keys() - {"type", "origin", "challenge", "crossOrigin"}
            or client["type"] != "webauthn.get" or client["origin"] != "https://" + self.rp_id
            or client.get("crossOrigin", False) is not False
        ):
            raise ValueError("unexpected client data")
        challenge = sha(decode(client["challenge"], 32))
        expected = ledger.fact(sql, tenant, "ifc-challenge", challenge)
        if not expected or expected["credential"] != self.fingerprint:
            raise ValueError("unknown or consumed challenge")
        body = _claims(**action, issued_at=expected["issued_at"], expires=expected["expires"])
        if digest(body) != expected["intent"] or not _current(body, now, read):
            raise ValueError("stale or unrelated challenge")

        data = decode(response["authenticatorData"], 37)
        # Exactly UP and UV. No extensions, backup flags or attested credential data in this profile.
        if data[:32] != hashlib.sha256(self.rp_id.encode()).digest() or data[32] != 0x05:
            raise ValueError("wrong relying party or authenticator flags")
        check_ed(self.public, decode(response["signature"], 64), data + hashlib.sha256(raw).digest())
        previous = ledger.fact(sql, tenant, "ifc-counter", self.fingerprint, 0)
        count = int.from_bytes(data[33:], "big")
        if (previous or count) and count <= previous:
            raise ValueError("non-increasing authenticator counter")
        if consume:
            ledger.put(sql, tenant, "ifc-counter", self.fingerprint, count)
            ledger.put(sql, tenant, "ifc-challenge", challenge, None)
        return True


def approved(ledger, sql, now, gate, read, proof, action, *, consume):
    try:
        envelope = parse(proof, 16_384)
        if "response" in envelope and gate.webauthn is not None:
            return gate.webauthn.verify(ledger, sql, gate.tenant, envelope, action, now, read, consume=consume)
        if gate.user_key is not None:
            obj = record(envelope, ("body", "signature"))
            supplied = obj["body"]
            body = _claims(**action, issued_at=supplied["issued_at"], expires=supplied["expires"])
            if canonical(supplied) != canonical(body):
                return False
            check_ed(gate.user_key, decode(obj["signature"], 64), MANDATE_DOMAIN + canonical(body))
            return _current(body, now, read)
        return False
    except INVALID:
        return False
