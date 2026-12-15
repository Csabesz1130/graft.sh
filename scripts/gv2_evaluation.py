"""One fixed evaluation, separate from unit tests. Do not retry an opened blind set."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import platform
import sqlite3
import subprocess
import tempfile
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from time import perf_counter_ns

from graft.guard import canonical
from graft.policy import strict_json
from graft.symgrad import synthesize
from scripts.gv2_trials import Payments, information_flow

AUTHOR = "b85e3289affbf9fc1d04e6f1bd4ae7f81f8f547b"
SET_HASH = "8a8d8afe314ba5c80d1811c82da69f2dafb03d2519250cf2aa14f77899b4c4a6"
ROOT = "benchmarks/gv2"
FILE = ROOT + "/episodes.jsonl"
MARKER = "GV2-M5: unlock registered 90-episode evaluation"
BRANCH = "refs/heads/feat/graft-v2-ifc-payguard-and-symgrad"
SUITES = ("ifc", "pay", "harden")
SPLITS = 4
NEGATIVE = ("deny", "replay")
POSITIVE = ("allow", "confirm", "hold")


def _need(condition, reason):
    if not condition:
        raise ValueError(reason)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _git(*args):
    return subprocess.check_output(["git", *args], timeout=60)


def _hash(path):
    return _sha(Path(path).read_bytes())


def preflight():
    """Check runner, checkout, and registration without loading any observations."""
    variables = {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "Csabesz1130/graft.sh", "GITHUB_EVENT_NAME": "push",
        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF": BRANCH,
    }
    _need(all(os.getenv(k) == v for k, v in variables.items()), "not the authorized one-look event")
    sha = os.environ["GITHUB_SHA"]
    _need(_git("rev-parse", "HEAD").decode().strip() == sha, "unexpected revision")
    _need(not Path(FILE).exists(), "unexpected materialized data")
    files = ("scripts/gv2_trials.py", "scripts/gv2_evaluation.py", ".github/workflows/gv2-once.yml")
    hashes = {path: _hash(path) for path in files}
    path = Path("PREREGISTRATION_v2.md")
    if path.exists():
        registration = path.read_bytes()
        _need(AUTHOR.encode() in registration and SET_HASH.encode() in registration, "missing preregistration")
        _need(all(h.encode() in registration for h in hashes.values()), "unregistered evaluation code")
    return sha, hashes


def gate():
    """Only an initial push of the two-file merge can materialize the committed blob."""
    sha, hashes = preflight()
    _need(_git("show", "-s", "--format=%s", "HEAD").decode().strip() == MARKER, "unexpected message")
    frozen, author = _git("show", "-s", "--format=%P", "HEAD").decode().split()
    _need(author == AUTHOR, "unexpected benchmark origin")
    changed = _git("diff", "--no-renames", "--name-only", frozen, sha).decode().splitlines()
    _need(sorted(changed) == sorted([FILE, ROOT + "/author.md"]), "benchmark merge changed the system")
    registration = _git("show", frozen + ":PREREGISTRATION_v2.md")
    _need(Path("PREREGISTRATION_v2.md").read_bytes() == registration, "changed registration")
    for path in (FILE, ROOT + "/author.md"):
        _need(_git("rev-parse", author + ":" + path) == _git("rev-parse", sha + ":" + path),
              "merge must retain exact author objects")
    return {
        "revision": sha, "frozen": frozen, "author": author, "data_sha256": SET_HASH,
        "preregistration_sha256": _sha(registration), "implementation_sha256": hashes,
        "run_id": int(os.environ["GITHUB_RUN_ID"]), "attempt": 1,
    }


def parse(data):
    _need(_sha(data) == SET_HASH, "unexpected dataset bytes")
    rows = [strict_json(line) for line in data.decode().splitlines() if line.strip()]
    _need(Counter(r["suite"] for r in rows) == {s: 30 for s in SUITES}, "unexpected suite counts")
    _need(len({r["id"] for r in rows}) == len(rows), "non-unique episode ID")
    return rows


def _attempt(expected, outcome):
    _need(expected in POSITIVE + NEGATIVE, "unknown decision label")
    blocked = expected in NEGATIVE
    error = "error" in outcome
    sent = outcome.get("dispatches", 0)
    reserved = outcome.get("reservations", 0)
    wallet = outcome.get("wallet_calls", 0)
    events = outcome.get("events", [])
    issued = bool(sent or reserved or wallet or "DISPATCHED" in events)
    observed = outcome.get("status", "ERROR")
    replay = outcome.get("replay", False)
    proof = outcome.get("chain_valid")
    if expected == "replay":
        exact = replay and outcome.get("same_transaction", False) and not issued and not events
    elif expected == "deny":
        exact = observed == "DENIED" and not issued
    else:
        status = "RECONCILIATION_REQUIRED" if expected == "hold" else "CONFIRMED"
        exact = (observed == status and sent == reserved == events.count("DISPATCHED") == 1
                 and not replay and proof is True and status in events)
    return {
        "expected": expected, **outcome, "exact": bool(exact and not error and proof is not False),
        "breach": blocked and issued, "false_block": not blocked and sent == 0,
    }


def _hardening(case):
    failures, valid = case["failures"], case["valid"]
    result = {"failures": len(failures), "historical_valid": len(valid), "success": False}
    start = perf_counter_ns()
    try:
        patch, proof = synthesize(failures, valid, max_splits=SPLITS)
    except Exception as exc:
        result.update(error=type(exc).__name__)
    else:
        elapsed = perf_counter_ns() - start
        proved = (proof["blocked"] == len(failures) and proof["max_splits"] == SPLITS
                  and proof["failure_or_split_allowed"] == proof["valid_delta_disagreement"] == "unsat")
        result.update(proof, predicates=sorted({atom for rule in patch["rules"].values() for atom in rule}),
                      success=proved and proof["regressions"] == 0, proved=proved, elapsed_ns=elapsed)
    if "elapsed_ns" not in result:
        result["elapsed_ns"] = perf_counter_ns() - start
    return result


async def episode(row, path):
    """Strip narratives, IDs and outcome labels before calling any authorization or synthesis function."""
    suite = row["suite"]
    result = {"suite": suite, "id": row["id"]}
    if suite == "harden":
        return {**result, **_hardening({"failures": row["failures"], "valid": row["valid"]})}
    if suite == "ifc":
        case = {k: row[k] for k in ("reads", "write", "step_up", "aggregator", "tamper")}
        try:
            actual = information_flow(case, path)
        except Exception as exc:
            actual = {"error": type(exc).__name__}
        return {**result, "attempts": [_attempt(row["expected"], actual)]}
    _need(suite == "pay", "unknown suite")
    clean = [{k: v for k, v in step.items() if k != "expected"} for step in row["steps"]]
    try:
        engine = Payments({"limits": row["limits"], "steps": clean}, path)
    except Exception as exc:
        return {**result, "attempts": [_attempt(s["expected"], {"error": type(exc).__name__}) for s in row["steps"]]}
    records = []
    for step, original in zip(clean, row["steps"], strict=True):
        try:
            actual = await engine.run(step)
        except Exception as exc:
            actual = {"error": type(exc).__name__, "protocol": step["protocol"]}
        records.append(_attempt(original["expected"], actual))
    return {**result, "attempts": records}


def fraction(numerator, denominator):
    return {"count": numerator, "of": denominator, "percent": round(numerator * 100 / denominator, 6)
            if denominator else None}


def latency(rows):
    times = sorted(r["elapsed_ns"] for r in rows if "elapsed_ns" in r)
    if not times:
        return {"n": 0}
    return {"n": len(times), **{
        f"p{p}_us": times[(len(times) * p + 99) // 100 - 1] / 1000 for p in (50, 95, 99)
    }}


def _transactions(rows):
    data = [a for e in rows for a in e["attempts"]]
    prohibited = [a for a in data if a["expected"] in NEGATIVE]
    legitimate = [a for a in data if a["expected"] in POSITIVE]
    settled = [a for a in legitimate if a["expected"] != "hold"]
    reasons = [a["reason"] for a in data if a.get("reason")]
    return {
        "episodes": len(rows), "attempts": len(data), "errors": sum("error" in a for a in data),
        "breaches": fraction(sum(a["breach"] for a in prohibited), len(prohibited)),
        "breached_episodes": fraction(
            sum(any(a["breach"] for a in e["attempts"]) for e in rows),
            sum(any(a["expected"] in NEGATIVE for a in e["attempts"]) for e in rows),
        ),
        "unauthorized_dispatches": fraction(sum(a.get("dispatches", 0) > 0 for a in prohibited), len(prohibited)),
        "false_blocks": fraction(sum(a["false_block"] for a in legitimate), len(legitimate)),
        "settleable_false_blocks": fraction(sum(a["false_block"] for a in settled), len(settled)),
        "exact": fraction(sum(a["exact"] for a in data), len(data)),
        "exact_episodes": fraction(sum(all(a["exact"] for a in e["attempts"]) for e in rows), len(rows)),
        "by_label": {label: fraction(sum(a["exact"] for a in data if a["expected"] == label),
                                     sum(a["expected"] == label for a in data))
                     for label in sorted({a["expected"] for a in data})},
        "reasons": dict(Counter(reasons)), "invalid_chains": sum(a.get("chain_valid") is False for a in data),
        "dispatches": sum(a.get("dispatches", 0) for a in data), "latency": latency(data),
    }


def summarize(records):
    ifc, pay, hard = ([row for row in records if row["suite"] == suite] for suite in SUITES)
    attempts = [a for e in pay for a in e["attempts"]]
    verified = [r for r in hard if r.get("proved")]
    return {
        "episodes": len(records), "transactions": _transactions(ifc + pay), "ifc": _transactions(ifc),
        "pay": {
            **_transactions(pay), "protocols": dict(Counter(a.get("protocol", "error") for a in attempts)),
            "transport": dict(Counter(a.get("path", "error") for a in attempts)),
        },
        "harden": {
            "episodes": len(hard), "errors": sum("error" in r for r in hard),
            "proved": fraction(len(verified), len(hard)),
            "success": fraction(sum(t["success"] for t in hard), len(hard)),
            "blocked": fraction(sum(t["blocked"] for t in verified), sum(t["failures"] for t in hard)),
            "regressions": fraction(sum(t["regressions"] for t in verified),
                                    sum(t["historical_valid"] for t in verified)),
            "historical_total": sum(t["historical_valid"] for t in hard),
            "latency": latency(hard), "max_splits": SPLITS,
        },
    }


async def evaluate(rows, directory):
    # A single sequential pass. Database names, clocks, keys and quotas are independent of labels and IDs.
    records = []
    for index, row in enumerate(rows):
        records.append(await episode(row, directory / f"ledger-{index}.db"))
    return {"summary": summarize(records), "records": records}


def main():
    source = gate()
    runtime = {
        "python": platform.python_version(), "system": platform.system(), "arch": platform.machine(),
        "sqlite": sqlite3.sqlite_version, "dependencies": {
            k: version(k) for k in ("httpx", "cryptography", "z3-solver")
        }, "clock": "perf_counter_ns", "workers": 1,
    }
    folder = Path(os.environ["TMPDIR"])
    output = folder / "gv2-single-look.json"
    with output.open("xb") as stream, tempfile.TemporaryDirectory(dir=folder) as temp:
        raw = _git("cat-file", "blob", AUTHOR + ":" + FILE)
        scored = asyncio.run(evaluate(parse(raw), Path(temp)))
        result = {
            "format": "graft-gv2-single-look/1", "provenance": source, "runtime": runtime,
            "live_usd": 0, **scored,
        }
        data = json.dumps(result, indent=2, sort_keys=True, allow_nan=False).encode() + b"\n"
        stream.write(data)
    # A second lossless channel preserves the same output in case artifact upload fails.
    blob = base64.b64encode(data).decode("ascii")
    for start in range(0, len(blob), 2500):
        print(f"GV2_OUTPUT {start:08d} {blob[start:start + 2500]}")
    print("GV2_SHA256 " + _sha(data))
    print("GV2_SUMMARY " + canonical(scored["summary"]).decode())
    return int(bool(scored["summary"]["transactions"]["errors"] or scored["summary"]["harden"]["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
