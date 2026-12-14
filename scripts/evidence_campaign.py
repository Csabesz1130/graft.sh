"""Emit public synthetic compute receipts, rotate both roles and fault-test canonical signed statements."""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import tempfile
import uuid
from pathlib import Path

from graft import evidence as ev
from graft import signing
from graft.gateway import Gateway
from graft.guard import canonical, digest
from graft.identity import Authority, PolicyGrant, Principal, sign_request
from graft.ledger import Ledger
from graft.policy import compile_policy

TENANT = "compute-lab"
TIME = 1800000000
CANARIES = ("fictional-requester", "fictional-agent", "private-project", "provider-note-synthetic",
            "internal-cloud", "project-account", "compute-lab", "private-issuer", "reserve_compute")


def generate(work):
    now = TIME
    policy = compile_policy({
        "format": "graft-policy/1", "id": "compute", "unit": "USD.micro", "version": 1,
        "limit": 2200000, "window_seconds": 3600,
        "rules": {"reserve_compute": {"role": "operator", "maximum": 1000000, "fulfills": "compute"}},
    })
    old, new = ev.Signer.ephemeral(), ev.Signer.ephemeral()
    witness = signing._crypto()[0].Ed25519PrivateKey.generate()
    trust = ev.Trust([
        ev.TrustedKey("authorization", old.public, TIME, revoked_at=TIME + 2),
        ev.TrustedKey("execution", old.execution_public, TIME, valid_until=TIME + 2),
        ev.TrustedKey("authorization", new.public, TIME + 2),
        ev.TrustedKey("execution", new.execution_public, TIME + 2),
        ev.TrustedKey("checkpoint", witness.public_key().public_bytes_raw(), TIME),
    ])
    ledger = Ledger(work / "compute.sqlite", clock=lambda: now, signer=old)
    credentials = {}
    for kid, scopes in (("actor", ["execute/reserve_compute"]), ("owner", ["admin"]), ("auditor", ["reconcile"])):
        p = Principal(TENANT, "fictional-requester-" + kid, "fictional-agent-" + kid, "internal-cloud", "operator",
                      frozenset(scopes), "compute", TIME + 600, frozenset(["project-account"]))
        credentials[kid] = (p, secrets.token_bytes(32))
    grant = PolicyGrant.pin("private-issuer", TENANT, "compute", policy, TIME, TIME + 600)
    authority = Authority(ledger, "compute", credentials, grants=[grant])
    provider_records = {}

    def sign(kid, scope, data):
        return sign_request(credentials[kid][1], kid, uuid.uuid4().hex, now, "compute", scope, data)

    def send(tenant, tx, tool, args):
        ack = {"transaction": tx, "amount": args["amount"], "reference": "provider-note-synthetic" + tx,
               "outcome": "confirmed"}
        provider_records[tx] = ack
        if args["amount"] == 700000:
            raise TimeoutError
        return ack

    gateway = Gateway(authority, policy, send, mode="enforce+receipt")

    def book(index, amount):
        resource = f"private-project-{index}"
        fields = {"resource": resource, "account": "project-account", "state": "open", "created": now,
                  "facts": {}, "obligations": {"compute": amount}}
        gateway.provision(sign("owner", "admin", {**fields, "policy": policy.sha256}), **fields)
        message = {"tool": "reserve_compute",
                   "arguments": {"amount": amount, "resource": resource, "unit": "USD.micro"}}
        payload = gateway.intent(resource, message)
        return gateway.call(sign("actor", "execute/reserve_compute", payload), resource, message)

    def receipts():
        return [r["receipt"] for r in ledger.history(TENANT) if r["receipt"]]

    first = book(1, 600000)
    initial = ev.checkpoint(receipts(), trust, TENANT, witness, now)
    now += 1
    lost = book(2, 700000)
    now += 1
    ledger.signer = new
    tx = lost["tx"]
    settled = gateway.reconcile(sign("auditor", "reconcile", {"tx": tx}), tx, lambda t, key: provider_records[key])
    last = book(3, 800000)
    statuses = [decision["status"] for decision in (first, lost, settled, last)]
    if statuses != ["CONFIRMED", "RECONCILIATION_REQUIRED", "CONFIRMED", "CONFIRMED"]:
        raise AssertionError("unexpected ledger outcomes")
    chain = receipts()
    anchor = ev.checkpoint(chain, trust, TENANT, witness, now + 1, previous=initial)
    if not ev.verify_chain(chain, trust, TENANT, checkpoint=anchor, previous_checkpoint_sha256=digest(initial),
                           require_confirmed=True):
        raise AssertionError("invalid rotated chain")
    if len(provider_records) != 3 or len(chain) != 8:
        raise AssertionError("unexpected dispatch or record count")
    return chain, trust, initial, anchor, witness


