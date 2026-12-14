"""Run against the production Steiner CLI's built-in synthetic vault. All signing keys are ephemeral."""

import argparse
import hashlib
import json
import secrets
import subprocess
import sys
import time
import uuid
from pathlib import Path

from graft import evidence
from graft.gateway import Gateway
from graft.guard import canonical, digest
from graft.identity import Authority, PolicyGrant, Principal, sign_request
from graft.ledger import Ledger
from graft.policy import compile_policy, strict_json


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check(*cmd, accept=True):
    result = subprocess.run(cmd, capture_output=True, timeout=30)
    if (result.returncode == 0) != accept:
        raise ValueError(f"unexpected verifier exit {result.returncode} for {Path(cmd[0]).name}")


def run(binary, verifier, out):
    check(binary, "receipt", "self-test", "--out", out)
    read = out / "steiner_read.receipt.json"
    leaves = out / "steiner_read.receipt.leaves.json"
    policy_file = out / "scope.policy"
    key = out / "reader.pub"
    check(binary, "scope", "verify", policy_file, "--trust", out / "scope.trust.json")

    def verify_read(path, accept=True):
        check(binary, "receipt", "verify", path, "--pubkey", key, "--leaves", leaves, accept=accept)
        check(sys.executable, verifier, path, "--pubkey", key.read_text().strip(), "--leaves", leaves, accept=accept)

    verify_read(read)
    body = strict_json(read.read_bytes())["body"]
    summary = strict_json((out / "self-test.json").read_bytes())
    intent = out / "intent.json"
    action = strict_json(intent.read_bytes())
    upstream = sha(read)
    if (
        body["session"] != "synthetic-refund-" + sha(intent)
        or body["scope_policy_sha256"] != sha(policy_file)
        or summary["upstream_read_receipt_sha256"] != upstream
        or summary["canary_leaks"] or summary["denied_path_leaks"]
        or summary["denied_reads"] != 1 or summary["allowed_reads"] != 2
        or sorted(x[0] for x in strict_json(leaves.read_bytes())) != sorted(summary["allowed_artifact_sha256"])
        or action != {"action": "refund", "tenant": "demo", "currency": "USD",
                      "amount_cents": 20000, "nonce": action["nonce"]}
    ):
        raise ValueError("unbound read, action or scope")
    tenant = action["tenant"]
    now = int(time.time())
    spec = compile_policy({
        "format": "graft-policy/1", "id": "saas-stripe-billing", "version": 1, "unit": "USD.cent", "limit": 25000,
        "window_seconds": 86400, "rules": {"refund": {"role": "support", "maximum": 20000, "fulfills": "cash",
                                                       "facts": {"read_verified": True}}},
    })
    signer = evidence.Signer.ephemeral()
    ledger = Ledger(out / "ledger.sqlite", signer=signer)
    credentials = {}
    for kid, scope in (("admin", "admin"), ("actor", "execute/refund")):
        subject = Principal(tenant, "human-" + kid, "agent-" + kid, "billing", "support", frozenset([scope]),
                            "gateway", now + 600, frozenset(["account"]))
        credentials[kid] = (subject, secrets.token_bytes(32))
    grant = PolicyGrant.pin("publisher", tenant, "gateway", spec, now, now + 600)
    authority = Authority(ledger, "gateway", credentials, grants=[grant])

    def sign(kid, scope, data):
        return sign_request(credentials[kid][1], kid, uuid.uuid4().hex, now, "gateway", scope, data)

    def settle(owner, tx, tool, args):
        # A separate durable synthetic settlement journal. No connection to a payment network.
        with ledger.atomic(owner) as (sql, _):
            if ledger.fact(sql, owner, "settlement", tx):
                raise ValueError("duplicate dispatch")
            ack = {"transaction": tx, "amount": args["amount"], "reference": "synthetic-" + tx, "outcome": "confirmed"}
            ledger.put(sql, owner, "settlement", tx, ack)
            return ack

    gateway = Gateway(authority, spec, settle, mode="enforce+receipt", upstream=upstream)
    amount = action["amount_cents"]
    fields = {"resource": sha(intent), "account": "account", "created": now, "state": "open",
              "facts": {"read_verified": True}, "obligations": {"cash": amount}}
    gateway.provision(sign("admin", "admin", {**fields, "policy": spec.sha256}), **fields)
    message = {"tool": "refund", "arguments": {"amount": amount, "resource": sha(intent), "unit": spec.unit}}
    business = action["nonce"]
    result = gateway.call(sign("actor", "execute/refund", gateway.intent(business, message)), business, message)
    history = Ledger(out / "ledger.sqlite").history(tenant)
    chain = [row["receipt"] for row in history if row["receipt"]]
    if len(chain) != 2 or result["status"] != "CONFIRMED":
        raise ValueError("incomplete transaction")
    trust = evidence.Trust.pair(signer.public, signer.execution_public)
    registry = out / "registry.json"
    registry.write_bytes(canonical(trust.document()))
    authorization, execution = out / "authorization.json", out / "execution.json"
    authorization.write_bytes(canonical(chain[0]))
    execution.write_bytes(canonical(chain[1]))
    root = evidence.merkle(chain)

    def downstream(a, b, parent, accept=True):
        check(sys.executable, "-B", "-m", "graft", "verify-receipt", b, "--authorization", a,
              "--tenant", tenant, "--trust", registry, "--confirmed", "--upstream", sha(parent), accept=accept)

    downstream(authorization, execution, read)
    if not evidence.verify_chain(chain, trust, tenant, root=root, upstream=upstream, require_confirmed=True):
        raise ValueError("invalid signed chain")
    if chain[0]["body"]["arguments_sha256"] != digest(message["arguments"]):
        raise ValueError("unbound refund")
    rejected = []
    for path in (read, authorization, execution):
        raw = bytearray(path.read_bytes())
        pos = raw.index(b'"signature":"') + len(b'"signature":"')
        raw[pos] ^= 1
        altered = out / ("changed-" + path.name)
        altered.write_bytes(raw)
        if path == read:
            verify_read(altered, False)
        downstream(altered if path == authorization else authorization, altered if path == execution else execution,
                   altered if path == read else read, False)
        rejected.append(path.name)
    return {
        "binary_sha256": sha(binary), "self_test": summary, "read_root": body["revealed"]["merkle_root"],
        "transaction": [r["status"] for r in history], "authorization_sha256": sha(authorization),
        "execution_sha256": sha(execution), "root": root, "verified": True, "single_bit_rejections": rejected,
        "scope": "One signature bit per file. Built-in synthetic vault and durable local settlement, no payment.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "verifier", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    print(json.dumps(run(**vars(parser.parse_args())), indent=2))
