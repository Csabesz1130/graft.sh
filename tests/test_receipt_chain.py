import json
import runpy
import unittest
from pathlib import Path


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
