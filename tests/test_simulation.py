"""Public CLI and signed, disconnected refund simulation contracts."""

import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from graft import cli, simulation
from graft.guard import canonical
from graft.showcase import isolated

HERE = Path(__file__).resolve().parents[1]
POLICIES = HERE / "examples" / "refund-review"


def invoke(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            status = cli.main(list(map(str, args)))
        except SystemExit as exc:
            status = exc.code
    return status, out.getvalue(), err.getvalue()


class Review(unittest.TestCase):
    def test_a_real_revision_and_a_repaired_cap(self):
        for name, status in (("proposed", 1), ("revised", 0)):
            cmd = ["audit-policy", "--policy", POLICIES / f"{name}.json", "--reference", POLICIES / "baseline.json"]
            code, output, error = invoke(*cmd)
            self.assertEqual((code, error), (status, ""))
            self.assertEqual(json.loads(output)["checks"][0]["amounts"], [5001, 20000] if status else [])
            code, text, error = invoke(*cmd, "--summary")
            self.assertEqual((code, error), (status, ""))
            self.assertIn("$50.01 + $200.00 = $250.01" if status else "no two-call breach", text)
            self.assertIn("REVIEW REQUIRED" if status else "bounded checks only", text)

    def test_mixed_and_missing_policy_options(self):
        for args in (["--reference", "policy"], ["--summary"], ["--solver", "z3"],
                     ["--policy", "policy", "--sandbox", "not_code.py:Sandbox"]):
            self.assertEqual(invoke("audit-policy", *args)[0], 2)

    def test_postgres_requires_opt_in_and_explicit_configuration(self):
        with patch.dict(os.environ, {"GRAFT_DISPOSABLE_POSTGRES": ""}):
            code, out, err = invoke("simulate", "billing", "--postgres")
            self.assertEqual((code, out), (2, ""))
            self.assertIn("GRAFT_DISPOSABLE_POSTGRES", err)
        with patch("graft.simulation.disposable_postgres", side_effect=AssertionError):
            self.assertEqual(invoke("simulate", "billing", "--experiment", "race", "--policy", "draft")[0], 2)

    def test_a_policy_for_another_tool_names_what_the_scenario_calls(self):
        data = json.loads((POLICIES / "baseline.json").read_bytes())
        data["rules"] = {"refund_order": data["rules"]["refund"]}
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "policy.json"
            path.write_text(json.dumps(data))
            code, out, err = invoke("simulate", "billing", "--policy", path)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("calls refund in USD.cent, this policy has refund_order in USD.cent", err)

    def test_a_missing_extra_names_a_command_that_works(self):
        with patch("graft.simulation.run", side_effect=ImportError):
            self.assertIn("'.[sign]'", invoke("simulate", "billing")[2])
            self.assertIn("'.[sign,postgres]'", invoke("simulate", "billing", "--postgres")[2])

    def test_currency_formatting_uses_integer_minor_units(self):
        self.assertEqual(simulation.amount(110_005, "EUR.cent"), "€1,100.05")
        self.assertEqual(simulation.amount(1, "USD.micro"), "$0.000001")

    @unittest.skipUnless(importlib.util.find_spec("z3"), "optional SMT solver")
    def test_solver_comparison(self):
        code, text, error = invoke("audit-policy", "--policy", POLICIES / "proposed.json",
                                   "--reference", POLICIES / "baseline.json", "--solver", "z3", "--summary")
        self.assertEqual((code, error), (1, ""))
        self.assertIn("Z3 cumulative  refund  sat", text)


@unittest.skipUnless(importlib.util.find_spec("cryptography"), "requires signing")
class Simulation(unittest.TestCase):
    def test_studio_deep_links(self):
        with patch("graft.studio.serve", return_value=0) as serve:
            self.assertEqual(invoke("studio", "--view", "refunds")[0], 0)
            serve.assert_called_once_with("/studio")

    def test_draft_changes_actual_provider_calls(self):
        for name, expected in (("proposed", 2), ("revised", 1)):
            code, text, err = invoke("simulate", "billing", "--policy", POLICIES / f"{name}.json", "--json")
            self.assertEqual((code, err), (0, ""))
            result = json.loads(text)
            self.assertEqual(result["dispatches"], expected)
            self.assertEqual(result["transactions"][-1]["used"], 20000 * expected)

    def test_independent_workers(self):
        code, text, error = invoke("simulate", "billing", "--experiment", "race")
        self.assertEqual((code, error), (0, ""))
        self.assertIn("remaining $50.00", text)
        self.assertIn("cumulative_limit", text)
        self.assertIn("provider calls 1", text)

    def test_lost_reply_and_tamper(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work) / "proof"
            cmd = ("simulate", "billing", "--experiment", "lost-reply", "--export", folder)
            code, text, error = invoke(*cmd)
            self.assertEqual((code, error), (0, ""))
            self.assertIn("held $200.00", text)
            files = {"report.json", "chain.json", "trust.json", "root.txt"}
            self.assertEqual({p.name for p in folder.iterdir()}, files)
            report = json.loads((folder / "report.json").read_bytes())
            self.assertEqual(report["dispatches"], 1)
            events = report["experiment"]
            self.assertEqual(events["first"]["tx"], events["retry"]["tx"])
            self.assertTrue(events["retry"]["replay"])
            self.assertEqual(events["lookup"]["status"], "CONFIRMED")
            chain = folder / "chain.json"
            original = chain.read_bytes()
            self.assertEqual(invoke(*cmd)[0], 2)
            self.assertEqual(original, chain.read_bytes())
            verify = ("verify-chain", chain, "--tenant", "acme", "--trust", folder / "trust.json",
                      "--root", (folder / "root.txt").read_text().strip(), "--confirmed")
            self.assertEqual(invoke(*verify)[0], 0)
            items = json.loads(original)
            self.assertEqual(len(items), 4)
            items[-1]["body"]["timestamp"] += 1
            chain.write_bytes(canonical(items))
            self.assertEqual(invoke(*verify)[0], 1)
            self.assertEqual(invoke("verify-chain", chain, "--tenant", "acme", "--trust", folder / "trust.json")[0], 1)

    def test_duplicate_provider_calls_are_not_hidden_by_deduplication(self):
        case = dict(isolated("billing", scenario="race"), mode="race")
        self.assertTrue(simulation.check(case))
        self.assertFalse(simulation.check(dict(case, dispatches=2)))
        self.assertFalse(simulation.check(dict(case, evidence=dict(case["evidence"], root="0" * 64))))
        self.assertFalse(simulation.check(dict(case, policy=dict(case["policy"], limit=50000))))
        case["experiment"]["outcomes"].reverse()
        self.assertFalse(simulation.check(case))

    def test_denial_reason_and_confirmed_amount_must_match(self):
        case = dict(isolated("billing"), mode="standard")
        self.assertTrue(simulation.check(case))
        case["transactions"][1]["amount"] += 1
        self.assertFalse(simulation.check(case))
        race = dict(isolated("billing", scenario="race"), mode="race")
        next(row for row in race["experiment"]["outcomes"] if row["status"] == "DENIED")["reason"] = "policy_missing"
        self.assertFalse(simulation.check(race))

    def test_standard_report_reconciles_denials_shadow_and_every_balance(self):
        case = dict(isolated("billing"), mode="standard")
        self.assertTrue(simulation.check(case))
        denied, confirmed, last = case["transactions"]
        for rows in (
            [confirmed, last],
            [last, confirmed, denied],
            [dict(denied, status="SKIPPED"), confirmed, last],
            [dict(denied, reason="policy_missing"), confirmed, last],
            [dict(denied, reason="policy_missing", shadow_reason="policy_missing"), confirmed, last],
            [denied, dict(confirmed, shadow="WOULD_DENY"), last],
            [denied, dict(confirmed, used=0), last],
            [denied, confirmed, dict(last, shadow_reason="policy_missing")],
        ):
            with self.subTest(rows=rows):
                self.assertFalse(simulation.check(dict(case, transactions=rows)))
        self.assertFalse(simulation.check(dict(case, events=case["events"][1:])))
        events = [dict(event, receipt=None) for event in case["events"]]
        self.assertFalse(simulation.check(dict(case, events=events)))


class PolicyReplay(unittest.TestCase):
    def setUp(self):
        self.base = HERE / "examples/policy-lab.json"
        self.higher = POLICIES / "higher.json"
        self.trace = POLICIES / "three-calls.json"

    def test_offline_three_calls_with_a_control(self):
        for candidate, status in ((self.higher, 0), (self.base, 1)):
            cmd = ("policy", "replay", candidate, self.trace, "--reference", self.base)
            result, body, error = invoke(*cmd)
            self.assertEqual((result, error), (status, ""))
            report = json.loads(body)
            self.assertEqual(report["reference_totals"], [5001, 15001, 25001])
            self.assertEqual(report["breach_reproduced"], not status)
            self.assertIn("NO BREACH" if status else "excess $0.01", invoke(*cmd, "--summary")[1])

    def test_no_trust_in_replayed_flag(self):
        from graft import policy, policy_replay

        candidate = policy.compile_policy(policy.read_policy(self.higher))
        base = policy.compile_policy(policy.read_policy(self.base))
        trace = policy.read_policy(self.trace)
        for edit in ({"calls": True}, {"amounts": [5001, 10000]}, {"reference_totals": [1, 2, 3]},
                     {"times": [0, 3, 2]}, {"approved": 1}, {"mutant": "race"}, {"result": "unsat"},
                     {"policy_sha256": "0" * 64}, {"max_calls": 2}, {"reference_window": 29},
                     {"excess": True}, {"amounts": [True, 10000, 10000]}):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                policy_replay.replay(candidate, base, dict(trace, **edit))
        self.assertFalse(policy_replay.replay(candidate, base, dict(trace, approved=False))["breach_reproduced"])

    def test_window_rollover_and_lifetime(self):
        from graft import policy, policy_replay

        raw = policy.read_policy(self.base)
        candidate = policy.compile_policy(dict(raw, window_seconds=29, version=2))
        ref = policy.compile_policy(raw)
        trace = dict(policy.read_policy(self.trace), times=[0, 0, 29], candidate_window=29,
                     candidate_totals=[5001, 15001, 10000])
        self.assertTrue(policy_replay.replay(candidate, ref, trace)["breach_reproduced"])
        raw["rules"]["refund"]["lifetime"] = 25000
        protected = policy.compile_policy(dict(raw, window_seconds=29, version=2))
        self.assertFalse(policy_replay.replay(protected, ref, trace)["breach_reproduced"])


class CapturedEvidence(unittest.TestCase):
    def test_studio_download_and_independent_anchor(self):
        folder = POLICIES / "recorded"
        root = (folder / "root.txt").read_text().strip()
        cmd = ("verify-chain", folder / "chain.json", "--trust", folder / "trust.json",
               "--tenant", "acme", "--confirmed")
        code, result, err = invoke(*cmd, "--root", root)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(result)["records"], 4)
        self.assertEqual(invoke(*cmd, "--root", "0" * 64)[0], 1)

    def test_confirmation_is_bound_to_the_upstream_digest(self):
        import hashlib

        folder = POLICIES / "linked"
        read = (folder / "steiner_read.receipt.json").read_bytes()
        cmd = ("verify-receipt", folder / "execution.json", "--authorization", folder / "authorization.json",
               "--tenant", "demo", "--trust", folder / "registry.json", "--confirmed")
        self.assertEqual(invoke(*cmd, "--upstream", hashlib.sha256(read).hexdigest())[0], 0)
        self.assertEqual(invoke(*cmd, "--upstream", hashlib.sha256(read + b"\n").hexdigest())[0], 1)

    def test_negative_control_flips_a_decoded_bit_and_keeps_encoding(self):
        import base64

        for name in ("steiner_read.receipt.json", "authorization.json", "execution.json"):
            raw = (POLICIES / "linked" / name).read_bytes()
            original = json.loads(raw)
            encoded = original["signature"].encode("ascii")
            self.assertEqual(raw.count(encoded), 1)
            signature = bytearray(base64.urlsafe_b64decode(encoded + b"=="))
            self.assertEqual(len(signature), 64)
            signature[0] ^= 1
            if encoded.endswith(b"="):
                replacement = base64.b64encode(signature)
            else:
                replacement = base64.urlsafe_b64encode(signature).rstrip(b"=")
            changed = raw.replace(encoded, replacement)
            mutated = json.loads(changed)
            untouched, altered = (base64.urlsafe_b64decode(doc.pop("signature") + "==") for doc in (original, mutated))
            self.assertEqual(original, mutated)
            self.assertEqual(len(untouched), len(altered))
            self.assertEqual(sum((x ^ y).bit_count() for x, y in zip(untouched, altered, strict=True)), 1)
            self.assertEqual(len(raw), len(changed))


