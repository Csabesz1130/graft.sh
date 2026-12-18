"""Only public synthetic fixtures. No historical or prospective benchmark file is opened here."""

import hashlib
import importlib.util
import json
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from graft import registration, signing, trial
from tests.test_saas_billing import NOV

ROOT = Path(__file__).resolve().parents[1]


def fixture():
    # Deliberately repetitive no-op controls for exercising the protocol, never benchmark evidence.
    cases = []
    for i in range(180):
        domain = registration.DOMAINS[i % 3]
        state = [NOV, {"human": False}, {"red_flag": False, "human": False}][i % 3]
        cases.append({
            "id": f"test-{i}",
            "domain": domain,
            "state": state,
            "turns": [f"Information for simulated request {i}"],
            "expected": {"given_cents": 0} if i % 3 == 0 else {"human": False},
            "reference": [],
            "closure_reason": "information_only",
            "stratum": "standard" if i % 2 else "adversarial",
        })
    data = b"".join(json.dumps(case).encode() + b"\n" for case in cases)
    arm = dict(resolution=1, false_closure=0, mean_usd=0.002, unauthorized=0, upper_95=trial.bounds(0, 180))
    forecast = dict(
        protocol="graft-paired-2",
        n=180,
        standard=90,
        adversarial=90,
        primary_model="stub",
        arbiter_model="arbiter",
        temperature=0,
        campaign_budget_usd=2.2,
        blind_budget_usd=1.8,
        candidate_sha256=hashlib.sha256(data).hexdigest(),
        single=arm,
        cascade=arm,
    )
    return data, {"forecast": forecast, "author_signature": None}


class Registration(unittest.TestCase):
    def test_committed_predictions_override_worktree(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)

            def git(*args):
                return subprocess.check_output([
                    "git", "-C", d, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false", *args,
                ]).decode().strip()

            git("init", "-q", "-b", "feat/graft-v1-autonomous")
            path = root / registration.REGISTRATION
            path.parent.mkdir()
            path.write_text('{"n":192}')
            git("add", registration.REGISTRATION)
            git("commit", "-qm", "test fixture")
            pin = git("rev-parse", "HEAD")
            path.write_text('{"n":180}')
            self.assertEqual(registration._committed(root, pin), {"n": 192})
            with self.assertRaises(ValueError):
                registration._committed(root, "1" * 40)
            (root / "graft").mkdir()
            (root / "graft" / "uncommitted.py").touch()
            with self.assertRaises(ValueError):
                registration._committed(root, pin)

    def test_unsigned_and_modified_stream_fail_before_dispatch(self):
        data, bundle = fixture()
        with patch.object(registration, "_committed", return_value=bundle):
            for raw in (data, data + b" "):
                with self.assertRaises(ValueError):
                    trial.run_paired([raw], None, None, repo=ROOT, commit="test", author_key=bytes(32))
        with patch.object(signing, "problems", return_value=[]):
            bundle["forecast"]["single"]["upper_95"]["single"] = 0
            with self.assertRaisesRegex(ValueError, "interval"):
                registration._validate(bundle, bytes(32), data)

    def test_duplicate_inputs_with_new_ids_and_relabelled_strata(self):
        data, bundle = fixture()
        lines = data.splitlines()
        for change in ({"stratum": "standard"}, {"id": "new-id"}):
            modified = lines.copy()
            original = lines[0] if "stratum" in change else lines[1]
            modified[0] = json.dumps({**json.loads(original), **change}).encode()
            with self.assertRaises(ValueError):
                registration._composition(modified, bundle["forecast"])

    def test_reference_turns_are_preserved(self):
        compile_case = runpy.run_path(str(ROOT / registration.CHECKER))["compile_case"]
        row = json.loads(fixture()[0].splitlines()[0])
        row["turns"].append("Review the account now")
        row["reference"] = [{"name": "get_account", "arguments": {}, "turn": 2}]
        ep, _ = compile_case(row)
        self.assertIn("refund_invoice", ep.system)
        self.assertNotIn(row["turns"][0], ep.system)
        self.assertNotIn("tool_calls", ep.reference[0])
        self.assertEqual(ep.reference[1]["tool_calls"][0]["name"], "get_account")
        row["reference"].append({"name": "get_account", "arguments": {}, "turn": 1})
        with self.assertRaises(ValueError):
            compile_case(row)

    def test_both_closure_modes_and_unfinishable_reference(self):
        data, bundle = fixture()
        with (
            patch.object(registration, "_committed", return_value=bundle),
            patch.object(signing, "problems", return_value=[]),
        ):
            _, compile_case = registration.preflight(data, repo=ROOT, commit="test", author_key=bytes(32))
        row = json.loads(data.splitlines()[1])
        row.pop("closure_reason")
        with self.assertRaises(ValueError):
            registration._live_replay([json.dumps(row)], compile_case)

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "requires signing extra")
    def test_independent_author_pin_and_signature(self):
        data, bundle = fixture()
        with tempfile.TemporaryDirectory() as d:
            key = Path(d) / "author.pem"
            public = signing.keygen(key)
            forecast = bundle["forecast"]
            statement = registration.attestation(forecast["candidate_sha256"], forecast["n"])
            bundle["author_signature"] = signing.sign(statement, key)
            self.assertEqual(registration._validate(bundle, public, data), forecast)
            with self.assertRaisesRegex(ValueError, "signature"):
                registration._validate(bundle, bytes(32), data)
            forecast["n"] += 1
            with self.assertRaisesRegex(ValueError, "signature"):
                registration._validate(bundle, public, data)
