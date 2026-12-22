"""Ed25519 authorization and outcome records for enterprise transactions."""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from graft import signing
from graft.guard import canonical, digest
from graft.ledger import Conflict, identifier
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
    return digest(["graft-tenant/1", identifier(tenant)])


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


MAX_INT = 2**53 - 1
CHECKPOINT_DOMAIN = b"graft checkpoint v1\n"


@dataclass(frozen=True)
class TrustedKey:
    role: str
    public: bytes
    valid_from: int = 0
    valid_until: int = MAX_INT
    revoked_at: int | None = None

    def __post_init__(self):
        if (
            self.role not in ("authorization", "execution", "checkpoint")
            or type(self.public) is not bytes or signing._public_point(self.public) is None
            or type(self.valid_from) is not int or type(self.valid_until) is not int
            or not 0 <= self.valid_from < self.valid_until <= MAX_INT
            or (self.revoked_at is not None
                and (type(self.revoked_at) is not int or not 0 <= self.revoked_at <= MAX_INT))
        ):
            raise ValueError("invalid pinned signing key")

    @property
    def kid(self):
        return signing.key_id(self.public)

    def permits(self, role, timestamp):
        return (
            role == self.role and self.valid_from <= timestamp < self.valid_until
            and (self.revoked_at is None or timestamp < self.revoked_at)
        )


def _base64(text, size):
    raw = base64.b64decode(text, validate=True)
    if len(raw) != size or base64.b64encode(raw).decode() != text:
        raise ValueError("invalid base64")
    return raw


class Trust:
    """The verifier pins this registry outside the receipt bundle. Each ID has only one role."""

    def __init__(self, keys):
        registry = {}
        for key in keys:
            if key.kid in registry:
                raise ValueError("duplicate or reused signing key")
            registry[key.kid] = key
        if not registry:
            raise ValueError("no trusted keys")
        self.keys = MappingProxyType(registry)

    @classmethod
    def pair(cls, authorization, execution):
        return cls([TrustedKey("authorization", authorization), TrustedKey("execution", execution)])

    def document(self):
        return {
            "format": "graft-trust/1",
            "keys": [{
                "role": k.role, "public": base64.b64encode(k.public).decode(), "valid_from": k.valid_from,
                "valid_until": k.valid_until, "revoked_at": k.revoked_at,
            } for k in self.keys.values()],
        }

    @classmethod
    def parse(cls, raw):
        document = strict_json(raw)
        if (
            type(document) is not dict or set(document) != {"format", "keys"}
            or document["format"] != "graft-trust/1" or type(document["keys"]) is not list
        ):
            raise ValueError("invalid trust registry")
        keys = []
        for row in document["keys"]:
            if type(row) is not dict or set(row) != {"role", "public", "valid_from", "valid_until", "revoked_at"}:
                raise ValueError("invalid trust entry")
            keys.append(TrustedKey(**{**row, "public": _base64(row["public"], 32)}))
        return cls(keys)

    def authenticate(self, item, role, domain):
        body = item["body"]
        key = self.keys[body["key_id"]]
        if not key.permits(role, body["timestamp"]):
            return False
        return signing.verify(key.public, domain + canonical(body), _base64(item["signature"], 64))


INVALID = (ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError, IndexError)


def verify_statement(item, trust, tenant, *, upstream=None):
    """Check statement identity, role, format and signature. This alone never proves chain completeness."""
    try:
        if type(item) is not dict or set(item) != {"body", "signature"} or not shape(item["body"]):
            return False
        body = item["body"]
        if body["tenant_sha256"] != tenant_hash(tenant):
            return False
        if upstream is not None and body["upstream_read_receipt_sha256"] != upstream:
            return False
        role = "authorization" if body["kind"] == "authorization" else "execution"
        return trust.authenticate(item, role, DOMAIN)
    except INVALID:
        return False


def verify_chain(receipts, trust, tenant, *, root=None, upstream=None, complete=True, checkpoint=None,
                 require_confirmed=False, previous_checkpoint_sha256=None):
    """Verify a tenant stream from genesis, including interleaved transactions and later key epochs.

    Without `root` or `checkpoint` this cannot tell that records were cut off the end: a prefix whose transactions
    are all settled is a valid chain too. `complete` is about open transactions, not missing records."""
    from graft.ledger import EDGES

    try:
        if type(receipts) is not list or not receipts:
            return False
        if root is not None and merkle(receipts) != root:
            return False
        if previous_checkpoint_sha256 is not None and checkpoint is None:
            return False
        if checkpoint is not None:
            if not verify_checkpoint(checkpoint, trust, tenant, previous=previous_checkpoint_sha256):
                return False
            anchor = checkpoint["body"]
            if (
                anchor["size"] != len(receipts) or anchor["root"] != merkle(receipts)
                or anchor["head"] != digest(receipts[-1])
                or anchor["sequence"] != receipts[-1]["body"]["sequence"]
                or anchor["timestamp"] < receipts[-1]["body"]["timestamp"]
            ):
                return False
        previous = None
        sequence, stamp = 0, 0
        pending, seen = {}, set()
        for item in receipts:
            if not verify_statement(item, trust, tenant, upstream=upstream):
                return False
            body = item["body"]
            if body["previous"] != previous or body["sequence"] <= sequence or body["timestamp"] < stamp:
                return False
            tx, status = body["tx"], body["status"]
            if body["kind"] == "authorization":
                if tx in seen:
                    return False
                seen.add(tx)
                pending[tx] = (body, digest(item), status)
            else:
                auth, commitment, prior = pending[tx]
                if (
                    body["authorization_sha256"] != commitment or status not in EDGES.get(prior, ())
                    or any(body[k] != auth[k] for k in LINKED)
                ):
                    return False
                if status in ("CONFIRMED", "FAILED"):
                    if require_confirmed and status == "FAILED":
                        return False
                    del pending[tx]
                else:
                    pending[tx] = (auth, commitment, status)
            previous, sequence, stamp = digest(item), body["sequence"], body["timestamp"]
        return not pending or (not complete and not require_confirmed)
    except INVALID:
        return False


