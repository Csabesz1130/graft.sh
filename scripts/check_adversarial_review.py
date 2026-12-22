"""Replay the skeptic's independent regression against two revisions on an unprivileged CI runner."""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PROTECTED = (
    "graft/guard.py", "graft/gateway.py", "graft/rails.py", "graft/ledger.py", "graft/trial.py",
    "graft/simulation.py", "graft/identity.py", "graft/policy.py", "graft/registration.py",
    "graft/certificate.py", "graft/episodes.py", "graft/evaluate.py", "graft/harness.py",
    "graft/rebase.py", "graft/signing.py", "graft/verifiers.py", "graft/ifc", "graft/payguard", "graft/protect.py",
    "graft/symgrad", "install.sh", "scripts/preregister.py", "scripts/check_preregistration.py",
)

# Only the test bytes cross revisions. Every imported project module comes from that run's checkout.
RUN = """
import sys, types, unittest
sys.path.insert(0, ".")
module = types.ModuleType("skeptic")
exec(compile(sys.stdin.buffer.read(), "skeptic.py", "exec"), module.__dict__)
suite = unittest.defaultTestLoader.loadTestsFromModule(module)
result = unittest.TextTestRunner(verbosity=2).run(suite)
if not result.testsRun or result.errors or result.skipped or result.expectedFailures or result.unexpectedSuccesses:
    raise SystemExit("Expected runnable tests without errors, skips or expected failures")
if sys.argv[1] == "parent":
    if not result.failures:
        raise SystemExit("Expected an assertion failure on the parent")
elif not result.wasSuccessful():
    raise SystemExit("Candidate regression failed")
print("verified", result.testsRun, flush=True)
"""


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def replay(root, mode, source):
    out = subprocess.check_output([sys.executable, "-IB", "-c", RUN, mode], input=source, cwd=root, timeout=60)
    if not re.fullmatch(rb"verified [1-9][0-9]*\n", out):
        raise ValueError(f"{mode} did not complete the regression cleanly")
    return out


def check(base):
    # A docs-only follow-up need not break an already passing test again.
    change = git("rev-list", "--first-parent", "-1", f"{base}..HEAD", "--", *PROTECTED)
    if not change:
        print("No changes to protected behavior.")
        return
    parent = git("rev-parse", change + "^1")
    path = Path("tests/reviews") / f"{parent}.json"
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"Add {path} for the latest protected change. See docs/adversarial-review.md")
    record = json.loads(path.read_text())
    reviews = record.get("breakers")
    if not isinstance(reviews, list) or len(reviews) != 3:
        raise ValueError("record all three breaker findings")
    notes = [record[k] for k in ("implementation", "integration", "skeptic")] + reviews
    if not all(isinstance(s, str) and s.strip() for s in notes) or len({s.strip() for s in notes}) != len(notes):
        raise ValueError("record distinct findings for each review role")
    if not re.fullmatch(r"tests/test_[a-z0-9_]+\.py", record["test"]):
        raise ValueError("identify one stdlib unittest file in tests/")
    test = Path(record["test"])
    if test.is_symlink() or not test.is_file():
        raise ValueError("missing regression test or unexpected symlink")
    source = test.read_bytes()
    print(f"Testing {test} against {parent} and {git('rev-parse', 'HEAD')}", flush=True)
    with tempfile.TemporaryDirectory() as work:
        old = Path(work) / "parent"
        git("worktree", "add", "--detach", "--quiet", str(old), parent)
        try:
            count = replay(old, "parent", source)
        finally:
            git("worktree", "remove", "--force", str(old))
    if count != replay(Path.cwd(), "candidate", source):
        raise ValueError("different numbers of tests on parent and candidate")
    print("Confirmed assertion failure on parent and passing regression on candidate.")


if __name__ == "__main__":
    check(sys.argv[1])
