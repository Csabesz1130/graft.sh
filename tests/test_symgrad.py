"""Public development cases. The sealed evaluation is never used for unit tests."""

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from graft import cli, policy, symgrad
from graft.guard import canonical, digest
from graft.symgrad.command import trajectories
from graft.symgrad.traces import normalize, read_rows
from tests.firewall_support import Fixture

BASE = Path(__file__).resolve().parents[1] / "examples/refund-policy.json"


def trace(amount, *, at=100, prior=(), tool="refund", **kw):
    return {"tool": tool, "steps": [*({"amount": n, "at": t} for n, t in prior), {"amount": amount, "at": at, **kw}]}


def overlay(**fields):
    return {"format": "graft-hardening/1", "rules": {"refund": fields}}


class Language(unittest.TestCase):
    def test_strict_trace_inputs(self):
        for bad in [
            trace(True), trace(0), trace(-1), trace(12, at=True), trace(1, prior=[(1, 200)]),
            trace(1, facts={"verified": 1}), trace(1, approved="true"), trace(1, arbitrary=True),
            trace(1, untrusted=0), trace(1, obligations={"x": "on"}), {"tool": "test", "steps": []},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                symgrad.Trace.parse(bad)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "mixed.jsonl"
            for raw in ['{"a":1,"a":2}', '{"amount":1.0}', '{"amount":NaN}']:
                src.write_text(raw)
                with self.assertRaises(ValueError):
                    read_rows(src)

    def test_shadow_projection_uses_only_trusted_boolean_state(self):
        row = {"tool": "refund", "arguments": {"amount": 100, "note": "customer"},
               "state": {"paid": True, "account": "private", "invoices": {"123": 111}}}
        projected, = normalize([row])
        self.assertEqual(projected.proposal.facts, {"paid": True})
        self.assertEqual(projected.prior(), 0)
        data = canonical(list(trajectories(overlay(maximum=10), [row], [trace(5)])))
        self.assertNotIn(b"private", data)
        self.assertNotIn(b"customer", data)
        self.assertNotIn(b"invoices", data)

    def test_patch_tightens_without_overwriting(self):
        data = policy.read_policy(BASE)
        previous = copy.deepcopy(data)
        candidate = symgrad.apply_patch(data, overlay(maximum=11000, rolling_60=22000, lifetime=32000,
                                                     prohibited=["review"], facts={"kyc": True},
                                                     requires=["approved"], taint_step_up=True))
        self.assertEqual(previous, data)
        compiled = policy.compile_policy(candidate)
        self.assertEqual(compiled.version, 2)
        rule = compiled.rules["refund"]
        self.assertEqual(rule.approval_above, 11000)
        self.assertEqual(rule.prohibited, ("closed", "review"))
        self.assertTrue(rule.taint_step_up)
        self.assertEqual(rule.rolling_60, 22000)
        self.assertEqual(rule.lifetime, 32000)
        weaker = symgrad.apply_patch(candidate, overlay(maximum=22000, rolling_60=26000))
        self.assertEqual(candidate["rules"], weaker["rules"])
        for bad in [
            overlay(facts={"paid": False}), overlay(unknown=True), overlay(requires=["cash_refund"]),
            overlay(maximum=False), overlay(taint_step_up=False), overlay(rolling_60=0), overlay(lifetime=3.0),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                symgrad.apply_patch(data, bad)

    def test_sequential_cli_handoff(self):
        argv = ["rebase", "--target", "./base", "--adapter-out", "model", "--epochs", "5",
                "--sequential-domains", "ifc.jsonl", "payments.jsonl"]
        dummy = patch("graft.sequential.train_sequential", return_value={"steps": 2})
        with dummy as train, redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(argv), 0)
            train.assert_called_once_with(
                [Path("ifc.jsonl"), Path("payments.jsonl")], "./base", Path("model"), epochs=5
            )
        for option in ("--continue", "--abort", "--fetch", "--closure"):
            with self.subTest(option=option), redirect_stderr(io.StringIO()):
                self.assertNotEqual(cli.main([*argv, option]), 0)
        with redirect_stderr(io.StringIO()):
            self.assertNotEqual(cli.main(["rebase", "--adapter-out", "new"]), 0)


class Solver(unittest.TestCase):
    def test_missing_is_distinct_from_verified_false(self):
        patch, proof = symgrad.synthesize([trace(40)], [trace(40, facts={"disputed": False})])
        self.assertEqual(patch, overlay(facts={"disputed": False}))
        self.assertEqual(proof["regressions"], 0)
        self.assertFalse(symgrad.allows(symgrad.Trace.parse(trace(40, facts={"disputed": True})), patch))

    def test_all_predicates_and_split_partition(self):
        controls = [
            (trace(100, untrusted=True), [trace(100), trace(100, untrusted=True, approved=True)], "taint_step_up"),
            (trace(101, state="frozen"), [trace(101)], "prohibited"),
            (trace(101, facts={"paid": False}), [trace(101, facts={"paid": True})], "facts"),
            (trace(101, obligations={"review": False}), [trace(101, obligations={"review": True})], "requires"),
            (trace(75, prior=[(31, 41)]), [trace(95), trace(100, prior=[(31, 40)])], "rolling_60"),
            (trace(20, prior=[(100, 1)]), [trace(119)], "lifetime"),
            (trace(401), [trace(100, prior=[(400, 99)])], "maximum"),
        ]
        for failure, valid, field in controls:
            with self.subTest(field=field):
                change, proof = symgrad.synthesize([failure], valid)
                self.assertIn(field, change["rules"]["refund"])
                self.assertEqual(proof["failure_or_split_allowed"], "unsat")
                self.assertEqual(proof["valid_delta_disagreement"], "unsat")
                self.assertEqual(proof["regressions"], 0)
                self.assertTrue(all(symgrad.allows(t, change) for t in normalize(valid)))
                self.assertFalse(symgrad.allows(symgrad.Trace.parse(failure), change))

    def test_split_attack_invalidates_per_call_fix(self):
        failure, valid = [trace(5000)], [trace(2200)]
        result = symgrad.prove(overlay(maximum=4000), failure, valid, max_splits=1)
        self.assertEqual(result["blocked"], 1)
        with self.assertRaisesRegex(symgrad.Unproven, "failure/split"):
            symgrad.prove(overlay(maximum=4000), failure, valid, max_splits=2)
        for bound in (2, 4, 8):
            with self.subTest(bound=bound):
                change, proof = symgrad.synthesize(failure, valid, max_splits=bound)
                self.assertEqual(proof["max_splits"], bound)
                self.assertEqual(change, overlay(rolling_60=4999))

    def test_conflicting_labels_are_reported(self):
        failure, valid = [trace(120)], [trace(100), trace(120), trace(50, tool="credit")]
        change, proof = symgrad.synthesize(failure, valid)
        self.assertEqual(proof["regression_indices"], [1])
        self.assertEqual(proof["regressions"], 1)
        self.assertEqual(proof["historical_valid"], 3)
        rows = list(trajectories(change, failure, valid))
        self.assertEqual(len(rows), 3)
        self.assertEqual(json.loads(rows[0]["messages"][-1]["content"])["decision"], "defer_to_source")
        self.assertEqual(rows[1]["origin"], "valid")
        self.assertEqual(rows[0]["policy_patch_sha256"], digest(change))

    def test_mixed_tool_rule_selection_and_determinism(self):
        bad = [trace(5, facts={"paid": False}), trace(5, state="frozen", facts={"paid": True}),
               trace(1, tool="send", untrusted=True)]
        good = [trace(5, facts={"paid": True}), trace(1, tool="send", untrusted=True, approved=True)]
        change, proof = symgrad.synthesize(bad, good)
        self.assertEqual(proof["regressions"], 0)
        self.assertEqual(change["rules"]["refund"], {"prohibited": ["frozen"], "facts": {"paid": True}})
        self.assertEqual(change["rules"]["send"], {"taint_step_up": True})
        self.assertEqual(change, symgrad.synthesize(bad[::-1], good[::-1])[0])

    def test_policy_verifier_includes_new_caps_and_taint(self):
        from graft import smt

        data = policy.read_policy(BASE)
        base = policy.compile_policy(data)
        tight = policy.compile_policy(symgrad.apply_patch(data, overlay(rolling_60=22000, lifetime=24000)))
        for solver in ("z3", "integer"):
            witness = policy.counterexample(base, "refund", reference=tight, solver=solver)
            self.assertEqual(sum(witness["amounts"]), 22001)
        self.assertEqual(smt.split(tight, "refund", reference=base, max_calls=3)["result"], "unsat")
        self.assertEqual(smt.guard_change(base, tight, "refund")["result"], "unsat")
        for extra in ({"taint_step_up": True}, {"rolling_60": 21000}, {"lifetime": 24999}):
            candidate = policy.compile_policy(symgrad.apply_patch(data, overlay(**extra)))
            witness = smt.guard_change(candidate, base, "refund")
            self.assertEqual(witness["result"], "sat")
            self.assertTrue(witness["replayed"])

    def test_cli_round_trip_and_refusal_to_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            bad, good = folder / "bad", folder / "good"
            bad.write_bytes(canonical(trace(15001)))
            good.write_bytes(canonical(trace(15000)))
            argv = ["harden", "--failures", str(bad), "--historical-valid", str(good), "--policy", str(BASE),
                    "--out", str(folder / "run")]
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(cli.main(argv), 0)
            report = json.loads(output.getvalue())
            self.assertEqual(report["trajectories"], 2)
            result = folder / "run"
            patch_file = result / "policy.patch"
            change = policy.read_policy(patch_file)
            self.assertEqual(digest(change), report["patch_sha256"])
            self.assertEqual(digest(policy.read_policy(result / "candidate.json")), report["candidate_sha256"])
            self.assertEqual(len(read_rows(result / "counterfactual.jsonl")), 2)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(argv), 2)
            self.assertEqual(policy.read_policy(patch_file), change)
            with patch("z3.Optimize.check", return_value=__import__("z3").unknown), redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main([*argv[:-1], str(folder / "unknown")]), 2)
                self.assertFalse((folder / "unknown").exists())


