"""Record explicit deterministic contracts. Never store raw request bodies, credentials or tracebacks."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import sys
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path


def check(modules):
    if any(not re.fullmatch(r"(tests\.test_|scripts\.)[a-z][a-z_0-9]*", name) for name in modules):
        raise ValueError("specify test modules only")
    passed = []

    class Results(unittest.TextTestResult):
        def addSuccess(self, test):
            passed.append(test.id())
            super().addSuccess(test)

    suite = unittest.defaultTestLoader.loadTestsFromNames(modules)
    started = time.monotonic()
    result = unittest.TextTestRunner(resultclass=Results).run(suite)
    root = Path.cwd().resolve()
    sources = {}
    for name in sorted(sys.modules):
        if not (name.startswith("graft.") or name in modules or name == "tests.firewall_support"):
            continue
        filename = getattr(sys.modules[name], "__file__", None)
        if filename is not None:
            path = Path(filename).resolve()
            if path.is_relative_to(root) and path.suffix == ".py":
                sources[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {
        "modules": modules,
        "recorded_utc": datetime.now(UTC).isoformat(),
        "python": platform.python_version(),
        "seconds": round(time.monotonic() - started, 3),
        "passed": sorted(passed),
        "skipped": sorted(t.id() for t, _ in result.skipped),
        "failures": sorted(t.id() for t, _ in result.failures + result.errors),
        "tests": result.testsRun,
        "sha256": sources,
        "ok": result.wasSuccessful() and len(set(passed)) == result.testsRun > 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("modules", nargs="+")
    report = check(parser.parse_args().modules)
    print(json.dumps(report, indent=2))
    raise SystemExit(int(not report["ok"]))
