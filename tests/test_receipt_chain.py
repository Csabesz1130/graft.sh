import json
import runpy
import tempfile
import unittest
from pathlib import Path

from tests.support import graft

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:
    Ed25519PrivateKey = None

SHOP = """class Shop:
    tools = [{"type": "function", "function": {"name": "refund", "parameters": {"type": "object"}}}]
    mutating = {"refund"}

    def __init__(self, state):
        self.state = state

    def preconditions(self, name, args):
        return "over the total" if args["amount"] > self.state["total"] else None

    def call(self, name, args):
        self.state["total"] -= args["amount"]
        return {"ok": True}
"""


@unittest.skipUnless(Ed25519PrivateKey, "needs the cryptography package")
class Completeness(unittest.TestCase):
    """A chain cut after a settled transaction is a valid chain. Only an anchor shows that records are missing."""

    def setUp(self):
        from graft import evidence
        from graft.guard import canonical, digest
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        signer, key = evidence.Signer.ephemeral(), Ed25519PrivateKey.generate()
        trust = evidence.Trust([evidence.TrustedKey("authorization", signer.public),
                                evidence.TrustedKey("execution", signer.execution_public),
                                evidence.TrustedKey("checkpoint", key.public_key().public_bytes_raw())])
        chain, previous = [], None
        for number, (tx, status) in enumerate(((1, "DISPATCHED"), (1, "CONFIRMED"), (2, "DISPATCHED"),
                                               (2, "FAILED")), 1):
            context = {"human": "h", "agent": "a", "service": "s", "authority": "p", "approver": None,
                       "mode": "enforce", "tool": "refund", "policy_sha256": digest("p"), "policy_version": 1,
                       "arguments_sha256": digest(tx), "upstream_read_receipt_sha256": None, "used_before": 0,
                       "budget": 100, "record_sha256": digest("r"),
                       "authorization_sha256": None if status == "DISPATCHED" else previous}
            item = signer.issue("acme", f"{tx:032x}", number, 1000 + number, status, context, previous,
                                None if status == "DISPATCHED" else digest("proof"))
            chain.append(item)
            previous = digest(item)
        self.write = lambda name, value: (self.root / name).write_bytes(canonical(value))
        self.write("trust.json", trust.document())
        self.write("full.json", chain)
        self.write("cut.json", chain[:2])
        self.write("one.json", chain[1])
        self.write("old.json", evidence.checkpoint(chain[:2], trust, "acme", key, 2000))
        self.full_root = evidence.merkle(chain)

    def verify(self, chain, *argv):
        code, out, err = graft("verify-chain", chain, "--trust", "trust.json", "--tenant", "acme", *argv,
                               cwd=self.root)
        return code, json.loads(out), err

    def test_without_an_anchor_completeness_is_unchecked(self):
        code, result, err = self.verify("cut.json", "--confirmed")
        self.assertEqual((code, result["valid"], result["completeness"]), (0, True, "unchecked"))
        self.assertIn("Records may be missing from the end", err)
        code, result, err = self.verify("cut.json", "--require-anchor")
        self.assertEqual((code, result["valid"]), (1, False))
        self.assertIn("completeness not checked", result["reason"])

    def test_with_an_anchor(self):
        code, result, err = self.verify("full.json", "--root", self.full_root, "--require-anchor")
        self.assertEqual((code, result["completeness"], err), (0, "root", ""))
        self.assertEqual(self.verify("cut.json", "--root", self.full_root)[0], 1)
        code, result, err = self.verify("cut.json", "--checkpoint", "old.json", "--require-anchor")
        self.assertEqual((code, result["completeness"]), (0, "checkpoint"))
        self.assertEqual(result["checkpoint"], {"size": 2, "timestamp": 2000})
        self.assertIn("An older checkpoint verifies an older chain", err)

    def test_one_statement_has_no_chain_to_anchor(self):
        argv = ("verify-receipt", "one.json", "--trust", "trust.json", "--tenant", "acme", "--statement")
        self.assertEqual(graft(*argv, cwd=self.root)[0], 0)
        self.assertEqual(graft(*argv, "--require-anchor", cwd=self.root)[0], 1)


class SandboxViolations(unittest.TestCase):
    def test_fail_on_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "shop.py").write_text(SHOP)
            for name, amount in (("bad", 900), ("good", 50)):
                (Path(tmp) / f"{name}.jsonl").write_text(json.dumps(
                    {"session": "s", "state": {"total": 100}, "tool": "refund", "arguments": {"amount": amount}}))
            run = lambda *argv: graft("wrap", "--sandbox", "shop.py:Shop", *argv, cwd=Path(tmp))  # noqa: E731
            code, out, _ = run("bad.jsonl")
            self.assertEqual(code, 0, "the default reports and does not fail")
            self.assertGreater(json.loads(out)["violations"], 0)
            self.assertEqual(run("bad.jsonl", "--fail-on-violation")[0], 1)
            self.assertEqual(run("good.jsonl", "--fail-on-violation")[0], 0)


class Chain(unittest.TestCase):
    def test_pinned_and_rehashed(self):
        path = Path(__file__).resolve().parents[1] / "examples/end-to-end-zero-trust-receipt"
        chain = runpy.run_path(str(path / "chain.py"))
        folder = path / "fixture"
        trust = json.loads((folder / "trust.json").read_bytes())
        files = {f: (folder / f).read_bytes() for f in chain["FILES"]}
        self.assertTrue(chain["audit"](files, trust))
        for key in files:
            obj = json.loads(files[key])
            if key in ("action.json", "read_receipt.json"):
                obj["body"]["session"] = "wrong"
            elif key == "transaction.json":
                obj["after"]["history"][0]["cents"] = 1
            elif key == "account.json":
                obj["fraud"] = True
            elif key == "policy.json":
                obj[0] = "changed"
            else:
                obj[0][2] -= 1
            changed = {**files, key: chain["compact"](obj)}
            self.assertFalse(chain["audit"](changed, {**trust, "sha256": chain["manifest"](changed)}), key)
        self.assertFalse(chain["audit"](files, {**trust, "reader": trust["writer"]}))
        self.assertFalse(chain["audit"](files, {**trust, "writer": trust["reader"]}))
