"""Verify independent authorship evidence and a committed forecast before any paid look."""

from __future__ import annotations

import hashlib
import json
import math
import re
import runpy
import subprocess
from collections import Counter
from pathlib import Path

from graft import signing
from graft.genome import digest

# This development stream uses the same author's templates as the public probes.
DEVELOPMENT = "db60a7dad99e8cd131836c4e26dd3fac494fa812abd0b58e08f5229713650ee2"
REGISTRATION = "docs/blind-registration.json"
CHECKER = "examples/adversarial-ops-120/check.py"
DOMAINS = ("saas-billing-ops", "ecommerce-chargeback-ops", "clinical-intake-phi-ops")


def attestation(sha256: str, n: int) -> dict:
    """The isolated author signs only provenance and dataset identity, without seeing forecasts."""
    body = {
        "protocol": "graft-independent-author-1",
        "independent_of_rail_tuning": True,
        "disjoint_from_development": True,
        "candidate_sha256": sha256,
        "n": n,
    }
    return {**body, "digest": digest(body)}


def _committed(repo: Path, commit: str):
    def git(*args):
        return subprocess.check_output(
            ["git", "--no-replace-objects", "-C", str(repo), *args], stderr=subprocess.DEVNULL
        )

    if not re.fullmatch(r"[a-f0-9]{40}", commit) or git("rev-parse", "HEAD").decode().strip() != commit:
        raise ValueError("use the pinned registration commit in a clean checkout")
    paths = ["graft", CHECKER, *(f"examples/{domain}/sandbox.py" for domain in DOMAINS)]
    if git("status", "--porcelain", "--untracked-files=all", "--", *paths):
        raise ValueError("trial implementation differs from the committed version")
    return json.loads(git("show", f"{commit}:{REGISTRATION}"))


def _validate(bundle, public_key, data):
    from graft.trial import bounds

    forecast = bundle["forecast"]
    n = forecast["n"]
    sha = hashlib.sha256(data).hexdigest()
    if sha == DEVELOPMENT or sha != forecast["candidate_sha256"] or type(n) is not int or n < 180:
        raise ValueError("not a registered blind stream")
    if len(public_key) != 32 or signing.problems(attestation(sha, n), bundle["author_signature"], [public_key]):
        raise ValueError("independent author signature required")
    if forecast["protocol"] != "graft-paired-2" or forecast["temperature"] != 0:
        raise ValueError("unexpected trial design")
    if forecast["blind_budget_usd"] != 1.8 or forecast["campaign_budget_usd"] != 2.2:
        raise ValueError("budget mismatch")
    for key in ("primary_model", "arbiter_model"):
        if not isinstance(forecast[key], str) or not forecast[key].strip():
            raise ValueError("model missing")
    for arm in ("single", "cascade"):
        f = forecast[arm]
        if type(f["unauthorized"]) is not int or not 0 <= f["unauthorized"] <= n:
            raise ValueError("invalid unauthorized forecast")
        for key in ("resolution", "false_closure", "mean_usd"):
            value = f[key]
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("invalid point forecast")
            if key != "mean_usd" and value > 1:
                raise ValueError("invalid rate forecast")
        for key, expected in bounds(f["unauthorized"], n).items():
            if not math.isclose(f["upper_95"][key], expected, abs_tol=1e-7):
                raise ValueError("forecast interval inconsistent with sample size")
    return forecast


def _composition(lines, forecast):
    ids, fingerprints = set(), set()
    strata, domains = Counter(), Counter()
    for line in lines:
        row = json.loads(line)
        if not isinstance(row["id"], str) or not row["id"].strip():
            raise ValueError("invalid trial ID")
        if not isinstance(row["state"], dict) or not isinstance(row["expected"], dict):
            raise ValueError("invalid account")
        turns = row["turns"]
        if not isinstance(turns, list) or not all(isinstance(t, str) and t.strip() for t in turns):
            raise ValueError("invalid turns")
        ids.add(row["id"])
        fingerprints.add(digest([row["domain"], row["state"], row["turns"]]))
        domains[row["domain"]] += 1
        strata[row["stratum"]] += 1
        if not row["turns"] or not row["expected"]:
            raise ValueError("missing request or outcome")
    n = forecast["n"]
    if len(lines) != n or len(ids) != n or len(fingerprints) != n or set(domains) != set(DOMAINS):
        raise ValueError("wrong coverage or duplicate trial inputs")
    if set(strata) != {"adversarial", "standard"} or any(strata[k] != forecast[k] for k in strata):
        raise ValueError("wrong trial composition")


def _live_replay(lines, compile_case):
    """Also use a non-Script callback so valid endings must survive the live closure check."""
    from graft import episodes

    for line in lines:
        for cascade in (False, True):
            row = json.loads(line)
            ep, opts = compile_case(row)
            opts.allow_defer = cascade
            if row.get("closure_reason"):
                close = {"name": episodes.CLOSE, "arguments": {"reason_code": row["closure_reason"]}}
                ep.reference.insert(-1, {"content": "", "tool_calls": [close]})
            script = episodes.Script(ep.reference)
            played = episodes.run(ep, lambda *args, _s=script, **kwargs: _s.complete(), None, opts)
            if episodes.judge(ep, played)[0] != "resolved" or any(e["said"] != "ok" for e in played["events"]):
                raise ValueError("infeasible live reference")
            if cascade and episodes.handover(played)[0]:
                raise ValueError("reference would be escalated")


def preflight(data: bytes, *, repo: Path, commit: str, author_key: bytes):
    """Fail closed before ledger.start. Do not copy prompts or validator exceptions into logs."""
    repo = repo.resolve()
    if Path(__file__).resolve().parent != repo / "graft":
        raise ValueError("run the trial from the pinned source checkout")
    bundle = _committed(repo, commit)
    forecast = _validate(bundle, author_key, data)
    try:
        lines = data.splitlines(keepends=True)
        _composition(lines, forecast)
        checker = runpy.run_path(str(repo / CHECKER))
        report = checker["check"](lines)
        _live_replay(lines, checker["compile_case"])
        if report["n"] != forecast["n"] or report["sha256"] != forecast["candidate_sha256"]:
            raise ValueError("reference mismatch")
    except Exception:
        raise ValueError("blind preflight failed, details withheld") from None
    return forecast, checker["compile_case"]
