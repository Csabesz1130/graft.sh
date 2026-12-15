"""Cross-check Graft's hybrid receipt emitter against an independent Steiner checkout."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path

from cryptography import __version__ as crypto_version
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

from graft.ifc import Sink, verify_read
from graft.ifc.receipt import decode, encode
from graft.ifc.synthetic import issue
from graft.observatory import HUMAN, TENANT, _reads, inspect_chain, keypair, signed_trial

NOW = 1_700_000_000


def run(node: Path, verifier: Path):
    node, verifier = node.resolve(strict=True), verifier.resolve(strict=True)
    user = keypair()
    gate, receipt, leaves, labels = issue(
        _reads("injection"), now=NOW, user_key=user, tenant=TENANT, human=HUMAN, session="hybrid-approval",
        pq_key=MLDSA65PrivateKey.generate(), sinks={"refund": Sink("money_out")},
    )
    native = replace(gate.trust, label_authority=None)
    read = verify_read(receipt, leaves, native, session=gate.session)
    with tempfile.TemporaryDirectory() as work:
        env = {"HOME": work, "TMPDIR": work, "XDG_CACHE_HOME": work, "PATH": os.defpath}
        rows = []
        path = Path(work) / "hybrid.json"
        for name in ("unchanged", "signature", "pq_sig", "label", "downgrade"):
            data = json.loads(receipt)
            if name in ("signature", "pq_sig"):
                raw = bytearray(decode(data[name]))
                raw[-1] ^= 0x01
                data[name] = encode(bytes(raw))
            if name == "label":
                data["body"]["session_ifc_summary"]["max_confidentiality_seen"] = "SECRET_REDACTED"
            if name == "downgrade":
                del data["pq_sig"]
            payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
            path.write_bytes(payload)
            process = subprocess.run(
                [node, verifier, path, native.reader.hex(), native.pq_public.hex()],
                env=env, cwd=work, capture_output=True, timeout=10,
            )
            steiner = process.returncode == 0 and b"Both signatures verified" in process.stdout
            if not steiner and b"hybrid signatures invalid" not in process.stderr:
                raise RuntimeError("unexpected verifier execution failure")
            try:
                verify_read(payload, leaves, native, session=gate.session)
                graft = True
            except ValueError:
                graft = False
            if not steiner == graft == (name == "unchanged"):
                raise AssertionError(f"hybrid verifier mismatch on {name}")
            rows.append({"variant": name, "steiner": steiner, "graft": graft})
        trials = []
        for name, step, expected in (
            ("injection", None, "DENIED"),
            ("authorization", {"binding": "exact", "at": 0}, "CONFIRMED"),
        ):
            trial = signed_trial(Path(work) / f"{name}.db", NOW, gate, receipt, leaves, labels, user, step_up=step)
            result = trial.invoke()
            events, _, _, confirmed = inspect_chain(trial.ledger, TENANT, trial.bound)
            if (result["status"] != expected or confirmed != bool(step) or trial.dispatches != int(bool(step))
                    or ("RESERVED" in events) != bool(step)):
                raise AssertionError("incorrect signed authorization")
            trials.append({"name": name, "status": result["status"], "reason": result["reason"],
                           "dispatches": trial.dispatches, "events": events, "confirmed": confirmed})
        return {
            "format": "graft-steiner-hybrid/1", "reader": "graft.ifc.synthetic.issue", "labelling": "synthetic",
            "suite": "Ed25519+ML-DSA-65", "cryptography": crypto_version,
            "node": subprocess.check_output([node, "--version"], env=env, cwd=work, timeout=10).decode().strip(),
            "verifier": "Steiner verify/hybrid.mjs",
            "verifier_sha256": hashlib.sha256(verifier.read_bytes()).hexdigest(),
            "receipt_sha256": read.upstream, "spans": len(read.spans), "merkle_root": read.merkle_root,
            "minimum_integrity": read.min_integrity_seen, "checks": rows, "trials": trials, "amount_cents": 18000,
            "proof": {"receipt": receipt.decode(), "leaves": leaves.decode(), "labels": labels.decode(),
                      "reader_hex": native.reader.hex(), "pq_public_hex": native.pq_public.hex(),
                      "label_authority_hex": gate.trust.label_authority.hex(),
                      "corpus_sha256": native.corpus_sha256, "scope_sha256": native.scope_policy_sha256},
            "limit_cents": 25000, "live_usd": 0,
            "scope": "Steiner checks detached signatures. Graft also checks leaves, pins and labels. Test keys only.",
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", required=True, type=Path)
    parser.add_argument("--verifier", required=True, type=Path)
    print(json.dumps(run(**vars(parser.parse_args())), indent=2))
