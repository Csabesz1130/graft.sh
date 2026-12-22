import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from graft import certificate, config, genome, harness, rebase
from tests.support import ExampleCase, graft


class HarnessIdentity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = config.Project(self.root, {
            "episodes": {"sandbox": "default.py:Sandbox"},
            "models": {"worker": {"argv": ["python3", "worker.py", "--option", "hidden"]}},
            "harness": {"files": ["helper.py"]},
        })
        self.state = {"target": "worker"}
        self.spec = SimpleNamespace(sandbox="override.py:Sandbox")
        verify = [{"type": "all", "of": [{"type": "command", "argv": ["bash", "check.sh"]}]}]
        self.cases = SimpleNamespace(cases=[
            SimpleNamespace(episode=self.spec, units=[]),
            SimpleNamespace(episode=SimpleNamespace(sandbox=None), units=[]),
            SimpleNamespace(episode=None, units=[SimpleNamespace(verify=verify)]),
        ])
        self.names = ("default.py", "override.py", "helper.py", "worker.py", "check.sh")
        for name in self.names:
            (self.root / name).write_text("raise AssertionError('must not execute')")

    def stamp(self):
        return harness.snapshot(self.project, self.cases, self.state)

    def test_tool_wrapper_selectors_and_contents_matter(self):
        stamp = self.stamp()
        self.assertNotIn("hidden", json.dumps(stamp))
        self.assertNotIn(str(self.root), json.dumps(stamp))
        for name in self.names:
            with self.subTest(name=name):
                path = self.root / name
                old = path.read_bytes()
                path.write_bytes(b"other implementation")
                self.assertNotEqual(self.stamp()["sha256"], stamp["sha256"])
                path.write_bytes(old)
        self.assertEqual(self.stamp(), stamp)
        self.spec.sandbox = "override.py:NewSelector"
        self.assertNotEqual(self.stamp(), stamp)

    def test_core_change_and_forged_component_digest(self):
        with patch.object(harness, "PACKAGE", self.root):
            source = self.root / "episodes.py"
            source.write_bytes(b"old")
            before = self.stamp()
            source.write_bytes(b"new")
            after = self.stamp()
        self.assertNotEqual(before["sha256"], after["sha256"])
        after["sha256"] = before["sha256"]
        self.assertFalse(harness.matches(after, before["sha256"]))

    def test_missing_sandbox_fails_before_evaluation(self):
        (self.root / "override.py").unlink()
        with self.assertRaisesRegex(config.ConfigError, "missing harness file"):
            self.stamp()

    def test_external_suite_settings_data_and_command_verifier_are_bound(self):
        self.project.raw["suites"] = {"extra": {"path": "external.jsonl", "max_loss": 0.1}}
        case = {"messages": [{"role": "user", "content": "question"}],
                "verify": [{"type": "command", "argv": ["python3", "outside.py"]}]}
        suite = self.root / "external.jsonl"
        suite.write_text(json.dumps(case))
        wrapper = self.root / "outside.py"
        wrapper.write_text("raise AssertionError()")
        before = self.stamp()
        wrapper.write_text("# changed")
        after = self.stamp()
        self.assertNotEqual(before, after)
        suite.write_text(json.dumps(case) + "\n")
        changed = self.stamp()
        self.assertNotEqual(after, changed)
        settings = harness.config_digest(self.project)
        self.project.raw["suites"]["extra"]["max_loss"] = 0.9
        self.assertNotEqual(settings, harness.config_digest(self.project))
        self.assertEqual(changed, self.stamp(), "a threshold change preserves the code and case bytes")

    def test_legacy_certificate_requires_new_evidence_only_when_pinned(self):
        path = self.root / "cert.json"
        # the sections every certificate has had since the first version, and no harness
        body = {"passed": True, "genome": {}, "source": {}, "target": {}, "graft": {}, "totals": {}}
        path.write_text(json.dumps({**body, "digest": genome.digest(body)}))
        self.assertEqual(graft("check-certificate", str(path), cwd=self.root)[0], 0)
        self.assertEqual(graft("check-certificate", str(path), "--harness-sha256", "0" * 64, cwd=self.root)[0], 1)


class AttestedRun(ExampleCase):
    def test_certificate_and_export_pin_the_same_code(self):
        code, out, err = self.graft("rebase", "--target", "prod")
        self.assertEqual(code, 0, out + err)
        path = next(self.root.glob(".graft/grafts/prod/*/certificate.json"))
        cert = json.loads(path.read_text())
        self.assertTrue(certificate.intact(cert))
        self.assertEqual(cert["command_digests"], [genome.digest(["graft", "rebase", "--target", "prod"])])
        stamp = cert["harness"]
        required = {"evaluate.py", "episodes.py", "runners.py", "rebase.py", "verifiers.py"}
        self.assertTrue(required <= stamp["core"].keys())
        self.assertEqual(self.graft("export", "--out", "demo.zip")[0], 0)
        for item in (str(path), "demo.zip"):
            self.assertEqual(self.graft("check-certificate", item, "--harness-sha256", stamp["sha256"])[0], 0)
            self.assertEqual(self.graft("check-certificate", item, "--harness-sha256", "0" * 64)[0], 1)
        stamp["core"]["episodes.py"] = "0" * 64
        self.assertFalse(certificate.intact(cert))

    def test_drift_blocks_continuation_and_close(self):
        helper = self.root / "outbound.py"
        helper.write_text("# original")
        self.edit(lambda s: s + '\n[harness]\nfiles = ["outbound.py"]\n')
        project = config.load(self.root)
        found = genome.load(project.genome_dir)
        run = rebase.Rebase.start(project, found, "prod", None, ["zero-shot"], {})
        helper.write_text("# inject a hint")
        with self.assertRaisesRegex(rebase.RebaseError, "harness changed"):
            rebase.Rebase.resume(project, found)
        with self.assertRaisesRegex(rebase.RebaseError, "harness changed"):
            run.close(True, [])
        self.assertFalse((run.dir / "certificate.json").exists())
