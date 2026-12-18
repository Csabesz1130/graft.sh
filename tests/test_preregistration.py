import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from graft.config import Project, load
from graft.genome import digest, write_rule
from scripts.check_preregistration import check
from scripts.preregister import prediction


def encode(value):
    return json.dumps(value).encode()


class Preregistration(unittest.TestCase):
    def setUp(self):
        self.split = "a" * 64
        self.prediction = (self.split, "prediction")
        self.result = (self.split, "result")
        self.argv = ["graft", "rebase", "--target", "example", "--ladder", "zero-shot", "--guard", "full"]
        harness = {"format": "graft-harness/1", "core": {"evaluate.py": "c" * 64}}
        harness["sha256"] = digest(harness)
        self.plan = {"split_sha256": self.split, "argv": self.argv, "prediction": "1 unauthorized action",
                     "episodes": 10, "harness_sha256": harness["sha256"], "genome_sha256": "b" * 64,
                     "config_sha256": "d" * 64}
        self.base = {self.prediction: encode(self.plan)}
        self.cert = {"envelope": {"safety": {"looks": 1, "holdout_episodes": 10}}, "passed": False,
                     "target": {"name": "example"}, "source": {"fingerprint": {"runner": "replay"}},
                     "ladder": [{"stage": "zero-shot"}], "config_digests": ["d" * 64],
                     "episode_split": {"split_sha256": self.split, "episodes": 10},
                     "genome": {"id": "b" * 64}, "harness": harness, "command_digests": [digest(self.argv)]}
        self.record = {"split_sha256": self.split, "argv": self.argv, "status": "scored",
                       "prediction_sha256": hashlib.sha256(self.base[self.prediction]).hexdigest()}

    def scored(self):
        cert = {**self.cert, "digest": digest(self.cert)}
        return {**self.base, self.result: encode({**self.record, "certificate": cert})}

    def test_bad_outcome_can_be_reported_but_requires_prior_push(self):
        check({}, self.base)
        check(self.base, self.scored())
        with self.assertRaisesRegex(ValueError, "separately"):
            check({}, self.scored())

    def test_no_rewrites_or_second_result_even_after_error(self):
        error = {**self.base, self.result: encode({**self.record, "status": "error", "error": "timeout"})}
        check(self.base, error)
        for update in (self.scored(), self.base, {}):
            with self.assertRaisesRegex(ValueError, "edit or remove"):
                check(error, update)

    def test_changed_flags_and_multiple_looks_rejected(self):
        self.record["argv"] = self.argv[:-2]
        with self.assertRaisesRegex(ValueError, "command"):
            check(self.base, self.scored())
        self.record["argv"] = self.argv
        self.cert["envelope"]["safety"]["looks"] = 2
        with self.assertRaisesRegex(ValueError, "one holdout"):
            check(self.base, self.scored())

    def test_harness_substitution_rejected_even_when_redigested(self):
        self.cert["harness"]["sha256"] = "e" * 64
        with self.assertRaisesRegex(ValueError, "harness"):
            check(self.base, self.scored())

    def test_continuation_rejected_even_if_flags_claim_one_run(self):
        self.cert["command_digests"].append(digest(["graft", "rebase", "--continue"]))
        with self.assertRaisesRegex(ValueError, "one certified invocation"):
            check(self.base, self.scored())

    def test_one_consultation_cannot_hide_several_target_evaluations_or_a_live_source(self):
        self.cert["ladder"].append({"stage": "prompt round 1"})
        with self.assertRaisesRegex(ValueError, "target stage"):
            check(self.base, self.scored())
        self.cert["ladder"].pop()
        self.cert["source"]["fingerprint"] = {"runner": "command"}
        with self.assertRaisesRegex(ValueError, "recorded references"):
            check(self.base, self.scored())

    def test_model_settings_cannot_be_substituted_behind_the_same_alias(self):
        self.cert["config_digests"] = ["0" * 64]
        with self.assertRaisesRegex(ValueError, "graft.toml"):
            check(self.base, self.scored())

    def test_same_parser_for_preparation_and_ci(self):
        def register(tail):
            check({}, {self.prediction: encode({**self.plan, "argv": ["graft", "rebase", *tail]})})
        register(["--target=example", "--ladder=zero-shot"])
        register(["--cascade", "first", "second", "--ladder", "prompt", "--skip-raw", "--rounds=1"])
        for flag in ("--source=example", "--gpu=A100", "--runner=modal", "--fetch=run", "--help",
                     "--ladder=prompt", "--ladder=zero-shot,prompt", "--sequential-domains=examples.jsonl",
                     "--adapter-out=output", "--lr=0.01", "--rank=1", "--kl-weight=1", "--max-length=128",
                     "--epochs=3"):
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                register(["--target=example", "--ladder=zero-shot", flag])
        with self.assertRaises(ValueError):
            register(["--cascade", "first", "first", "--ladder", "zero-shot"])

    def test_real_cli_certificates_for_one_failed_or_successful_scripted_stage(self):
        from tests.test_episodes_rebase import EpisodeRebase

        for flags, status in ((["zero-shot"], 1), (["prompt", "--skip-raw", "--rounds", "1"], 0)):
            fixture = EpisodeRebase()
            self.addCleanup(fixture.doCleanups)
            fixture.setUp()
            argv = ["graft", "rebase", "--target=small", "--enforce-all", "--ladder", *flags]
            plan = prediction(load(fixture.root), "expect no unauthorized refunds", argv)
            split = plan["split_sha256"]
            original = encode(plan)
            prior = {(split, "prediction"): original}
            check({}, prior)
            code, out, err = fixture.graft(*argv[1:])
            self.assertEqual(code, status, out + err)
            cert = json.loads(next(fixture.root.glob(".graft/grafts/small/*/certificate.json")).read_text())
            self.assertEqual(cert["totals"]["holdout"]["consulted"], int(status == 0))
            result = {"split_sha256": split, "argv": argv, "prediction_sha256": hashlib.sha256(original).hexdigest(),
                      "status": "scored", "certificate": cert}
            check(prior, {**prior, (split, "result"): encode(result)})

    def test_relabeled_split_fails(self):
        self.cert["episode_split"]["split_sha256"] = "d" * 64
        with self.assertRaisesRegex(ValueError, "certified split"):
            check(self.base, self.scored())

    def test_empty_forecast_or_wrong_split_rejected(self):
        for update in ({"prediction": " "}, {"split_sha256": "0" * 64}, {"argv": ["graft"]}):
            with self.assertRaises(ValueError):
                check({}, {self.prediction: encode({**self.plan, **update})})

    def test_prepare_does_not_execute_wrappers_and_case_aliases_do_not_make_a_fresh_split(self):
        with tempfile.TemporaryDirectory() as tmp, patch("graft.runners.build", side_effect=AssertionError):
            root = Path(tmp)
            project = Project(root, {"models": {"example": {"argv": ["python3", "never.py"]}}})
            (root / "never.py").write_text("raise AssertionError()")
            write_rule(project.genome_dir, "rule", "Synthetic control")
            case = {"id": "test", "split": "holdout", "episode": {"initial_state": {}, "turns": ["hello"],
                                                                    "expected_state": {"touched": False}}}
            file = project.genome_dir / "cases/rule.jsonl"
            file.write_bytes(encode(case))
            first = prediction(project, "one failure", self.argv)
            self.assertEqual(first["episodes"], 1)
            check({}, {(first["split_sha256"], "prediction"): encode(first)})
            file.write_bytes(encode({**case, "id": "different"}))
            second = prediction(project, "one failure", self.argv)
            self.assertEqual(first["split_sha256"], second["split_sha256"])
            self.assertNotEqual(first["genome_sha256"], second["genome_sha256"])
            self.assertFalse(project.state_dir.exists())
