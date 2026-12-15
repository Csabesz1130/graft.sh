"""Verify archived synthetic signatures against the included public keys. No network or provider calls."""

from __future__ import annotations

import hashlib
import json
import tempfile
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path

from graft import evidence
from graft.guard import canonical, digest
from graft.ifc import Gate, ReadTrust, Sink, verify_read
from graft.ifc.mandate import MANDATE_DOMAIN
from graft.ifc.receipt import check_ed, decode
from graft.ledger import Ledger
from graft.observatory import HUMAN, TOOL_KEY, refund_policy
from graft.policy import strict_json
from scripts.steiner_ifc import SOURCES, require, sha


def _pins(proof):
    return ReadTrust(
        bytes.fromhex(proof["reader_hex"]), proof["corpus_sha256"], proof["scope_sha256"],
        label_authority=bytes.fromhex(proof["label_authority_hex"]),
        pq_public=bytes.fromhex(proof["pq_public_hex"]) if "pq_public_hex" in proof else None,
    )


def _action(row, root):
    proof = row["proof"]
    raw = proof["read"].encode()
    public = bytes.fromhex(proof["human_hex"])
    signed = proof["mandate"].encode() if proof["mandate"] else None
    tenant, amount = proof["tenant"], row["amount_cents"]
    gate = Gate(_pins(proof), tenant, HUMAN, row["read_before_mutation"]["session"],
                {"refund": Sink("money_out")}, user_key=public)
    bound = gate.bind(raw, proof["leaves"].encode(), labels=proof["labels"].encode(), step_up=signed)
    read = bound.verify()
    require(canonical(asdict(read)) == canonical(row["read_before_mutation"]), "different read evidence")
    if row["name"] == "steiner_self_test":
        intent = row["intent"].encode()
        require(proof["resource"] == sha(intent) and read.session == "synthetic-refund-" + sha(intent),
                "incorrect native intent binding")
        require(strict_json(intent)["amount_cents"] == amount, "incorrect native amount")
    else:
        docs = {}
        for name, (_, symbol, text) in SOURCES.items():
            raw_doc = f'def {symbol}():\n    """{text}"""\n    return "{name}"\n'.encode()
            docs[sha(raw_doc)] = raw_doc
        require(sha("\n".join(sorted(docs)).encode()) == proof["corpus_sha256"], "corpus mismatch")
        for artifact, start, end in read.spans:
            require(0 <= start < end <= len(docs[artifact]), "incorrect span")
    args = {"resource": proof["resource"], "unit": "USD.cent", "amount": amount}
    policy = refund_policy("refund")
    if signed:
        mandate = strict_json(signed)
        body = mandate["body"]
        check_ed(public, decode(mandate["signature"], 64), MANDATE_DOMAIN + canonical(body))
        target = dict(args, amount=amount + 1) if row["step_up"] == "changed_args" else args
        require(body["arguments_sha256"] == digest(target), "unexpected step-up payload")
        require(body["upstream_read_receipt_sha256"] == read.upstream, "unexpected upstream")
    if row["tamper"]:
        damaged = bytearray(raw)
        damaged[damaged.index(b'"signature":"') + len(b'"signature":"')] ^= 1
        bound = replace(bound, receipt=bytes(damaged))
    ledger = Ledger(root / "local.db", clock=lambda: read.created_unix + 1)
    with ledger.atomic(tenant) as (sql, now):
        result = bound.check(
            ledger, sql, now, tenant=tenant, human=HUMAN, key=TOOL_KEY, tool="refund",
            arguments=args, policy_sha256=policy.sha256,
        )
    require(result == row["reason"], "IFC decision mismatch")
    chain = proof["chain"]
    require([digest(item) for item in chain] == row["receipt_sha256"], "write commitment mismatch")
    require(row["account_limit_cents"] == policy.limit, "incorrect policy limit")
    if result:
        require(not chain and not row["dispatches"] and not row["used_cents"], "unexpected charge")
        require(row["events"] == ["PROPOSED", "DENIED"] and row["status"] == "DENIED", "incorrect denial")
    else:
        trust = evidence.Trust.parse(canonical(proof["trust"]))
        require(evidence.verify_chain(chain, trust, tenant, root=proof["root"], upstream=read.upstream,
                                      require_confirmed=True), "invalid execution chain")
        auth = chain[0]["body"]
        require(auth["arguments_sha256"] == digest(args), "authorization amount mismatch")
        require(auth["policy_sha256"] == policy.sha256 and auth["policy_version"] == policy.version
                and auth["tool_sha256"] == digest("refund"), "different tool or policy")
        tx = auth["tx"]
        ack = {"transaction": tx, "amount": amount, "outcome": "confirmed", "reference": "local-" + tx}
        require(chain[-1]["body"]["proof_sha256"] == digest(ack), "different synthetic provider reference")
        require(row["status"] == "CONFIRMED" and row["used_cents"] == amount and row["dispatches"] == 1,
                "incorrect final state")
    require(row["confirmation_verified"] == bool(chain), "unexpected confirmation flag")


