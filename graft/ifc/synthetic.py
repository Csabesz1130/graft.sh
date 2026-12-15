"""Generate signed, synthetic Steiner-format read evidence. Never use these keys as production trust anchors."""

from __future__ import annotations

import json

from graft import signing
from graft.guard import canonical, digest
from graft.ledger import integer

from .gate import Gate
from .receipt import Label, ReadTrust, encode, merkle_root, sha, sign_labels, summarize


def issue(
    reads, *, tenant, human, session, sinks, user_key, now, aggregator=False, approved_domains=frozenset(),
    reader_key=None, label_key=None, pq_key=None, webauthn=None,
):
    """Emit a native-wire snapshot, leaves and an independent per-artifact timing attestation."""
    integer(now, 0)
    if not reads:
        raise ValueError("Steiner receipts require at least one observation")
    ed, _ = signing._crypto()
    reader = reader_key if reader_key is not None else ed.Ed25519PrivateKey.generate()
    publisher = label_key if label_key is not None else ed.Ed25519PrivateKey.generate()
    groups = {}
    spans = []
    for index, row in enumerate(reads):
        if type(row["at"]) is not int or row["at"] > 0 or not isinstance(row["source"], str):
            raise ValueError("expected a signed synthetic read at or before now")
        sensitivity = row["sensitivity"]
        integrity = row["integrity"]
        label = Label(
            "SECRET_REDACTED" if sensitivity == "SECRET" else sensitivity,
            "VERIFIED_USER" if integrity == "TRUSTED" else integrity, row["tenant"], now + row["at"],
        )
        artifact = canonical(["synthetic-read", index, row["source"]])
        groups[sha(artifact)] = [label]
        spans.append((sha(artifact), 0, len(artifact)))
    spans.sort()
    root = merkle_root(spans)
    summary, _ = summarize(groups, root, now)
    corpus = sha("\n".join(sorted(groups)).encode())
    scope = digest("graft-ifc-synthetic-scope/1")
    public = reader.public_key().public_bytes_raw()
    pq = pq_key.public_key().public_bytes_raw() if pq_key is not None else None
    trust = ReadTrust(public, corpus, scope, pq_public=pq, label_authority=publisher.public_key().public_bytes_raw())
    gate = Gate(
        trust, tenant, human, session, sinks, user_key=user_key.public_key().public_bytes_raw() if user_key else None,
        aggregator=aggregator, approved_domains=approved_domains, webauthn=webauthn,
    )
    body = {
        "version": "stnr-receipt-v1", "session": session, "created_unix": now, "corpus_sha256": corpus,
        "scope_policy_sha256": scope, "revealed": {"leaves": len(spans), "merkle_root": root},
        "citations": {"checked": len(spans), "verified": len(spans), "out_of_scope": 0},
        "tokens": {"tokenizer": "synthetic", "turns": len(spans), "emitted": 0, "ledger_prefix": None},
        "kid": "synthetic-reader", "pubkey": public.hex(), "session_ifc_summary": summary,
    }
    if pq is not None:
        body["pq_pubkey"] = pq.hex()
        message = canonical({
            "domain": "steiner-evidence-v1", "suite": "Ed25519+ML-DSA-65", "body": body,
            "pubkey": public.hex(), "pq_pubkey": pq.hex(),
        })
    else:
        message = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
    envelope = {"body": body, "signature": encode(reader.sign(message))}
    if pq is not None:
        envelope["pq_sig"] = encode(pq_key.sign(message))
    receipt = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode()
    return gate, receipt, canonical(spans), sign_labels(publisher, receipt, groups)
