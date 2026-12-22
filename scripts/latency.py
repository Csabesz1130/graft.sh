"""Warm latency benchmarks for the three hot paths, for later CI.

Run from the repository root with no arguments:

    python -m scripts.latency

The module prints one JSON document to stdout with p50, p95 and p99 in
microseconds, measured with ``time.perf_counter_ns()`` over 500 samples after
a warmup, plus the environment that produced them.  It exits non-zero only
when a correctness or measurement assertion fails.  No network, no
subprocess, no threads, no command-line arguments.  SQLite work happens inside
a ``TemporaryDirectory`` that is removed on exit.

The three measured paths are:

1. ``graft.policy.Rule.evaluate`` on the allow path (returns ``""``).
2. ``graft.ledger.Ledger.reserve`` with SQLite durability and a unique
   idempotency key per sample.
3. ``graft.evidence.Signer.issue`` for an authorization receipt, using an
   ephemeral two-role signer.

``graft`` imports are intentionally lazy so this file can be syntax checked,
imported and reviewed in environments where the package dependencies are
incomplete.  No timing result is stored in this file; every number printed is
measured at run time.
"""

from __future__ import annotations

import base64
import itertools
import json
import os
import platform
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path

SCHEMA = "graft-latency/1"
SAMPLES = 500
WARMUP = 50
UNIT = "microseconds"

# Allow both ``python -m scripts.latency`` and ``python scripts/latency.py``.
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# Mirrors the billing scenario economics in graft/showcase.py:66-78 so the
# allow path exercises real guards (role, bounds, facts, max_age, thresholds).
RULE_SPEC = {
    "format": "graft-policy/1",
    "id": "latency-billing",
    "version": 1,
    "unit": "USD.cent",
    "limit": 25_000,
    "window_seconds": 2_592_000,
    "rules": {
        "refund": {
            "role": "support",
            "maximum": 20_000,
            "facts": {"paid": True},
            "fulfills": "cash_refund",
            "prohibited": ["closed"],
            "max_age": 2_592_000,
            "approval_above": 20_000,
        }
    },
}

NOW = 1_700_000_000
SIGNING_CONTEXT = {
    "human": "person-agent",
    "agent": "agent",
    "service": "service",
    "authority": "publisher",
    "approver": None,
    "mode": "enforce+receipt",
    "tool": "refund",
    "policy_sha256": "0" * 64,
    "policy_version": 1,
    "arguments_sha256": "1" * 64,
    "upstream_read_receipt_sha256": None,
    "used_before": 0,
    "budget": {"bucket": "latency", "unit": "count", "ceiling": 1_000_000_000, "seconds": 0},
    "record_sha256": "2" * 64,
}


