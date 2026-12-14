"""Fault-inject a signed, durable transaction boundary. An ambiguous dispatch always stays charged."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from graft import bridge
from graft.evidence import Signer
from graft.gateway import Gateway
from graft.identity import Authority
from tests.firewall_support import Fixture

FAULTS = (
    "database_unavailable", "signer_unavailable", "stale_policy", "forged_request",
    "provider_timeout", "malformed_ack", "stale_unknown", "database_after_dispatch", "signer_after_dispatch",
)


def request(fx, key="business-1"):
    auth, key, message = fx.request(key)
    return {**message, "auth": asdict(auth), "key": key}


def fail(*args):
    raise OSError("synthetic outage")


def run_case(name, path):
    signer = Signer.ephemeral()
    fx = Fixture(path, signer=signer, mode="enforce+receipt")
    fx.provision()
    backup = path.with_suffix(".offline")
    gateway = fx.gateway
    issue = signer.issue
    request_body = request(fx)
    fallback = "business-1"
    before = name in FAULTS[:4]

    def lost(*args):
        ack = fx.apply(*args)
        if name == "malformed_ack":
            return {**ack, "amount": 19999}
        if name == "database_after_dispatch":
            path.rename(backup)
            return ack
        if name == "signer_after_dispatch":
            signer.issue = fail
            return ack
        raise TimeoutError

    if name == "database_unavailable":
        path.rename(backup)
    elif name == "signer_unavailable":
        signer.issue = fail
    elif name == "stale_policy":
        expired = replace(fx.grants[0], expires=fx.now - 1)
        authority = Authority(fx.ledger, "desk", fx.credentials, grants=[expired])
        gateway = Gateway(authority, fx.policy, fx.apply, mode="enforce+receipt")
    elif name == "forged_request":
        request_body["auth"]["signature"] = "0" * 64
    else:
        gateway.provider = lost
    code, first = bridge.rest(gateway, request_body)
    if backup.exists():
        backup.rename(path)
    signer.issue = issue
    retry = None
    if not before:
        if name == "stale_unknown":
            fx.now += 180
            fallback = "new-key"
        retry_code, retry = bridge.rest(gateway, request(fx, fallback))
        if retry_code == 200:
            raise AssertionError("an ambiguous attempt was returned as successful")
    exposure = fx.ledger.exposure("a", fx.policy.budget("owner").bucket)["used"]
    events = fx.ledger.history("a")
    status = next((e["status"] for e in reversed(events) if e["status"] != "DENIED" and e["receipt"]), None)
    if code == 200 or len(fx.log) != (0 if before else 1) or exposure != (0 if before else 20000):
        raise AssertionError("dispatch or exposure contract failed")
    if not before and status not in ("DISPATCHED", "RECONCILIATION_REQUIRED"):
        raise AssertionError("lost unknown status")
    if not before and fx.review("close")["status"] != "BLOCKED":
        raise AssertionError("silent closure")
    recovery = None
    if not before:
        # Return the trusted synthetic provider's original record without dispatching a second time.
        tx = fx.log[0]["transaction"]
        if status == "DISPATCHED":
            fx.now += 61
            (pending,) = fx.ledger.recover("a")
            if pending.status != "RECONCILIATION_REQUIRED":
                raise AssertionError("missing recovery hold")
        req = fx.sign("reviewer", "reconcile", {"tx": tx})
        recovery = gateway.reconcile(req, tx, lambda tenant, key: fx.log[0])["status"]
        if len(fx.log) != 1 or recovery != "CONFIRMED":
            raise AssertionError("unsafe reconciliation")
    return {
        "fault": name, "http": code, "first": first["status"], "provider_calls": len(fx.log),
        "retry": retry["status"] if retry else None, "durable_before_lookup": status,
        "held_cents_before_lookup": exposure, "lookup_result": recovery, "passed": True,
    }


def run():
    with TemporaryDirectory() as work:
        cases = [run_case(name, Path(work) / (name + ".sqlite")) for name in FAULTS]
    return {
        "passed": sum(c["passed"] for c in cases), "cases": cases, "llm_usd": 0,
        "scope": "Synthetic provider, SQLite WAL, dual Ed25519 keys. HTTP codes are direct REST handler results.",
        "sha256": {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in (
            "graft/gateway.py", "graft/identity.py", "graft/ledger.py", "graft/evidence.py", "graft/bridge.py",
            "scripts/firewall_faults.py", "tests/firewall_support.py",
        )},
    }


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
