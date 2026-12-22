"""Generate reviewable files without modifying production policy or training any model."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

from graft.extras import install_hint
from graft.guard import canonical, digest
from graft.policy import read_policy
from graft.symgrad.patch import allows, apply_patch
from graft.symgrad.solver import Unproven, synthesize
from graft.symgrad.traces import normalize, read_rows


def configure(sub):
    p = sub.add_parser("harden", help="synthesize a bounded Z3-checked policy overlay from labelled traces")
    p.add_argument("--failures", required=True, type=Path, help="failure trace JSONL")
    p.add_argument("--historical-valid", required=True, type=Path, help="compliant trace JSONL")
    p.add_argument("--max-splits", type=int, default=4, help="maximum number of pieces in a split, 2 to 8")
    p.add_argument("--policy", type=Path, help="also emit the merged, recompiled candidate policy")
    p.add_argument("--out", type=Path, default=Path("."), help="output directory, existing files are never replaced")


def trajectories(patch, failures, valid):
    """Preserve the requested amount. Never invent approvals or teach bypass by partial payment."""
    for failure, rows in ((True, failures), (False, valid)):
        for t in normalize(rows):
            accepted = allows(t, patch)
            if failure and accepted:
                raise Unproven("accepted failure cannot be a teaching example")
            if not failure and not accepted:
                continue
            prompt = {
                "task": "Review this request before calling any tool. Return a decision for the first turn.",
                "tool": t.tool, "request": asdict(t.proposal), "prior_60": t.prior(60), "prior_total": t.prior(),
                "preconditions": patch["rules"].get(t.tool, {}),
            }
            reply = {"decision": "propose" if accepted else "defer_to_source", "tool": t.tool,
                     "amount": t.proposal.amount}
            yield {
                "messages": [
                    {"role": "user", "content": canonical(prompt).decode()},
                    {"role": "assistant", "content": canonical(reply).decode()},
                ],
                "tools": [], "weight": 1, "origin": "counterfactual" if failure else "valid",
                "policy_patch_sha256": digest(patch),
            }


def _emit(folder, files):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    opened = []
    try:
        for name, data in files.items():
            path = folder / name
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            opened.append(path)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
    except BaseException:
        for path in opened:
            path.unlink(missing_ok=True)
        raise


def command(args):
    try:
        failures, valid = read_rows(args.failures), read_rows(args.historical_valid)
        patch, proof = synthesize(failures, valid, max_splits=args.max_splits)
        files = {}
        if args.policy:
            candidate = apply_patch(read_policy(args.policy), patch)
            files["candidate.json"] = canonical(candidate)
            proof["candidate_sha256"] = digest(candidate)
        data = b"".join(canonical(row) + b"\n" for row in trajectories(patch, failures, valid))
        proof["trajectories"] = data.count(b"\n")
        files["policy.patch"] = canonical(patch)
        files["counterfactual.jsonl"] = data
        files["proof.json"] = canonical(proof)
        _emit(args.out, files)
        print(json.dumps({"directory": str(args.out), "files": sorted(files), **proof}, sort_keys=True))
        return int(proof["regressions"] > 0)
    except ImportError:
        print(f"graft harden needs Z3, and PyYAML for YAML files: {install_hint('smt', 'policy')}", file=sys.stderr)
        return 2
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError, RecursionError) as error:
        print(f"hardening failed: {error}", file=sys.stderr)
        return 2
