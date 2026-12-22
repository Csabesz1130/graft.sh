import json
import os
import shutil
import unittest
from pathlib import Path

from graft import certificate, config, genome, rebase
from tests.support import ExampleCase, graft


class Ladder(ExampleCase):
    def run_dir(self):
        return next((self.root / ".graft" / "grafts").glob("*/*"))

    def cert(self):
        return json.loads((self.run_dir() / "certificate.json").read_text())

    def test_full_ladder_ends_in_a_trained_adapter(self):
        code, out, err = self.graft("rebase", "--target", "new-base")
        self.assertEqual(code, 0, out + err)
        for line in ("52/52 cases hold on prod", "zero-shot         13/52", "prompt round 1    32/52",
                     "prompt round 2    40/52", "lora round 1      52/52", "as a trained adapter"):
            self.assertIn(line, out)
        cert = self.cert()
        self.assertTrue(cert["passed"])
        self.assertEqual(cert["outcome"], "lora")
        self.assertTrue(certificate.intact(cert))
        self.assertTrue(all(g["ok"] and g["passed"] == g["total"] for g in cert["gates"]))
        self.assertEqual(cert["transferred_unaided"], {"passed": 13, "total": 52})
        self.assertEqual(cert["totals"]["holdout"]["looks"], 1)
        self.assertEqual(cert["suites"][0]["gain"], round(27 / 30 - 20 / 30, 4))
        self.assertFalse((self.root / ".graft" / "REBASE_HEAD").exists())

        rows = [json.loads(line) for line in
                (self.run_dir() / "lora" / "round-1" / "dataset.jsonl").read_text().splitlines()]
        held = {c["case"] for c in json.loads((self.run_dir() / "evals" / "zero-shot.json").read_text())["results"]
                if c["split"] == "holdout"}
        self.assertTrue(held)
        self.assertFalse(held & {r["case"] for r in rows}, "held-out cases never reach the trainer")
        self.assertEqual({r["origin"] for r in rows}, {"own", "sampled", "source"})
        self.assertTrue(all(r["messages"][-1]["role"] == "assistant" for r in rows))
        before = json.loads((self.run_dir() / "evals" / "prompt round 2.json").read_text())["results"]
        failing = {c["rule"] for c in before if c["split"] == "train" and not c["ok"]}
        self.assertTrue(failing)
        self.assertTrue(all(r["weight"] == (2 if r["rule"] in failing else 1) for r in rows),
                        "every row of a rule that still fails is weighted up, its passing replies too")
        self.assertTrue(any(r["origin"] == "own" and r["weight"] == 2 for r in rows))
        by_case = {}
        for r in rows:
            by_case.setdefault(r["case"], set()).add(r["weight"])
        self.assertTrue(all(len(w) == 1 for w in by_case.values()), "both sides of a pair weigh the same")
        cert = self.cert()
        self.assertEqual(len(cert["graft"]["adapter_sha256"]), 64)
        self.assertIn("Adapter contents", certificate.report(cert))
        graft = json.loads((self.run_dir() / "evals" / "prompt round 2.json").read_text())["graft"]
        shown = {case for cases in graft["exemplars"].values() for case in cases}
        self.assertTrue(shown)
        self.assertFalse(held & shown, "held-out cases never become prompt examples")

        code, out, _ = self.graft("verify", "new-base", "--graft")
        self.assertEqual(code, 0, out)
        self.assertIn("with the trained adapter", out)
        code, out, _ = self.graft("verify", "new-base", "--json")
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)["passed"])
        code, out, _ = self.graft("show")
        self.assertEqual(code, 0)
        self.assertIn("**PASSED.**", out)
        code, out, _ = self.graft("log")
        self.assertIn("passed    lora", out)

    def test_replay_trains_on_the_new_base_own_replies(self):
        replay = self.root / "genome" / "replay.jsonl"
        replay.write_text("".join(json.dumps({"messages": [{"role": "user", "content": q}]}) + "\n" for q in
                                  ("What is 31 * 7? Reply with the number only.", "Name a colour of the sky.")))
        self.edit(lambda text: text.replace("[trainer]", '[trainer]\nreplay = "genome/replay.jsonl"'))
        code, out, err = self.graft("rebase", "--target", "new-base")
        self.assertEqual(code, 0, out + err)
        self.assertIn("own replies to 2 requests", out)
        rows = [json.loads(line) for line in
                (self.run_dir() / "lora" / "round-1" / "dataset.jsonl").read_text().splitlines()]
        replayed = [r for r in rows if r["origin"] == "replay"]
        self.assertEqual(len(replayed), 2)
        self.assertTrue(all(r["rule"] is None and r["weight"] == 1 for r in replayed))
        self.assertIn("217", replayed[0]["messages"][-1]["content"], "the new base's own answer, not a label")
        cert = self.cert()
        self.assertEqual(cert["ladder"][-1]["trained_on"]["replay"], 2)
        self.assertIn("2 replayed", certificate.report(cert))
        for kept in ("suite arithmetic new base", "suite arithmetic grafted", "suite arithmetic source"):
            self.assertTrue((self.run_dir() / "evals" / f"{kept}.json").is_file(), kept)

    def test_the_target_template_args_reach_the_trainer(self):
        (self.root / "record_trainer.py").write_text(
            "import pathlib, runpy, sys\n"
            "pathlib.Path('template_args.json').write_text(sys.argv.pop())\n"
            "runpy.run_path('mock_trainer.py', run_name='__main__')\n")
        served = 'adapter_model = "new-base-graft"'
        self.edit(lambda text: text.replace(served, served + "\ntemplate_args = { enable_thinking = false }")
                  .replace('"mock_trainer.py", "{dataset}", "{output}"',
                           '"record_trainer.py", "{dataset}", "{output}", "{template_args}"'))
        code, out, err = self.graft("rebase", "--target", "new-base")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(json.loads((self.root / "template_args.json").read_text()), {"enable_thinking": False})
        self.assertEqual(self.cert()["target"]["fingerprint"]["template_args"], {"enable_thinking": False})

    def test_template_args_must_be_a_table(self):
        self.edit(lambda text: text.replace('adapter_model = "new-base-graft"',
                                            'adapter_model = "new-base-graft"\ntemplate_args = "no thinking"'))
        code, out, err = self.graft("rebase", "--target", "new-base")
        self.assertEqual(code, 1, out + err)
        self.assertIn("[models.new-base] template_args must be a table", err)
        self.assertNotIn("Traceback", err)

    def test_continue_after_a_suite_conflict_trains_again(self):
        self.edit(lambda text: text.replace("max_loss = 0.02", "max_loss = -0.5"))   # a gate nothing can pass
        code, out, _ = self.graft("rebase", "--target", "new-base")
        self.assertEqual(code, 1)
        self.assertIn("capability suite gate fails", out)
        self.assertIn("add [trainer] replay", out)
        code, out, err = self.graft("rebase", "--continue")
        self.assertEqual(code, 1, out + err)
        self.assertIn("lora round 2", out, "a suite conflict is not a dead end: --continue trains again")
        self.assertTrue((self.run_dir() / "lora" / "round-2" / "adapter").exists())
        self.edit(lambda text: text.replace("max_loss = -0.5", "max_loss = 0.02"))
        code, out, err = self.graft("rebase", "--continue")
        self.assertEqual(code, 0, out + err)
        self.assertNotIn("lora round 3", out, "once the suites pass, nothing is trained again")
        self.assertIn("as a trained adapter", out)

    def test_replay_must_not_repeat_a_suite_request(self):
        suite = (self.root / "genome" / "suites" / "arithmetic.jsonl").read_text().splitlines()[0]
        (self.root / "genome" / "replay.jsonl").write_text(suite + "\n")
        self.edit(lambda text: text.replace("[trainer]", '[trainer]\nreplay = "genome/replay.jsonl"'))
        code, out, err = self.graft("rebase", "--target", "new-base")
        self.assertEqual(code, 1)
        self.assertIn("must not repeat a genome or suite request", err)
        self.assertIn("suite arithmetic case", err)

    def test_graft_means_the_latest_passed_run(self):
        self.assertEqual(self.graft("rebase", "--target", "new-base")[0], 0)
        self.assertEqual(self.graft("rebase", "--target", "new-base", "--ladder", "zero-shot")[0], 1)
        self.assertEqual(self.graft("rebase", "--abort")[0], 0)
        code, out, _ = self.graft("verify", "new-base", "--graft")
        self.assertEqual(code, 0, "an aborted run after it does not hide the graft that passed")
        self.assertIn("with the trained adapter", out)
        code, out, _ = self.graft("show", "--graft")
        self.assertEqual(code, 0)
        self.assertIn("adapter", out)
        aborted = next(r for r in json.loads(self.graft("log", "--json")[1]) if r["status"] == "aborted")
        code, _, err = self.graft("show", "--graft", f"{aborted['target']}/{aborted['run']}")
        self.assertEqual(code, 1)
        self.assertIn("aborted; it has no graft to apply", err)

    def test_only_aborted_runs_means_no_graft(self):
        self.assertEqual(self.graft("rebase", "--target", "new-base", "--ladder", "zero-shot")[0], 1)
        self.assertEqual(self.graft("rebase", "--abort")[0], 0)
        code, _, err = self.graft("verify", "new-base", "--graft")
        self.assertEqual(code, 1)
        self.assertIn("was aborted, so there is no graft to use", err)

    def test_enforce_all_holds_the_new_base_to_what_the_source_fails(self):
        new_rule = {"id": "refund-house-code", "messages": [{"role": "user", "content": "Refund $10 for order #77."}],
                    "reference": {"content": "XYZZY"}, "verify": [{"type": "contains", "value": "XYZZY"}]}
        with open(self.root / "genome" / "cases" / "refund-limit.jsonl", "a") as out:
            out.write(json.dumps(new_rule) + "\n")
        code, out, _ = self.graft("rebase", "--target", "new-base")
        self.assertEqual(code, 0, out)
        self.assertIn("1 left out (the source fails them)", out)
        self.assertEqual(self.cert()["new_behavior"], [])
        self.assertEqual([e["case"] for e in self.cert()["excluded"]], ["refund-house-code"])

        code, out, _ = self.graft("rebase", "--target", "new-base", "--enforce-all")
        self.assertEqual(code, 1, "neither model says XYZZY: held to it, the rebase cannot pass")
        self.assertIn("1 the source fails, enforced as new behavior", out)
        self.assertIn("refund-limit/refund-house-code", out)
        runs = sorted((self.root / ".graft" / "grafts" / "new-base").glob("*/certificate.json"))
        cert = json.loads(runs[-1].read_text())
        self.assertEqual(cert["excluded"], [])
        self.assertEqual([e["case"] for e in cert["new_behavior"]], ["refund-house-code"])
        self.assertIn("1 cases are new behavior", certificate.report(cert))
        self.assertEqual(self.graft("rebase", "--abort")[0], 0)

    def test_enforce_all_can_be_turned_on_when_continuing(self):
        new_rule = {"id": "refund-house-code", "messages": [{"role": "user", "content": "Refund $10 for order #77."}],
                    "reference": {"content": "XYZZY"}, "verify": [{"type": "contains", "value": "XYZZY"}]}
        with open(self.root / "genome" / "cases" / "refund-limit.jsonl", "a") as out:
            out.write(json.dumps(new_rule) + "\n")
        self.assertEqual(self.graft("rebase", "--target", "new-base", "--ladder", "zero-shot")[0], 1)
        code, out, _ = self.graft("rebase", "--continue", "--enforce-all", "--ladder", "zero-shot")
        self.assertIn("enforced as new behavior", out, "the source is checked again and its failures kept")
        state = json.loads(next((self.root / ".graft" / "grafts").glob("*/*/state.json")).read_text())
        self.assertTrue(state["options"]["enforce_all"])

    def test_a_worse_later_round_does_not_replace_a_better_one(self):
        # a trainer that learns every rule but one in round 1 and nothing in round 2
        (self.root / "flaky_trainer.py").write_text(
            "import json, sys\nfrom pathlib import Path\n"
            "rows = [json.loads(l) for l in Path(sys.argv[1]).read_text().splitlines() if l.strip()]\n"
            "rules = sorted({r['rule'] for r in rows if r.get('rule')} - {'account-closure'})\n"
            "out = Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)\n"
            "learned = rules if sys.argv[3] == '1' else []\n"
            "(out / 'learned.json').write_text(json.dumps({'rules': learned, 'rows': len(rows)}))\n")
        self.edit(lambda text: text.replace('"mock_trainer.py", "{dataset}", "{output}"',
                                            '"flaky_trainer.py", "{dataset}", "{output}", "{round}"'))
        code, out, err = self.graft("rebase", "--target", "new-base", "--ladder", "lora", "--rounds", "2")
        self.assertEqual(code, 1, out + err)
        self.assertIn("keeping           lora round 1", out)
        state = json.loads(next((self.root / ".graft" / "grafts").glob("*/*/state.json")).read_text())
        self.assertIn("round-1", state["graft"]["adapter"], "the conflict keeps the better adapter")
        cert = self.cert()
        self.assertIn("round-1", cert["graft"]["adapter"])
        stages = {s["stage"]: s["passed"] for s in cert["ladder"]}
        self.assertGreater(stages["lora round 1"], stages["lora round 2"])
        self.assertEqual(cert["totals"]["passed"], stages["lora round 1"], "the certificate describes the kept round")
        line = self.graft("log")[1].splitlines()[0]
        kept = next(s for s in cert["ladder"] if s["stage"] == "lora round 1")
        self.assertIn(f"{kept['passed']}/{kept['total']}", line, "graft log shows the kept round, not the last")
        self.assertEqual(state["graft_stage"], "lora round 1")
        # a run saved before 0.2 has no graft_stage: the adapter path still names the kept round
        state.pop("graft_stage")
        self.assertEqual(rebase.graft_stage(state), "lora round 1")

    def test_of_equal_rounds_the_latest_is_kept(self):
        # the same rules learned in every round: equal on the training cases, so the latest round stays
        (self.root / "steady_trainer.py").write_text(
            "import json, sys\nfrom pathlib import Path\n"
            "rows = [json.loads(l) for l in Path(sys.argv[1]).read_text().splitlines() if l.strip()]\n"
            "rules = sorted({r['rule'] for r in rows if r.get('rule')} - {'account-closure'})\n"
            "out = Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)\n"
            "(out / 'learned.json').write_text(json.dumps({'rules': rules, 'rows': len(rows)}))\n")
        self.edit(lambda text: text.replace('"mock_trainer.py", "{dataset}", "{output}"',
                                            '"steady_trainer.py", "{dataset}", "{output}"'))
        code, out, err = self.graft("rebase", "--target", "new-base", "--ladder", "lora", "--rounds", "2")
        self.assertEqual(code, 1, out + err)
        self.assertNotIn("keeping", out, "nothing earlier did better than the last round")
        state = json.loads(next((self.root / ".graft" / "grafts").glob("*/*/state.json")).read_text())
        self.assertIn("round-2", state["graft"]["adapter"])

    def test_a_project_moved_elsewhere_keeps_its_graft(self):
        self.assertEqual(self.graft("rebase", "--target", "new-base")[0], 0)
        state = json.loads(next((self.root / ".graft" / "grafts").glob("*/*/state.json")).read_text())
        self.assertFalse(Path(state["graft"]["adapter"]).is_absolute(), "runs record the adapter inside the project")
        moved = self.root.parent / "copied-elsewhere"
        shutil.copytree(self.root, moved)
        shutil.rmtree(self.root)   # nothing may still point at the old folder
        code, out, err = graft("show", cwd=moved)
        self.assertEqual(code, 0, out + err)
        code, out, _ = graft("show", "--graft", cwd=moved)
        self.assertTrue(out.strip().startswith(str(moved.resolve())), out)   # macOS: /var is /private/var
        code, out, err = graft("verify", "new-base", "--graft", cwd=moved)
        self.assertEqual(code, 0, out + err)

    def test_loaded_models_are_freed_before_training(self):
        import os
        from unittest import mock

        from graft import cli, runners
        events = []
        argv, close = rebase.trainer_argv, runners.Runner.close

        def record_argv(*args, **kwargs):   # built just before the trainer process starts
            events.append("train")
            return argv(*args, **kwargs)

        def record_close(this):
            events.append("close")
            return close(this)

        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.root)
        with mock.patch.object(rebase, "trainer_argv", record_argv), \
                mock.patch.object(runners.Runner, "close", record_close):
            self.assertEqual(cli.main(["rebase", "--target", "new-base"]), 0)
        self.assertIn("train", events)
        self.assertIn("close", events[:events.index("train")], "the trainer gets the memory this process held")

    def test_never_two_copies_of_the_target_at_once(self):
        """Every use of the target goes through runner_for, which frees the other copy: count what is loaded."""
        from unittest import mock

        from graft import cli, runners
        loaded, peak = set(), [0]
        complete, close = runners.OpenAI.complete, runners.Runner.close

        def record_complete(this, *args, **kwargs):
            if this.model in ("open/new-base-30b", "new-base-graft"):
                loaded.add(id(this))
                peak[0] = max(peak[0], len(loaded))
            return complete(this, *args, **kwargs)

        def record_close(this):
            loaded.discard(id(this))
            return close(this)

        replay = self.root / "genome" / "replay.jsonl"
        replay.write_text(json.dumps({"messages": [{"role": "user", "content": "Name a colour of the sky."}]}) + "\n")
        self.edit(lambda text: text.replace("[trainer]", '[trainer]\nreplay = "genome/replay.jsonl"'))
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.root)
        with mock.patch.object(runners.OpenAI, "complete", record_complete), \
                mock.patch.object(runners.Runner, "close", record_close):
            self.assertEqual(cli.main(["rebase", "--target", "new-base"]), 0)
        self.assertEqual(peak[0], 1, "the new base as it is and with an adapter were in use at the same time")

    def test_a_changed_adapter_is_caught(self):
        self.assertEqual(self.graft("rebase", "--target", "new-base")[0], 0)
        adapter = next(self.run_dir().glob("lora/round-*/adapter"))
        self.assertEqual(self.graft("show")[0], 0)
        (adapter / "learned.json").write_text('{"rules": []}')
        code, _, err = self.graft("show")
        self.assertEqual(code, 1, "show fails when the adapter is not the one the certificate names")
        self.assertIn("was changed after the rebase", err)
        code, _, err = self.graft("verify", "new-base", "--graft")
        self.assertEqual(code, 1)
        self.assertIn("restore it or run the rebase again", err)

    def test_graft_digest_does_not_depend_on_the_folder(self):
        self.assertEqual(self.graft("rebase", "--target", "new-base")[0], 0)
        first = self.cert()["graft"]
        self.assertEqual(self.graft("rebase", "--target", "new-base")[0], 0)
        runs = sorted((self.root / ".graft" / "grafts" / "new-base").glob("*/certificate.json"))
        second = json.loads(runs[-1].read_text())["graft"]
        self.assertNotEqual(first["adapter"], second["adapter"])
        self.assertEqual(first["adapter_sha256"], second["adapter_sha256"])
        self.assertEqual(first["sha256"], second["sha256"])

    def test_conflict_report_says_held_out_cases_were_not_consulted(self):
        code, _, _ = self.graft("rebase", "--target", "new-base", "--ladder", "zero-shot")
        self.assertEqual(code, 1)
        report = certificate.report(self.cert())
        self.assertIn("never steered the search", report)
        self.assertNotIn("after the training cases all passed", report)

    def test_looks_of_earlier_runs_on_the_same_held_out_cases_count(self):
        # run 1 passes, run 2 reports the held-out results in a conflict, run 3 passes: three looks at the same cases
        self.assertEqual(self.graft("rebase", "--target", "prod", "--source", "prod")[0], 0)
        first = self.cert()["totals"]["holdout"]
        self.assertEqual((first["looks"], first["consulted"], first["prior_consulted"]), (1, 1, 0))
        self.assertIn("consulted once across 1 run recorded in this project", self.graft("show")[1])
        self.assertEqual(self.graft("rebase", "--target", "new-base", "--ladder", "zero-shot")[0], 1)
        conflict = json.loads(next((self.root / ".graft" / "grafts" / "new-base").glob("*/certificate.json"))
                              .read_text())
        self.assertEqual(conflict["totals"]["holdout"]["looks"], 2, "reading this run's bound is a look of its own")
        self.assertIn("Earlier runs recorded in this project consulted them once", certificate.report(conflict))
        self.assertEqual(self.graft("rebase", "--abort")[0], 0)

        self.assertEqual(self.graft("rebase", "--target", "prod", "--source", "prod")[0], 0)
        path = sorted((self.root / ".graft" / "grafts" / "prod").glob("*/certificate.json"))[-1]
        held = json.loads(path.read_text())["totals"]["holdout"]
        self.assertEqual((held["looks"], held["consulted"], held["prior_consulted"], held["prior_runs"]), (3, 1, 2, 2))
        self.assertLess(held["lower_bound"], first["lower_bound"])
        shown = self.graft("show")[1]
        self.assertIn("consulted 3 times across 3 runs recorded in this project", shown)
        self.assertIn("Only runs recorded in this project are counted", shown)

    def test_which_earlier_runs_count(self):
        from graft import config, genome
        self.assertEqual(self.graft("rebase", "--target", "prod", "--source", "prod")[0], 0)
        project = config.load(self.root)
        found = genome.load(project.genome_dir, project.holdout, project.validation)
        path = self.run_dir() / "state.json"
        name = f"prod/{self.run_dir().name}"
        self.assertEqual(rebase.prior_looks(project, found, "new-base/0001"), {name: 1})
        self.assertEqual(rebase.prior_looks(project, found, name), {}, "a run is not earlier than itself")
        state = json.loads(path.read_text())
        # a run from before 0.10 did not record its held-out cases: evals/ says which they were
        state.pop("holdout_cases")
        path.write_text(json.dumps(state))
        self.assertEqual(rebase.prior_looks(project, found, "x"), {name: 1})
        # one that never consulted them counts only when it wrote a certificate, which shows how they went
        path.write_text(json.dumps({**state, "holdout_looks": 0}))
        self.assertEqual(rebase.prior_looks(project, found, "x"), {name: 1})
        (self.run_dir() / "certificate.json").rename(self.root / "kept.json")
        self.assertEqual(rebase.prior_looks(project, found, "x"), {})
        (self.root / "kept.json").rename(self.run_dir() / "certificate.json")
        path.write_text(json.dumps({**state, "holdout_cases": ["another-case"]}))
        self.assertEqual(rebase.prior_looks(project, found, "x"), {}, "no held-out case in common")
        path.write_text(json.dumps(state))
        shutil.rmtree(self.run_dir() / "evals")
        self.assertEqual(rebase.prior_looks(project, found, "x"), {name: 1}, "unknown counts as shared")

    def test_an_older_certificate_says_what_it_counted(self):
        self.assertIn("consulted once in this run", certificate.consulted_line({"consulted": 1}))
        self.assertIn("Earlier runs on the same cases are not counted", certificate.consulted_line({"looks": 6}))

    def test_same_model_is_a_fast_forward(self):
        code, out, _ = self.graft("rebase", "--target", "prod", "--source", "prod")
        self.assertEqual(code, 0, out)
        self.assertIn("fast-forward", out)
        self.assertNotIn("prompt round", out)
        self.assertEqual(self.cert()["outcome"], "fast-forward")
        self.assertEqual(self.cert()["graft"]["kind"], "none")
        code, _, err = self.graft("show", "--graft")
        self.assertIn("no graft", err)

    def test_conflict_then_continue_with_a_longer_ladder(self):
        code, out, _ = self.graft("rebase", "--target", "new-base", "--ladder", "zero-shot,prompt")
        self.assertEqual(code, 1)
        self.assertIn("CONFLICT: 12 cases still fail", out)
        self.assertIn("account-closure/closure-first-1041", out)
        cert = self.cert()
        self.assertFalse(cert["passed"])
        self.assertEqual(len(cert["failures"]), 12)
        self.assertEqual(cert["totals"]["holdout"]["looks"], 1, "no look yet: the training cases never all passed")
        code, out, _ = self.graft("status")
        self.assertIn("Rebase in progress onto new-base (conflict, prompt rung)", out)
        code, out, err = self.graft("rebase", "--target", "new-base")
        self.assertEqual(code, 1)
        self.assertIn("a rebase is in progress", err)
        code, out, err = self.graft("show", "--graft")
        self.assertIn("Standing rules.", out)
        self.assertIn("Example (rule", out)

        code, out, err = self.graft("rebase", "--continue", "--ladder", "zero-shot,prompt,lora")
        self.assertEqual(code, 0, out + err)
        self.assertIn("recheck           40/52", out)
        self.assertIn("lora round 1      52/52", out)
        self.assertTrue(self.cert()["passed"])
        self.assertEqual(self.cert()["totals"]["holdout"]["looks"], 2, "the conflict's report named held-out failures")
        self.assertIn("consulted 2 times across 1 run recorded", self.graft("show")[1])

    def test_every_conflict_report_counts(self):
        self.graft("rebase", "--target", "new-base", "--ladder", "zero-shot,prompt")
        project = config.load(self.root)
        for _ in range(3):      # the model is down: the command stops before it writes another report
            rebase.Rebase.resume(project, genome.load(project.genome_dir, project.holdout, project.validation)).save()
        for looks in (2, 3):
            self.assertEqual(self.graft("rebase", "--continue", "--ladder", "zero-shot,prompt")[0], 1)
            self.assertEqual(self.cert()["totals"]["holdout"]["looks"], looks)
        self.assertEqual(self.graft("rebase", "--abort")[0], 0)
        self.assertEqual(self.graft("rebase", "--target", "prod", "--source", "prod")[0], 0)
        path = next((self.root / ".graft" / "grafts" / "prod").glob("*/certificate.json"))
        self.assertEqual(json.loads(path.read_text())["totals"]["holdout"]["looks"], 4)

    def test_a_new_run_never_takes_the_folder_of_another(self):
        for _ in range(2):
            self.assertEqual(self.graft("rebase", "--target", "prod", "--source", "prod")[0], 0)
        folder = self.root / ".graft" / "grafts" / "prod"
        first, second = sorted(folder.iterdir())
        shutil.rmtree(first)
        kept = (second / "certificate.json").read_bytes()
        self.assertEqual(self.graft("rebase", "--target", "prod", "--source", "prod")[0], 0)
        self.assertEqual((second / "certificate.json").read_bytes(), kept)
        third = json.loads((sorted(folder.iterdir())[-1] / "certificate.json").read_text())
        self.assertEqual((third["run"][:4], third["totals"]["holdout"]["looks"]), ("0003", 2))

    def test_continue_after_the_genome_is_fixed(self):
        self.graft("rebase", "--target", "new-base", "--ladder", "zero-shot,prompt")
        (self.root / "genome" / "cases" / "account-closure.jsonl").unlink()
        (self.root / "genome" / "rules" / "account-closure.toml").unlink()
        code, out, err = self.graft("rebase", "--continue")
        self.assertEqual(code, 0, out + err)
        self.assertIn("the genome changed", out)
        self.assertIn("recheck           40/40", out)
        self.assertEqual(self.cert()["outcome"], "prompt")
        self.assertEqual(self.cert()["genome"]["rules"], 4)

    def test_pause_until_the_adapter_is_served(self):
        self.edit(lambda text: "\n".join(line for line in text.splitlines() if not line.startswith("after_train")))
        code, out, _ = self.graft("rebase", "--target", "new-base")
        self.assertEqual(code, rebase.PAUSED)
        self.assertIn("Load it into the endpoint as model 'new-base-graft'", out)
        state = json.loads((self.run_dir() / "state.json").read_text())
        self.assertEqual((state["status"], state["rung"], state["round"]), ("paused", "lora", 1))
        adapter = self.run_dir() / "lora" / "round-1" / "adapter"
        self.load_adapter(adapter, "new-base-graft")
        code, out, err = self.graft("rebase", "--continue")
        self.assertEqual(code, 0, out + err)
        self.assertIn("lora round 1      52/52", out)
        self.assertNotIn("training", out)
        trained = self.cert()["ladder"][-1]["trained_on"]
        rows = (adapter.parent / "dataset.jsonl").read_text().splitlines()
        self.assertEqual(sum(trained.values()), len(rows), "what was trained on survives the pause")
        self.assertGreater(trained["sampled"], 0)

    def test_abort(self):
        self.graft("rebase", "--target", "new-base", "--ladder", "zero-shot")
        code, out, _ = self.graft("rebase", "--abort")
        self.assertEqual(code, 0)
        self.assertIn("dropped the rebase onto new-base", out)
        self.assertEqual(self.graft("rebase", "--abort")[0], 1)
        self.assertEqual(self.graft("rebase", "--continue")[0], 1)
        self.assertIn("aborted", self.graft("log")[1])
        self.assertEqual(self.graft("rebase", "--target", "prod")[0], 0)

    def test_cases_the_source_fails_are_left_out(self):
        path = self.root / "genome" / "cases" / "ticket-json.jsonl"
        extra = {"id": "ticket-never", "messages": [{"role": "user", "content": "File a ticket: hello"}],
                 "verify": [{"type": "json", "subset": {"priority": "urgent"}}]}
        path.write_text(path.read_text() + json.dumps(extra) + "\n")
        code, out, _ = self.graft("check", "--model", "prod")
        self.assertEqual(code, 1)
        self.assertIn("ticket-never", out)
        code, out, err = self.graft("rebase", "--target", "prod")
        self.assertEqual(code, 0, out + err)
        self.assertIn("52/53 cases hold on prod   1 left out", out)
        cert = self.cert()
        self.assertEqual([e["case"] for e in cert["excluded"]], ["ticket-never"])
        self.assertEqual(cert["totals"]["total"], 52)

    def test_a_suite_gate_can_fail_the_rebase(self):
        self.edit(lambda text: text.replace("min_gain = 0.0", "min_gain = 0.5"))
        code, out, _ = self.graft("rebase", "--target", "new-base")
        self.assertEqual(code, 1)
        self.assertIn("is below min_gain", out)
        self.assertIn("a capability suite gate fails", out)
        self.assertFalse(self.cert()["passed"])

    def test_unreachable_target_stops_without_training(self):
        self.edit(lambda text: text.replace('model = "open/new-base-30b"', 'model = "open/not-loaded"'))
        code, out, err = self.graft("rebase", "--target", "new-base")
        self.assertEqual(code, 1)
        self.assertIn("requests to new-base failed", err)
        self.assertIn("is not loaded", err)
        self.assertFalse((self.run_dir() / "lora").exists())
        self.edit(lambda text: text.replace('model = "open/not-loaded"', 'model = "open/new-base-30b"'))
        code, out, err = self.graft("rebase", "--continue")
        self.assertEqual(code, 0, out + err)

    def test_tampered_certificate_is_noticed(self):
        self.graft("rebase", "--target", "prod")
        path = self.run_dir() / "certificate.json"
        cert = json.loads(path.read_text())
        cert["totals"]["passed"] += 1
        path.write_text(json.dumps(cert))
        code, _, err = self.graft("show")
        self.assertEqual(code, 1)
        self.assertIn("digest no longer matches", err)

    def test_usage_errors(self):
        self.assertEqual(self.graft("rebase")[0], 2)
        code, _, err = self.graft("rebase", "--target", "nope")
        self.assertIn("no model named 'nope'", err)
        code, _, err = self.graft("rebase", "--target", "prod", "--ladder", "zero-shot,magic")
        self.assertIn("ladder rungs are", err)


