"""Simulate benchmark edits on tiny disposable Git trees. Never change or evaluate any real case."""

import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts import check_benchmark_seal as seal

CASE = "examples/saas-billing-ops-blind60/sandbox.py"
TEST = "tests/test_saas_billing.py"


def manifest(data):
    case = hashlib.sha256(data).hexdigest()
    test = hashlib.sha256(b"assert equal").hexdigest()
    return f"{case}  {CASE}\n{test}  {TEST}\n".encode()


class BenchmarkSeal(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.repo = Path(work.name)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.git("init", "--quiet")
        for path in seal.CONTROLS:
            self.put(path, b"control")
        self.put(CASE, b"original")
        self.put(TEST, b"assert equal")
        self.put(seal.MANIFEST, manifest(b"original"))
        self.digest = hashlib.sha256(manifest(b"original")).hexdigest()

    def git(self, *args, data=b""):
        output = subprocess.check_output(["git", *args], input=data, cwd=self.repo, env=self.env)
        return output.decode().strip()

    def put(self, path, data, mode="100644"):
        blob = self.git("hash-object", "-w", "--stdin", data=data)
        self.git("update-index", "--add", "--cacheinfo", mode, blob, path)

    def verify(self):
        return seal.verify(self.repo, self.git("write-tree"), self.digest)

    def test_exact_tree_allows_unrelated_changes(self):
        self.put("README.md", b"unrelated")
        self.assertEqual(self.verify(), 2)

    def test_edited_sandbox_fails_even_with_a_rewritten_manifest(self):
        self.put(CASE, b"edited")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            self.verify()
        self.put(seal.MANIFEST, manifest(b"edited"))
        with self.assertRaisesRegex(ValueError, "differs from"):
            self.verify()

    def test_extra_file_fails_even_when_all_listed_hashes_match(self):
        self.put(CASE + "\nextra", b"extra")
        with self.assertRaisesRegex(ValueError, "file list"):
            self.verify()

    def test_missing_case_fails(self):
        self.git("update-index", "--force-remove", CASE)
        with self.assertRaisesRegex(ValueError, "file list"):
            self.verify()

    def test_replacing_the_equality_test_with_a_noop_fails(self):
        self.put(TEST, b"pass")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            self.verify()

    def test_deleted_integrity_workflow_fails(self):
        self.git("update-index", "--force-remove", ".github/workflows/benchmark-seal.yml")
        with self.assertRaisesRegex(ValueError, "missing .github/workflows/benchmark-seal.yml"):
            self.verify()

    def test_same_bytes_as_executable_or_symlink_fail(self):
        for mode in ("100755", "120000"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "regular non-executable"):
                self.put(CASE, b"original", mode)
                self.verify()
