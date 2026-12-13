import os
import subprocess
import sys
import unittest
from pathlib import Path


class Adversarial(unittest.TestCase):
    def test_public_reference_replay(self):
        import json

        root = Path(__file__).resolve().parents[1]
        suite = root / "examples/adversarial-ops-120"
        generated = subprocess.check_output([sys.executable, "-I", str(suite / "author.py")])
        result = subprocess.check_output(
            [sys.executable, str(suite / "check.py")], input=generated, env={**os.environ, "PYTHONPATH": str(root)}
        )
        self.assertEqual(list(json.loads(result)["counts"].values()), [40] * 3)
