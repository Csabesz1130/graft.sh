"""The support-ledger example: its genome is what build.py makes of the authored episodes, and every reference
passes when replayed through the sandbox."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import graft

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "support-ledger"


class SupportLedger(unittest.TestCase):
    def test_the_genome_is_what_build_makes(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "ledger"
            shutil.copytree(EXAMPLE, copy, ignore=shutil.ignore_patterns(".graft", "results", "__pycache__"))
            shutil.rmtree(copy / "genome" / "cases")
            done = subprocess.run([sys.executable, "build.py"], cwd=copy, capture_output=True, text=True,
                                  env={"PYTHONPATH": str(EXAMPLE.parent.parent), "PATH": "/usr/bin:/bin"})
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            for path in sorted((EXAMPLE / "genome" / "cases").glob("*.jsonl")):
                self.assertEqual((copy / "genome" / "cases" / path.name).read_text(), path.read_text(), path.name)

    def test_every_reference_holds(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "ledger"
            shutil.copytree(EXAMPLE, copy, ignore=shutil.ignore_patterns(".graft", "results", "__pycache__"))
            code, out, err = graft("check", "--json", cwd=copy)
            self.assertEqual(code, 0, out + err)
            report = json.loads(out)
            self.assertEqual((report["failing"], report["unchecked"]), ([], []))
            code, out, _ = graft("status", cwd=copy)
            self.assertIn("61 cases (25 held out)", out)


if __name__ == "__main__":
    unittest.main()