def mutations(item, verifier):
    """No pinned receipt manifest here. Parse each altered byte string and verify its own signature."""
    raw = bytearray(canonical(item))
    rejected_encoding = rejected_statement = 0
    if not verifier(item):
        raise ValueError("invalid positive control")
    for position in range(len(raw)):
        for mask in (1, 2, 4, 8, 16, 32, 64, 128):
            raw[position] ^= mask
            try:
                changed = ev.decode(bytes(raw))
            except ev.INVALID:
                rejected_encoding += 1
            else:
                if verifier(changed):
                    raise AssertionError("accepted one-bit modification")
                rejected_statement += 1
            finally:
                raw[position] ^= mask
    return {"bytes": len(raw), "rejected": rejected_encoding + rejected_statement,
            "noncanonical": rejected_encoding, "statement_or_signature": rejected_statement, "accepted": 0}


def run(folder, exhaustive):
    folder.mkdir(mode=0o700, exist_ok=False)
    with tempfile.TemporaryDirectory() as work:
        chain, trust, initial, anchor, witness = generate(Path(work))
    vectors = {
        "compute-evidence": chain, "compute-trust": trust.document(),
        "compute-checkpoint": anchor, "compute-prefix": initial, "compute-inclusion": ev.inclusion(chain, 4),
    }
    for name, value in vectors.items():
        raw = canonical(value)
        if any(marker.encode() in raw for marker in CANARIES):
            raise AssertionError("raw synthetic identifier in export")
        (folder / f"{name}.json").write_bytes(raw)
    verified = 0
    for size in range(1, len(chain) + 1):
        selected = chain[:size]
        checkpoint = ev.checkpoint(selected, trust, TENANT, witness, TIME + 4)
        for index, item in enumerate(selected):
            if not ev.verify_inclusion(item, ev.inclusion(selected, index), checkpoint, trust, TENANT):
                raise AssertionError("valid inclusion refused")
            verified += 1
    pairs = {}
    if exhaustive:
        for index, label in enumerate(["authorization", "execution"]):
            pairs[label] = mutations(chain[index], lambda item: ev.verify_statement(item, trust, TENANT))
        pairs["checkpoint"] = mutations(anchor, lambda item: ev.verify_checkpoint(item, trust, TENANT))
    return {
        "records": len(chain), "root": ev.merkle(chain), "synthetic_clock": TIME,
        "verified_inclusions": verified, "prefixes": len(chain),
        "status_history": [r["body"]["status"] for r in chain],
        "trusted_keys": len(trust.keys), "canary_strings_checked_per_export": len(CANARIES), "canaries_found": 0,
        "one_bit": pairs, "total_rejected": sum(row["rejected"] for row in pairs.values()),
        "files_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.glob("*.json"))},
        "scope": "All single-bit changes in the first two signed envelopes and final checkpoint if --tamper.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tamper", action="store_true")
    options = parser.parse_args()
    print(json.dumps(run(options.out, options.tamper), indent=2))
