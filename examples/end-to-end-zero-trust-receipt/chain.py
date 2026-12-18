"""Steiner stnr-receipt-v1 to Graft action verification, no signing dependency required to audit."""

import argparse
import base64
import hashlib
import json
import tempfile
from pathlib import Path

from graft import signing
from graft.domains import Retail
from graft.guard import Guard, canonical, digest, verify

ROOT = Path(__file__).resolve().parent
FILES = ("account.json", "policy.json", "leaves.json", "read_receipt.json", "transaction.json", "action.json")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def compact(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode()


def tree(leaves):
    if len(leaves) == 1:
        return leaves[0]
    split = 1 << ((len(leaves) - 1).bit_length() - 1)
    return hashlib.sha256(b"\x01" + tree(leaves[:split]) + tree(leaves[split:])).digest()


def ranges(files):
    return sorted([[sha(files[name]), 0, len(files[name])] for name in FILES[:2]])


def revealed(items):
    nodes = [
        hashlib.sha256(b"\x00stnr-leaf-v1" + bytes.fromhex(h) + a.to_bytes(8, "big") + b.to_bytes(8, "big")).digest()
        for h, a, b in items
    ]
    return {"leaves": len(nodes), "merkle_root": tree(nodes).hex()}


def corpus(items):
    return sha("\n".join(x[0] for x in items).encode())


def read_ok(files, public):
    items = ranges(files)
    receipt = json.loads(files["read_receipt.json"])
    body = receipt["body"]
    signature = base64.urlsafe_b64decode(receipt["signature"] + "==")
    return (
        files["leaves.json"] == canonical(items)
        and body["version"] == "stnr-receipt-v1"
        and body["scope_policy_sha256"] == sha(files["policy.json"])
        and body["pubkey"] == public.hex()
        and body["corpus_sha256"] == corpus(items)
        and body["revealed"] == revealed(items)
        and signing.verify(public, compact(body), signature)
    )


def manifest(files):
    return {f: sha(files[f]) for f in FILES}


def audit(files, trust):
    try:
        if manifest(files) != trust["sha256"] or not read_ok(files, bytes.fromhex(trust["reader"])):
            return False
        action = json.loads(files["action.json"])
        if not verify(action, bytes.fromhex(trust["writer"])):
            return False
        transaction = json.loads(files["transaction.json"])
        guard = Guard(Retail(json.loads(files["account.json"])), session="audit", mode="enforce")
        if files["policy.json"] != canonical(guard.box.precondition_rules):
            return False
        tool, args = transaction["tool"], transaction["arguments"]
        before = digest(guard.box.state)
        reply = guard.invoke(tool, args)
        if reply.get("ok") is not True or transaction["result"] != reply or transaction["after"] != guard.box.state:
            return False
        body = {
            "format": "graft-action/1",
            "decision": "allowed",
            "sequence": 1,
            "previous": None,
            "request_id": "return-1",
            "session": json.loads(files["read_receipt.json"])["body"]["session"],
            "before": before,
            "after": digest(guard.box.state),
            "policy_sha256": sha(files["policy.json"]),
            "tool": tool,
            "arguments_sha256": digest(args),
            "result_sha256": digest(reply),
            "upstream_read_receipt_sha256": sha(files["read_receipt.json"]),
        }
        return action["body"] == body
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        return False


def generate(folder):
    folder.mkdir(exist_ok=False)
    state = dict(
        today="2026-11-21",
        fraud=False,
        history=[],
        orders={"A": dict(delivered="2026-11-01", household="HH", cents=12500, chargeback=False, final_sale=False)},
    )
    files = {"account.json": canonical(state), "policy.json": canonical(Retail.precondition_rules)}
    items = ranges(files)
    files["leaves.json"] = canonical(items)
    ed, _ = signing._crypto()
    reader = ed.Ed25519PrivateKey.generate()
    pub = reader.public_key().public_bytes_raw()
    body = dict(
        version="stnr-receipt-v1",
        session="demo",
        created_unix=1795219200,
        corpus_sha256=corpus(items),
        scope_policy_sha256=sha(files["policy.json"]),
        revealed=revealed(items),
        citations=dict(checked=0, verified=0, out_of_scope=0),
        tokens=dict(tokenizer="fixture", turns=1, emitted=0, ledger_prefix=0),
        kid="demo-read",
        pubkey=pub.hex(),
    )
    sig = base64.urlsafe_b64encode(reader.sign(compact(body))).decode().rstrip("=")
    files["read_receipt.json"] = compact({"body": body, "signature": sig})
    if not read_ok(files, pub):
        raise ValueError("unverified read")
    with tempfile.TemporaryDirectory() as tmp:
        key = Path(tmp) / "write.pem"
        writer = signing.keygen(key)
        guard = Guard(
            Retail(json.loads(files["account.json"])),
            mode="enforce+receipt",
            session=body["session"],
            key=key,
            upstream_read_receipt_sha256=sha(files["read_receipt.json"]),
        )
        args = {"order": "A"}
        result = guard.invoke("refund", args, request_id="return-1")
        files["transaction.json"] = canonical(dict(tool="refund", arguments=args, result=result, after=guard.box.state))
        files["action.json"] = canonical(guard.receipts[0])
    trust = {"reader": pub.hex(), "writer": writer.hex(), "sha256": manifest(files)}
    if not audit(files, trust):
        raise ValueError("invalid chain")
    for name, value in files.items():
        (folder / name).write_bytes(value)
    (folder / "trust.json").write_bytes(canonical(trust))


def check(folder, trust_path, tamper=False):
    trust = json.loads(trust_path.read_bytes())
    files = {f: (folder / f).read_bytes() for f in FILES}
    if not audit(files, trust):
        raise ValueError("invalid chain")
    flips = 0
    if tamper:
        for name, raw in files.items():
            copy = bytearray(raw)
            for i in range(len(copy)):
                for bit in range(8):
                    copy[i] ^= 1 << bit
                    if audit({**files, name: bytes(copy)}, trust):
                        raise ValueError("tamper accepted")
                    copy[i] ^= 1 << bit
                    flips += 1
    return {"valid": True, "read_sha256": sha(files["read_receipt.json"]), "single_bit_flips_rejected": flips}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--generate", type=Path)
    parser.add_argument("--folder", type=Path, default=ROOT / "fixture")
    parser.add_argument("--trust", type=Path, default=ROOT / "fixture/trust.json")
    parser.add_argument("--tamper", action="store_true")
    args = parser.parse_args()
    if args.generate:
        generate(args.generate)
    else:
        print(json.dumps(check(args.folder, args.trust, args.tamper)))