def percentile(values, fraction):
    """Linear interpolation between closest ranks over an ascending sequence."""
    if not values:
        raise ValueError("no samples")
    if not 0.0 <= fraction <= 1.0:
        raise ValueError("fraction out of range")
    if len(values) == 1:
        return float(values[0])
    position = (len(values) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    weight = position - lower
    return values[lower] + (values[upper] - values[lower]) * weight


def _us(nanoseconds):
    return round(nanoseconds / 1000.0, 3)


def _measure(call, *, verify=None, samples=SAMPLES, warmup=WARMUP):
    """Time ``call`` after warmup and return microsecond percentiles."""
    for _ in range(warmup):
        result = call()
        if verify is not None:
            verify(result)
    timings = []
    for _ in range(samples):
        started = time.perf_counter_ns()
        result = call()
        elapsed = time.perf_counter_ns() - started
        if verify is not None:
            verify(result)
        if elapsed <= 0:
            raise AssertionError("perf_counter_ns returned a non-positive interval")
        timings.append(elapsed)
    timings.sort()
    return {
        "samples": len(timings),
        "warmup": warmup,
        "unit": UNIT,
        "min_us": _us(timings[0]),
        "p50_us": _us(percentile(timings, 0.50)),
        "p95_us": _us(percentile(timings, 0.95)),
        "p99_us": _us(percentile(timings, 0.99)),
        "max_us": _us(timings[-1]),
        "mean_us": _us(statistics.fmean(timings)),
    }


def bench_rule_evaluate():
    """(1) Compiled Rule.evaluate allow path."""
    from types import SimpleNamespace

    from graft.policy import compile_policy

    policy = compile_policy(RULE_SPEC)
    rule = policy.rules["refund"]
    identity = SimpleNamespace(
        role="support", human="person-agent", agent="agent", service="service", approver=None
    )
    record = {"created": NOW - 60, "state": "open", "facts": {"paid": True}}
    arguments = {
        "amount": 20_000,
        "identity": identity,
        "record": record,
        "now": NOW,
        "fulfilled": frozenset(),
        "used": 0,
    }

    def call():
        return rule.evaluate(**arguments)

    def verify(reason):
        assert reason == "", f"expected allow, got {reason!r}"

    stats = _measure(call, verify=verify)
    stats["path"] = "graft.policy.Rule.evaluate allow path"
    stats["expected_result"] = ""
    return stats


class _Tick:
    """Monotonic integer clock so the ledger never sees time regress."""

    def __init__(self, start):
        self.value = start

    def __call__(self):
        self.value += 1
        return self.value


def bench_ledger_reserve(directory):
    """(2) Ledger.reserve: durable SQLite reservation, unique key per sample."""
    from graft.ledger import Budget, Ledger

    path = Path(directory) / "latency.db"
    ledger = Ledger(path, clock=_Tick(NOW))
    budget = Budget("latency", "count", 1_000_000_000, 0)
    counter = itertools.count(1)
    transactions = []

    def call():
        key = f"sample-{next(counter):06d}"
        return ledger.reserve("acme", key, budget, 1, {"unit": "count", "resource": key})

    def verify(decision):
        assert decision.status == "RESERVED", decision
        assert decision.replay is False
        assert decision.version == 1
        assert len(decision.tx) == 32
        transactions.append(decision.tx)

    stats = _measure(call, verify=verify)
    assert len(set(transactions)) == len(transactions) == SAMPLES + WARMUP
    stats["path"] = "graft.ledger.Ledger.reserve durable unique reservation"
    stats["expected_result"] = "RESERVED"
    return stats


def bench_signer_issue():
    """(3) Ephemeral Signer issuance of authorization receipts."""
    from graft.evidence import Signer, shape

    signer = Signer.ephemeral()
    counter = itertools.count(1)

    def call():
        sequence = next(counter)
        return signer.issue(
            "acme",
            f"{sequence:032x}",
            sequence,
            NOW,
            "DISPATCHED",
            SIGNING_CONTEXT,
            None,
            None,
        )

    def verify(receipt):
        body = receipt["body"]
        assert shape(body), "receipt body failed shape()"
        assert body["kind"] == "authorization"
        assert body["status"] == "DISPATCHED"
        assert body["sequence"] >= 1
        raw = base64.b64decode(receipt["signature"], validate=True)
        assert len(raw) == 64, "Ed25519 signature must be 64 bytes"

    stats = _measure(call, verify=verify)
    stats["path"] = "graft.evidence.Signer.issue authorization receipt"
    stats["expected_result"] = "DISPATCHED authorization envelope"
    return stats


def environment():
    clock = time.get_clock_info("perf_counter")
    return {
        "python": sys.version.split()[0],
        "implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_count": os.cpu_count(),
        "sqlite": sqlite3.sqlite_version,
        "perf_counter": {
            "monotonic": clock.monotonic,
            "adjustable": clock.adjustable,
            "resolution_seconds": clock.resolution,
        },
        "unit": UNIT,
    }


def main():
    if len(sys.argv) != 1:
        print("error: scripts.latency takes no arguments", file=sys.stderr)
        return 2
    try:
        result = {
            "schema": SCHEMA,
            "samples": SAMPLES,
            "warmup": WARMUP,
            "environment": environment(),
            "benchmarks": {},
        }
        with tempfile.TemporaryDirectory(prefix="graft-latency-") as directory:
            result["benchmarks"]["rule_evaluate_allow"] = bench_rule_evaluate()
            result["benchmarks"]["ledger_reserve"] = bench_ledger_reserve(directory)
            result["benchmarks"]["signer_issue"] = bench_signer_issue()
        for name, stats in result["benchmarks"].items():
            assert stats["samples"] == SAMPLES, f"{name}: expected {SAMPLES} samples"
            assert stats["min_us"] <= stats["p50_us"] <= stats["p95_us"] <= stats["p99_us"], name
            assert stats["p99_us"] <= stats["max_us"], name
    except AssertionError as error:
        print(f"error: latency assertion failed: {error}", file=sys.stderr)
        return 1
    except ImportError as error:
        print(f"error: cannot import the benchmarked package: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