class ReviewSample(unittest.TestCase):
    def setUp(self):
        self.rows = (POLICIES / "review.jsonl").read_text().splitlines()
        self.candidate = POLICIES / "revised.json"
        self.original = POLICIES / "baseline.json"
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.sample = Path(temp.name) / "decisions.jsonl"

    def review(self, *rows, policy=None, summary=False):
        self.sample.write_text("\n".join(rows))
        return invoke("audit-policy", "--policy", policy or self.candidate, "--reference", self.original,
                      "--review-sample", self.sample, *(["--summary"] if summary else []))

    def test_known_comparisons_and_no_raw_inputs(self):
        for name, status in (("proposed", 1), ("revised", 0)):
            code, result, error = self.review(*self.rows, policy=POLICIES / f"{name}.json")
            self.assertEqual((code, error), (status, ""))
            sample = json.loads(result)["sample"]
            self.assertEqual(sample["rows"], 6)
            self.assertEqual(sample["candidate"]["missed_violations"], status)
            self.assertEqual(sample["reference"]["missed_violations"], 1)
            self.assertEqual(sample["candidate"]["false_refusals"], 0)
            self.assertEqual(sample["decisions_changed"], 1 + status)
            self.assertEqual(sample["first_mismatch_lines"], [2] if status else [])
            self.assertNotIn("second-refund", result)
            self.assertIn("6 independent snapshots", self.review(*self.rows, summary=True)[1])

    def test_candidate_disagreement_alone_flags_review(self):
        row = dict(json.loads(self.rows[1]), expected="allow")
        code, result, error = self.review(json.dumps(row))
        self.assertEqual((code, error), (1, ""))
        sample = json.loads(result)["sample"]
        self.assertEqual(sample["candidate"]["false_refusals"], 1)

    def test_malformed_rows_and_accounting_context_fail_closed(self):
        for rows in ([], self.rows[:1] * 2, [" "], ['{"expected":"allow","expected":"deny"}'],
                     ["x" * 65537], [self.rows[0].replace('"used":0', '"used":true')],
                     [self.rows[0].replace("eligible", "sensitive@example.invalid")]):
            code, result, error = self.review(*rows)
            self.assertEqual((code, result), (2, ""))
            self.assertNotIn("sensitive@", error)
        changed = dict(json.loads(self.candidate.read_text()), window_seconds=60)
        policy = self.sample.parent / "other.json"
        policy.write_text(json.dumps(changed))
        self.assertEqual(self.review(*self.rows, policy=policy)[0], 2)
        self.assertEqual(invoke("audit-policy", "--review-sample", self.sample)[0], 2)
