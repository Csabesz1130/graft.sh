"""Ed25519 authorization and outcome records for enterprise transactions."""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

from graft import signing
from graft.guard import canonical, digest
from graft.ledger import Conflict
from graft.policy import strict_json

DOMAIN = b"graft evidence v2\n"
FORMAT = "graft-evidence/2"
LINKED = (
    "tenant_sha256", "subject_sha256", "tool_sha256", "policy_sha256", "policy_version", "arguments_sha256",
    "state_sha256", "upstream_read_receipt_sha256",
)
FIELDS = frozenset({
    "format", "kind", "status", "tx", "key_id", "sequence", "timestamp", "previous", "authorization_sha256",
    "proof_sha256", *LINKED,
})
KINDS = {
    "DISPATCHED": "authorization", "CONFIRMED": "execution", "FAILED": "execution",
    "UNKNOWN": "observation", "RECONCILIATION_REQUIRED": "observation",
}


def _private(path):
    _, ser = signing._crypto()
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError("use a private Ed25519 key file")
    return ser.load_pem_private_key(path.read_bytes(), password=None)


def tenant_hash(tenant):
    return digest(["graft-tenant/1", tenant])


class Signer:
    """Two independent custody roles. Signed statements contain no caller text or provider payload."""

    def __init__(self, authorization, execution):
        ed, _ = signing._crypto()
        self._keys = {"authorization": authorization, "execution": execution}
        if not all(isinstance(key, ed.Ed25519PrivateKey) for key in self._keys.values()):
            raise ValueError("two Ed25519 keys required")
        self.public = authorization.public_key().public_bytes_raw()
        self.execution_public = execution.public_key().public_bytes_raw()
        self.kid, self.execution_kid = signing.key_id(self.public), signing.key_id(self.execution_public)
        if self.kid == self.execution_kid:
            raise ValueError("the two signing roles must differ")

    @classmethod
    def load(cls, authorization, execution):
        return cls(_private(authorization), _private(execution))

    @classmethod
    def ephemeral(cls):
        ed, _ = signing._crypto()
        return cls(ed.Ed25519PrivateKey.generate(), ed.Ed25519PrivateKey.generate())

    def _body(self, tenant, tx, seq, now, status, context, previous, proof):
        kind = KINDS[status]
        role = "authorization" if kind == "authorization" else "execution"
        body = {
            "format": FORMAT,
            "key_id": self.kid if role == "authorization" else self.execution_kid,
            "tx": tx,
            "tenant_sha256": tenant_hash(tenant),
            "kind": kind,
            "status": status,
            "timestamp": now,
            "sequence": seq,
            "previous": previous,
            "authorization_sha256": context.get("authorization_sha256"),
            "proof_sha256": proof,
            "subject_sha256": digest([
                context[k] for k in ("human", "agent", "service", "authority", "approver", "mode")
            ]),
            "tool_sha256": digest(context["tool"]),
            "policy_sha256": context["policy_sha256"],
            "policy_version": context["policy_version"],
            "arguments_sha256": context["arguments_sha256"],
            "upstream_read_receipt_sha256": context["upstream_read_receipt_sha256"],
            "state_sha256": digest({
                "used": context["used_before"], "budget": context["budget"], "record": context["record_sha256"],
            }),
        }
        if not shape(body):
            raise Conflict("invalid receipt fields")
        return role, body

    def issue(self, *args):
        role, body = self._body(*args)
        sig = self._keys[role].sign(DOMAIN + canonical(body))
        return {"body": body, "signature": base64.b64encode(sig).decode()}

    def check_issued(self, item, *args):
        role, expected = self._body(*args)
        if type(item) is not dict or set(item) != {"body", "signature"}:
            raise Conflict("missing signed decision")
        if canonical(item["body"]) != canonical(expected):
            raise Conflict("unexpected signed decision")
        raw = base64.b64decode(item["signature"], validate=True)
        if base64.b64encode(raw).decode() != item["signature"]:
            raise Conflict("noncanonical signature")
        self._keys[role].public_key().verify(raw, DOMAIN + canonical(expected))


def shape(body):
    if type(body) is not dict or set(body) != FIELDS or body["format"] != FORMAT:
        return False
    if type(body["tx"]) is not str or not re.fullmatch("[0-9a-f]{32}", body["tx"]):
        return False
    if not isinstance(body["key_id"], str) or not re.fullmatch("ed25519:[0-9a-f]{16}", body["key_id"]):
        return False
    if any(type(body[k]) is not int or not 1 <= body[k] <= 2**53 - 1 for k in ("policy_version", "sequence")):
        return False
    if type(body["timestamp"]) is not int or not 0 <= body["timestamp"] <= 2**53 - 1:
        return False
    if type(body["status"]) is not str or body["status"] not in KINDS or body["kind"] != KINDS[body["status"]]:
        return False
    nullable = ("previous", "authorization_sha256", "upstream_read_receipt_sha256", "proof_sha256")
    for field in ("previous", *(key for key in body if key.endswith("_sha256"))):
        value = body[field]
        if value is None and field in nullable:
            continue
        if type(value) is not str or not re.fullmatch("[0-9a-f]{64}", value):
            return False
    return (
        (body["kind"] == "authorization") == (body["authorization_sha256"] is None)
        and (body["kind"] == "execution") == (body["proof_sha256"] is not None)
    )


def merkle(receipts):
    """RFC 6962 tree shape with canonical signed envelopes as leaf payloads."""
    level = [hashlib.sha256(b"\x00" + canonical(item)).digest() for item in receipts]
    if not level:
        raise ValueError("empty batch")
    while len(level) > 1:
        level = [
            hashlib.sha256(b"\x01" + level[i] + level[i + 1]).digest() if i + 1 < len(level) else level[i]
            for i in range(0, len(level), 2)
        ]
    return level[0].hex()


def decode(raw):
    obj = strict_json(raw)
    if canonical(obj) != raw:
        raise ValueError("noncanonical evidence")
    return obj