def _negative_controls(clean):
    """Damage a separate copy of the archived proof for each check."""
    rejected = []
    for field in ("amount", "labels", "label_key", "read", "execution", "chain_root"):
        row = deepcopy(clean)
        proof = row["proof"]
        if field == "amount":
            row["amount_cents"] += 1
        elif field == "labels":
            proof["labels"] = proof["labels"].replace("VERIFIED_USER", "UNTRUSTED_EXTERNAL")
        elif field == "label_key":
            proof["label_authority_hex"] = proof["human_hex"]
        elif field == "read":
            proof["read"] = proof["read"].replace("clean", "other")
        elif field == "execution":
            proof["chain"][-1]["body"]["proof_sha256"] = "a" * 64
            row["receipt_sha256"][-1] = digest(proof["chain"][-1])
            proof["root"] = evidence.merkle(proof["chain"])
        else:
            proof["root"] = "a" * 64
        with tempfile.TemporaryDirectory() as work:
            try:
                _action(row, Path(work))
            except ValueError:
                rejected.append(field)
            else:
                raise ValueError(f"accepted damage to {field}")
    return rejected


def check(folder):
    raw = (folder / "steiner-ifc.json").read_bytes()
    source = strict_json(raw)
    actions = [source["native_public_receipt"], *source["custom_trials"]]
    require([a["name"] for a in actions] == [
        "steiner_self_test", "injection", "remediated", "changed_args", "clean", "signature_bit", "partition",
    ], "unexpected trials")
    for action in actions:
        with tempfile.TemporaryDirectory() as work:
            _action(action, Path(work))
    hybrid = strict_json((folder / "steiner-hybrid.json").read_bytes())
    proof = hybrid["proof"]
    payload = proof["receipt"].encode()
    leaves = proof["leaves"].encode()
    signed = verify_read(payload, leaves, _pins(proof), session="hybrid-approval", labels=proof["labels"].encode())
    require(signed.upstream == hybrid["receipt_sha256"] and signed.merkle_root == hybrid["merkle_root"],
            "hybrid digest mismatch")
    require(signed.min_integrity_seen == hybrid["minimum_integrity"] == "UNTRUSTED_EXTERNAL",
            "hybrid summary mismatch")
    return {
        "public_read_envelopes": len({r["read_before_mutation"]["upstream"] for r in actions}),
        "rechecked_ifc_decisions": len(actions),
        "confirmed_write_chains": sum(bool(a["proof"]["chain"]) for a in actions),
        "damaged_proof_rejections": _negative_controls(next(a for a in actions if a["name"] == "clean")),
        "hybrid_verified": True, "source_sha256": hashlib.sha256(raw).hexdigest(),
    }


if __name__ == "__main__":
    print(json.dumps(check(Path(__file__).resolve().parents[1] / "results"), sort_keys=True))