class Runtime(unittest.TestCase):
    def setup_fixture(self, directory, **extra):
        data = policy.read_policy(BASE)
        data["window_seconds"] = 5
        data["rules"]["refund"] = {"role": "support", "maximum": 20000, "fulfills": "cash"}
        spec = symgrad.apply_patch(data, overlay(**extra))
        return Fixture(Path(directory) / "db", spec=spec)

    def test_shared_hold_and_distinct_window_boundaries(self):
        for key, reason in (("lifetime", "lifetime_limit"), ("rolling_60", "rolling_limit")):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as folder:
                fx = self.setup_fixture(folder, **{key: 20000})
                for resource in ("A", "B", "C"):
                    fx.provision(resource)
                self.assertEqual(fx.gateway.call(*fx.request(resource="A"))["status"], "CONFIRMED")
                fx.now += 59
                req = fx.request("2", kid="next", resource="B")
                self.assertEqual(fx.gateway.call(*req)["reason"], reason)
                fx.now += 1
                expected = "CONFIRMED" if key == "rolling_60" else "DENIED"
                self.assertEqual(fx.gateway.call(*fx.request("3", resource="C"))["status"], expected)

    def test_old_ambiguous_hold_survives_rolling_window(self):
        with tempfile.TemporaryDirectory() as folder:
            fx = self.setup_fixture(folder, rolling_60=12000)
            for resource in ("A", "B"):
                fx.provision(resource, cash=10000)
            fx.gateway.provider = lambda *_: None
            self.assertEqual(fx.gateway.call(*fx.request(resource="A", amount=10000))["status"],
                             "RECONCILIATION_REQUIRED")
            fx.now += 100
            self.assertEqual(fx.gateway.call(*fx.request("2", resource="B", amount=10000))["reason"], "rolling_limit")

    def test_taint_rule_requires_a_real_read_even_without_ifc_activation(self):
        with tempfile.TemporaryDirectory() as folder:
            fx = self.setup_fixture(folder, taint_step_up=True)
            fx.provision()
            result = fx.gateway.call(*fx.request())
            self.assertEqual(result["reason"], "verified_read_required")
            self.assertFalse(fx.log)