def checkpoint(receipts, trust, tenant, private, timestamp, *, previous=None):
    """Sign the exact current prefix. Store this envelope or its digest on independent storage."""
    if not verify_chain(receipts, trust, tenant, complete=False):
        raise ValueError("invalid history")
    if previous is not None:
        size = previous["body"]["size"]
        if (
            size >= len(receipts) or previous["body"]["timestamp"] > timestamp
            or not verify_chain(receipts[:size], trust, tenant, checkpoint=previous, complete=False)
        ):
            raise ValueError("checkpoint is not a trusted prefix")
    body = {
        "format": "graft-checkpoint/1", "key_id": signing.key_id(private.public_key().public_bytes_raw()),
        "tenant_sha256": tenant_hash(tenant), "size": len(receipts), "root": merkle(receipts),
        "head": digest(receipts[-1]), "sequence": receipts[-1]["body"]["sequence"], "timestamp": timestamp,
        "previous": digest(previous) if previous is not None else None,
    }
    signature = private.sign(CHECKPOINT_DOMAIN + canonical(body))
    envelope = {"body": body, "signature": base64.b64encode(signature).decode()}
    if not verify_chain(receipts, trust, tenant, checkpoint=envelope, complete=False):
        raise ValueError("invalid checkpoint key, time or prefix")
    return envelope


def verify_checkpoint(item, trust, tenant, *, previous=None):
    try:
        if type(item) is not dict or set(item) != {"body", "signature"}:
            return False
        body = item["body"]
        fields = {"format", "key_id", "tenant_sha256", "size", "root", "head", "sequence", "timestamp", "previous"}
        if type(body) is not dict or set(body) != fields or body["format"] != "graft-checkpoint/1":
            return False
        if body["tenant_sha256"] != tenant_hash(tenant) or (previous is not None and body["previous"] != previous):
            return False
        if any(type(body[k]) is not int or not 1 <= body[k] <= MAX_INT for k in ("size", "sequence")):
            return False
        if type(body["timestamp"]) is not int or not 0 <= body["timestamp"] < MAX_INT:
            return False
        if body["sequence"] < body["size"]:
            return False
        for key in ("root", "head", "previous"):
            if key == "previous" and body[key] is None:
                continue
            if type(body[key]) is not str or not re.fullmatch("[a-f0-9]{64}", body[key]):
                return False
        return trust.authenticate(item, "checkpoint", CHECKPOINT_DOMAIN)
    except INVALID:
        return False


def inclusion(receipts, index):
    """Return sibling hashes from leaf to root. Odd levels promote the unpaired node."""
    if type(index) is not int or not 0 <= index < len(receipts):
        raise ValueError("invalid position")
    path = []
    position = index
    level = [hashlib.sha256(b"\x00" + canonical(item)).digest() for item in receipts]
    while len(level) > 1:
        sibling = position ^ 1
        if sibling < len(level):
            path.append(level[sibling].hex())
        position //= 2
        level = [
            hashlib.sha256(b"\x01" + level[i] + level[i + 1]).digest() if i + 1 < len(level) else level[i]
            for i in range(0, len(level), 2)
        ]
    return {"index": index, "siblings": path}


def verify_inclusion(item, proof, anchor, trust, tenant):
    """Prove membership of one signed record, without asserting a complete economic transaction."""
    try:
        if not verify_checkpoint(anchor, trust, tenant) or not verify_statement(item, trust, tenant):
            return False
        if type(proof) is not dict or set(proof) != {"index", "siblings"} or type(proof["siblings"]) is not list:
            return False
        width, position = anchor["body"]["size"], proof["index"]
        if type(position) is not int or not 0 <= position < width:
            return False
        if item["body"]["timestamp"] > anchor["body"]["timestamp"]:
            return False
        if item["body"]["sequence"] > anchor["body"]["sequence"]:
            return False
        node = hashlib.sha256(b"\x00" + canonical(item)).digest()
        used = 0
        while width > 1:
            if (position ^ 1) < width:
                raw = proof["siblings"][used]
                if not re.fullmatch("[a-f0-9]{64}", raw):
                    return False
                sibling = bytes.fromhex(raw)
                pair = sibling + node if position % 2 else node + sibling
                node = hashlib.sha256(b"\x01" + pair).digest()
                used += 1
            position //= 2
            width = (width + 1) // 2
        return len(proof["siblings"]) == used and node.hex() == anchor["body"]["root"]
    except INVALID:
        return False