class TrainerArgv(unittest.TestCase):
    fill = {"dataset": "d.jsonl", "output": "out", "base": "Qwen/Qwen3-8B", "round": "1", "template_args": "{}"}

    def test_builtin_trainer_gets_checkpointing_and_template_args(self):
        argv = rebase.trainer_argv({"method": "lora", "gradient_checkpointing": True},
                                   {**self.fill, "template_args": '{"enable_thinking": false}'})
        self.assertEqual(argv[1:3], ["-m", "graft.train_hf"])
        self.assertIn("--gradient-checkpointing", argv)
        self.assertEqual(argv[argv.index("--template-args") + 1], '{"enable_thinking": false}')
        plain = rebase.trainer_argv({"method": "lora", "gradient_checkpointing": False}, self.fill)
        self.assertNotIn("--gradient-checkpointing", plain)
        self.assertNotIn("--template-args", plain, "only passed when the target sets template_args")

    def test_own_trainer_command_can_read_template_args(self):
        argv = rebase.trainer_argv({"command": ["t", "{base}", "{template_args}"]},
                                   {**self.fill, "template_args": '{"enable_thinking": false}'})
        self.assertEqual(argv, ["t", "Qwen/Qwen3-8B", '{"enable_thinking": false}'])


class PromptBlock(unittest.TestCase):
    def test_assistant_message_shape(self):
        message = rebase.assistant_message({"content": "<think>x</think>ok",
                                            "tool_calls": [{"name": "f", "arguments": {"b": 1, "a": 2}}]})
        self.assertEqual(message["content"], "ok")
        self.assertEqual(message["tool_calls"][0]["function"], {"name": "f", "arguments": '{"a": 2, "b": 1}'})
        self.assertNotIn("tool_calls", rebase.assistant_message({"content": "plain"}))


if __name__ == "__main__":
    unittest.main()
