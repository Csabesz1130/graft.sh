"""Data-only policy and diagnostic CLI. Solvers are loaded only on explicit request."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from graft import policy, review
from graft.extras import install_hint
from graft.preflight import THRESHOLDS, preflight

COMMANDS = ("doctor", "policy", "explain")


def configure(sub):
    p = sub.add_parser("doctor", help="check the current filesystem against the job's space requirement")
    p.add_argument("--job", choices=THRESHOLDS, default="inspect")
    p = sub.add_parser("policy", help="compile and compare declarative policies")
    commands = p.add_subparsers(dest="action", required=True)
    for action in ("validate", "diff", "migrate", "witness", "verify", "replay"):
        operation = commands.add_parser(action)
        operation.add_argument("file", type=Path)
        if action in ("migrate", "diff"):
            operation.add_argument("other", type=Path)
        if action in ("witness", "verify"):
            operation.add_argument("--reference", type=Path)
            operation.add_argument("--max-calls", type=int)
        if action == "replay":
            operation.add_argument("trace", type=Path, help="saved cumulative Z3 witness")
            operation.add_argument("--reference", type=Path, required=True)
            operation.add_argument("--summary", action="store_true")
        if action == "verify":
            operation.add_argument("--tool")
        if action == "witness":
            operation.add_argument("tool")
            operation.add_argument("--mutant", choices=["per_call", "early_expiry", "race", "session_reset"])
            operation.add_argument("--solver", choices=["integer", "z3"], default="integer")
            operation.add_argument("--without-approval", action="store_true")
    p = sub.add_parser("explain", help="explain a policy or an offline decision with explicit synthetic inputs")
    p.add_argument("file", type=Path)
    p.add_argument("--tool")
    p.add_argument("--scenario", type=Path)


def _problem(verification):
    return any(check["result"] != "unsat" for check in (
        *verification["cumulative"], *verification["widened"], verification["lifecycle"]
    ))


def _reference(path):
    return policy.compile_policy(policy.read_policy(path)) if path is not None else None


def _policy(args):
    data = policy.read_policy(args.file)
    compiled = policy.compile_policy(data)
    if args.command == "explain":
        if args.scenario or args.tool:
            if not (args.scenario and args.tool):
                raise ValueError("provide both --tool and --scenario")
            decision = policy.replay_decision(compiled, args.tool, policy.read_policy(args.scenario))
            return {"tool": args.tool, "hypothetical_outcome": decision, "dispatched": False}, 0
        return "\n".join(compiled.explain()), 0
    if args.action == "validate":
        return {"sha256": compiled.sha256, "valid": True, "warnings": policy.warnings(compiled)}, 0
    if args.action == "diff":
        candidate = _reference(args.other)
        return policy.difference(compiled, candidate), 0
    if args.action == "migrate":
        return policy.migrate(data, policy.read_policy(args.other)), 0
    reference = _reference(args.reference)
    if args.action == "replay":
        from graft import policy_replay

        report = policy_replay.replay(compiled, reference, policy.read_policy(args.trace))
        return policy_replay.summary(report) if args.summary else report, int(not report["breach_reproduced"])
    if args.action == "verify":
        from graft import smt

        bound = 5 if args.max_calls is None else args.max_calls
        result = smt.verify(compiled, reference=reference, max_calls=bound, tool=args.tool)
        return result, int(_problem(result))
    if args.action == "witness":
        if args.solver == "z3":
            from graft import smt

            bound = 5 if args.max_calls is None else args.max_calls
            result = smt.split(compiled, args.tool, reference=reference, max_calls=bound, mutant=args.mutant,
                               approved=not args.without_approval)
            return result, int(result["result"] == "unknown")
        if args.without_approval or args.max_calls not in (2, None):
            raise ValueError("the integer solver handles two calls with approvals, use --solver z3")
        return policy.counterexample(compiled, args.tool, reference=reference, mutant=args.mutant), 0
    raise ValueError("unknown policy command")


def command(args):
    try:
        if args.command == "doctor":
            result = preflight(args.job)
            print(json.dumps(result))
            absent = [name for name, present in result["modules"].items() if not present]
            print(("Ready" if result["allowed"] else "Not enough free disk space for this job")
                  + f". Optional modules not installed: {', '.join(absent) or 'none'}", file=sys.stderr)
            return 0 if result["allowed"] else 1
        if args.command == "audit-policy":
            data = policy.read_policy(args.policy)
            reference = policy.read_policy(args.reference) if args.reference else None
            report = policy.analyze(data, solver=args.solver, reference=reference)
            problem = bool(report["findings"]) or any(c["result"] != "unsat" for c in report["checks"])
            if args.solver == "z3":
                from graft import smt

                baseline = policy.compile_policy(reference) if reference else None
                report["bounded"] = smt.verify(policy.compile_policy(data), reference=baseline)
                problem = problem or _problem(report["bounded"])
            if args.review_sample:
                report["sample"] = review.compare(args.review_sample, policy.compile_policy(data),
                                                  policy.compile_policy(reference) if reference else None)
                problem = problem or bool(report["sample"]["first_mismatch_lines"])
            if args.summary:
                from graft.simulation import audit_summary

                print(audit_summary(data, report, problem, args.reference is not None))
            else:
                print(json.dumps(report, sort_keys=True))
            return int(problem)
        result, status = _policy(args)
        print(result if isinstance(result, str) else json.dumps(result, sort_keys=True))
        return status
    except ImportError:
        print(f"error: this needs PyYAML or Z3: {install_hint('policy', 'smt')}", file=sys.stderr)
        return 2
    except (ValueError, KeyError, OSError, TypeError, ArithmeticError, RecursionError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
