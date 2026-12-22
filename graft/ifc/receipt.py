"""Steiner stnr-receipt-v1 and v2, with exact byte ranges and out-of-band trust anchors."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import asdict, dataclass

from graft import signing
from graft.guard import canonical
from graft.ledger import integer
from graft.policy import strict_json

CONFIDENTIALITY = ("PUBLIC", "INTERNAL", "CONFIDENTIAL", "SECRET_REDACTED")
INTEGRITY = ("UNTRUSTED_EXTERNAL", "VERIFIED_USER", "AUTHORITATIVE_CODE_POLICY")
LABEL_DOMAIN = b"graft ifc labels v1\n"
MAX_BYTES = 1 << 20
MAX_SPANS = 4096
VERSIONS = ("stnr-receipt-v1", "stnr-receipt-v2")
INVALID = (ValueError, KeyError, TypeError, RecursionError, OverflowError)


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def decode(text, size=None):
    if not isinstance(text, str):
        raise ValueError("base64url expected")
    raw = base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    if encode(raw) != text or (size is not None and len(raw) != size):
        raise ValueError("invalid signature encoding or length")
    return raw


def check_ed(public, signature, message):
    # Match the strict reader profile even on backends accepting a small-order R.
    point = signing._decompress(signature[:32])
    if point is None or signing._equal(signing._mul(8, point), (0, 1, 1, 0)):
        raise ValueError("invalid Ed25519 commitment")
    try:
        from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        if not signing.verify(public, message, signature):
            raise ValueError("invalid Ed25519 signature") from None
        return
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(signature, message)
    except (InvalidSignature, UnsupportedAlgorithm):
        raise ValueError("invalid or unsupported Ed25519 signature") from None


def _check_pq(public, signature, message):
    try:
        from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
        from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PublicKey
    except ImportError:
        raise ValueError("ML-DSA-65 verifier unavailable") from None
    try:
        MLDSA65PublicKey.from_public_bytes(public).verify(signature, message)
    except (InvalidSignature, UnsupportedAlgorithm):
        raise ValueError("invalid or unsupported ML-DSA-65 signature") from None


def pinned(public):
    if type(public) is not bytes or len(public) != 32 or signing._public_point(public) is None:
        raise ValueError("pinned Ed25519 public key required")


def tenant_id(value):
    if type(value) is not str or not re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", value):
        raise ValueError("invalid read partition")
    return value


def hex_digest(value):
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("invalid SHA-256 digest")
    return value


def _number(value):
    if type(value) is not int or not 0 <= value < 2**53:
        raise ValueError("expected unsigned, interoperable integer")
    return value


def parse(raw: bytes, limit=MAX_BYTES):
    if type(raw) is not bytes or len(raw) > limit:
        raise ValueError("invalid or oversized IFC input")
    return strict_json(raw.decode("utf-8"))


def record(value, fields):
    """Reject extensions, restore Rust struct order before checking a classical signature."""
    if type(value) is not dict or set(value) != set(fields):
        raise ValueError("unexpected IFC fields")
    return {k: value[k] for k in fields}


@dataclass(frozen=True)
class ReadTrust:
    reader: bytes
    corpus_sha256: str
    scope_policy_sha256: str | None
    pq_public: bytes | None = None
    label_authority: bytes | None = None
    max_age: int = 300

    def __post_init__(self):
        pinned(self.reader)
        hex_digest(self.corpus_sha256)
        if self.scope_policy_sha256 is not None:
            hex_digest(self.scope_policy_sha256)
        if self.pq_public is not None and (type(self.pq_public) is not bytes or len(self.pq_public) != 1952):
            raise ValueError("pinned ML-DSA-65 public key required")
        if self.label_authority is not None:
            pinned(self.label_authority)
            if self.label_authority == self.reader:
                raise ValueError("label publisher and reader must differ")
        integer(self.max_age)


@dataclass(frozen=True)
class Label:
    confidentiality: str
    integrity: str
    tenant_id: str | None = None
    read_at: int | None = None

    def __post_init__(self):
        if self.confidentiality not in CONFIDENTIALITY or self.integrity not in INTEGRITY:
            raise ValueError("unknown label")
        if self.tenant_id is not None:
            tenant_id(self.tenant_id)
        if self.read_at is not None:
            _number(self.read_at)


@dataclass(frozen=True)
class Read:
    upstream: str
    session: str
    created_unix: int
    spans: tuple[tuple[str, int, int], ...]
    merkle_root: str
    max_confidentiality_seen: str
    min_integrity_seen: str
    distinct_tenants_seen: tuple[str, ...]
    untrusted_artifact_hashes: tuple[str, ...]
    last_untrusted: int | None


def merkle_root(spans):
    """RFC 6962 tree shape, Steiner leaf framing. Promote an odd node unchanged."""
    nodes = []
    for artifact, start, end in spans:
        data = bytes.fromhex(artifact) + start.to_bytes(8, "big") + end.to_bytes(8, "big")
        nodes.append(hashlib.sha256(b"\x00stnr-leaf-v1" + data).digest())
    if not nodes:
        return sha(b"")
    while len(nodes) > 1:
        nodes = [
            hashlib.sha256(b"\x01" + nodes[i] + nodes[i + 1]).digest() if i + 1 < len(nodes) else nodes[i]
            for i in range(0, len(nodes), 2)
        ]
    return nodes[0].hex()


def _ranges(raw):
    rows = parse(raw)
    if type(rows) is not list or not 0 < len(rows) <= MAX_SPANS:
        raise ValueError("missing or excessive byte spans")
    spans = []
    for row in rows:
        if type(row) is not list or len(row) != 3:
            raise ValueError("invalid byte span")
        artifact, start, end = row
        if _number(start) > _number(end):
            raise ValueError("inverted byte span")
        spans.append((hex_digest(artifact), start, end))
    if spans != sorted(set(spans)):
        raise ValueError("byte spans must be sorted and distinct")
    return tuple(spans)


def sign_labels(private, receipt: bytes, labels):
    """Offline label authority. Include every label when identical bytes occur in multiple partitions."""
    entries = {}
    for artifact, values in labels.items():
        group = [values] if isinstance(values, Label) else list(values)
        if not group or not all(isinstance(item, Label) for item in group):
            raise ValueError("nonempty artifact labels required")
        entries[hex_digest(artifact)] = [asdict(item) for item in group]
    body = {"format": "graft-ifc-labels/1", "upstream": sha(receipt), "labels": entries}
    return canonical({"body": body, "signature": encode(private.sign(LABEL_DOMAIN + canonical(body)))})


def summarize(groups, root, created):
    observed = [(artifact, item) for artifact, group in groups.items() for item in group]
    if not observed or any(label.read_at is not None and label.read_at > created for _, label in observed):
        raise ValueError("missing labels or future read")
    low = [(a, v) for a, v in observed if v.integrity == "UNTRUSTED_EXTERNAL"]
    summary = {
        "max_confidentiality_seen": max((v.confidentiality for _, v in observed), key=CONFIDENTIALITY.index),
        "min_integrity_seen": min((v.integrity for _, v in observed), key=INTEGRITY.index),
        "distinct_tenants_seen": sorted({v.tenant_id for _, v in observed if v.tenant_id is not None}),
        "untrusted_artifact_hashes": sorted({a for a, _ in low}),
        "merkle_root": root,
    }
    return summary, max((created if v.read_at is None else v.read_at for _, v in low), default=None)


def _labels(raw, public, upstream, artifacts, root, created):
    obj = record(parse(raw), ("body", "signature"))
    body = record(obj["body"], ("format", "upstream", "labels"))
    check_ed(public, decode(obj["signature"], 64), LABEL_DOMAIN + canonical(body))
    entries = body["labels"]
    if (
        body["format"] != "graft-ifc-labels/1" or body["upstream"] != upstream
        or type(entries) is not dict or set(entries) != artifacts
    ):
        raise ValueError("unbound or incomplete label attestation")
    groups = {}
    for artifact, group in entries.items():
        if type(group) is not list or not group:
            raise ValueError("unlabelled artifact")
        groups[artifact] = [Label(**item) for item in group]
    return summarize(groups, root, created)


def _summary(value, root, artifacts):
    summary = record(value, (
        "max_confidentiality_seen", "min_integrity_seen", "distinct_tenants_seen",
        "untrusted_artifact_hashes", "merkle_root",
    ))
    tenants = summary["distinct_tenants_seen"]
    untrusted = summary["untrusted_artifact_hashes"]
    if (
        summary["max_confidentiality_seen"] not in CONFIDENTIALITY
        or summary["min_integrity_seen"] not in INTEGRITY
        or summary["merkle_root"] != root
        or type(tenants) is not list or tenants != sorted({tenant_id(t) for t in tenants})
        or type(untrusted) is not list or untrusted != sorted(set(untrusted))
        or not set(untrusted) <= artifacts
        or bool(untrusted) != (summary["min_integrity_seen"] == "UNTRUSTED_EXTERNAL")
    ):
        raise ValueError("inconsistent read summary")
    return summary


def _verify(raw, leaves, trust, session, labels):
    hybrid = trust.pq_public is not None
    item = record(parse(raw), ("body", "signature", "pq_sig") if hybrid else ("body", "signature"))
    native = "session_ifc_summary" in item["body"]
    fields = [
        "version", "session", "created_unix", "corpus_sha256", "scope_policy_sha256",
        "revealed", "citations", "tokens", "kid", "pubkey",
    ]
    if native:
        fields.append("session_ifc_summary")
    if hybrid:
        fields.append("pq_pubkey")
    body = record(item["body"], fields)
    leveled = body["version"] == "stnr-receipt-v2"
    if (
        body["version"] not in VERSIONS or (leveled and not native) or body["pubkey"] != trust.reader.hex()
        or not isinstance(session, str) or not session or body["session"] != session
        or not isinstance(body["kid"], str) or not body["kid"]
        or body["scope_policy_sha256"] != trust.scope_policy_sha256
        or body["corpus_sha256"] != trust.corpus_sha256
        or (hybrid and (not native or body["pq_pubkey"] != trust.pq_public.hex()))
    ):
        raise ValueError("untrusted receipt binding")
    created = _number(body["created_unix"])
    spans = _ranges(leaves)
    artifacts = {s[0] for s in spans}
    root = merkle_root(spans)
    revealed = body["revealed"] = record(
        body["revealed"], ("leaves", "merkle_root", "levels") if leveled else ("leaves", "merkle_root"),
    )
    cites = body["citations"] = record(body["citations"], ("checked", "verified", "out_of_scope"))
    tokens = body["tokens"] = record(body["tokens"], ("tokenizer", "turns", "emitted", "ledger_prefix"))
    if (
        _number(revealed["leaves"]) != len(spans) or revealed["merkle_root"] != root
        or _number(cites["checked"]) < len(spans) or _number(cites["verified"]) != cites["checked"]
        or _number(cites["out_of_scope"]) != 0 or not isinstance(tokens["tokenizer"], str)
    ):
        raise ValueError("incomplete or inconsistent read evidence")
    if leveled:
        # How much of each range was shown: 1 its name, 2 an excerpt, 3 its text. Any of them is a read.
        levels = revealed["levels"]
        if type(levels) is not list or len(levels) != len(spans) or any(type(n) is not int or not 1 <= n <= 3
                                                                       for n in levels):
            raise ValueError("incomplete or inconsistent read evidence")
    _number(tokens["turns"])
    _number(tokens["emitted"])
    if tokens["ledger_prefix"] is not None:
        _number(tokens["ledger_prefix"])
    if native:
        body["session_ifc_summary"] = _summary(body["session_ifc_summary"], root, artifacts)
    if hybrid:
        message = canonical({
            "domain": "steiner-evidence-v1", "suite": "Ed25519+ML-DSA-65", "body": body,
            "pubkey": body["pubkey"], "pq_pubkey": body["pq_pubkey"],
        })
    else:
        message = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
    check_ed(trust.reader, decode(item["signature"], 64), message)
    if hybrid:
        _check_pq(trust.pq_public, decode(item["pq_sig"], 3309), message)

    upstream = sha(raw)
    if trust.label_authority is not None:
        summary, last = _labels(labels, trust.label_authority, upstream, artifacts, root, created)
        if native and body["session_ifc_summary"] != summary:
            raise ValueError("label authority disagrees with native summary")
    elif not native or labels is not None:
        raise ValueError("missing native IFC or untrusted label authority")
    else:
        summary = body["session_ifc_summary"]
        # Steiner attests a session snapshot. Without trusted event times, use its creation as an upper bound.
        last = created if summary["untrusted_artifact_hashes"] else None
    return Read(
        upstream, session, created, spans, root, summary["max_confidentiality_seen"], summary["min_integrity_seen"],
        tuple(summary["distinct_tenants_seen"]), tuple(summary["untrusted_artifact_hashes"]), last,
    )


def verify_read(receipt: bytes, leaves: bytes, trust: ReadTrust, *, session: str, labels: bytes | None = None) -> Read:
    """Verify signatures and the complete read set. Ledger time and rollback checks belong to Bound.check."""
    if not isinstance(trust, ReadTrust):
        raise ValueError("missing reader trust")
    try:
        return _verify(receipt, leaves, trust, session, labels)
    except INVALID as exc:
        raise ValueError("invalid Steiner read receipt") from exc
