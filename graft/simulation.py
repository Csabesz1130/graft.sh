"""Small, disconnected transaction exercises for reviewers and CI."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

from graft import evidence, review, signing
from graft.extras import install_hint
from graft.guard import canonical, digest
from graft.ledger import Database
from graft.policy import compile_policy, read_policy
from graft.showcase import PACKS, isolated, recovery_case, run_case


def configure(sub):
    p = sub.add_parser("simulate", help="run a synthetic gateway case without a live provider")
    p.add_argument("scenario", choices=sorted(PACKS))
    p.add_argument("--experiment", choices=("standard", "race", "lost-reply"), default="standard")
    p.add_argument("--policy", type=Path, help="try a proposed policy on the standard case")
    p.add_argument("--export", type=Path, help="new directory for signed evidence and public test keys")
    p.add_argument("--json", action="store_true", help="print the complete report")
    p.add_argument("--postgres", action="store_true",
                   help="use a fresh schema on the explicit GRAFT_DISPOSABLE_POSTGRES test database")


def amount(value, unit):
    for code, symbol, places in (("USD.cent", "$", 2), ("USD.micro", "$", 6), ("EUR.cent", "€", 2)):
        if unit == code:
            whole, part = divmod(abs(value), 10 ** places)
            return f"{'-' if value < 0 else ''}{symbol}{whole:,}.{part:0{places}d}"
    return f"{value:,} {unit}"


def audit_summary(data, report, problem, compared):
    unit = data["unit"]
    label = "reference comparison" if compared else "self-check only"
    lines = [f"{data['id']} v{data['version']}  |  {label}  |  cap {amount(data['limit'], unit)}"]
    for row in report["findings"]:
        lines.append("Review   " + (row["tool"] + "  " if "tool" in row else "") + row["change"])
    for row in report["checks"]:
        result = row["result"]
        if result == "sat":
            total = sum(row["amounts"])
            terms = " + ".join(amount(n, unit) for n in row["amounts"])
            delay = row.get("delay_seconds", row.get("times", [0])[-1])
            gap = f"  ({delay}s apart)" if delay else ""
            lines.append(f"{row['tool']}   {terms} = {amount(total, unit)}{gap}")
            lines.append(f"Excess   {amount(row['excess'], unit)} over {amount(row['reference_limit'], unit)}")
        else:
            outcome = "no two-call breach found" if result == "unsat" else "solver inconclusive"
            lines.append(f"{row.get('tool', 'check')}   {outcome}")
    if "bounded" in report:
        b = report["bounded"]
        for key in ("cumulative", "widened"):
            for check in b[key]:
                lines.append(f"Z3 {key}  {check['tool']}  {check['result']}")
        lines.append(f"Z3 lifecycle  {b['lifecycle']['result']}")
    if "sample" in report:
        lines.extend(review.summary(report["sample"]))
    lines.append("REVIEW REQUIRED" if problem else "PASS  |  bounded checks only")
    return "\n".join(lines)


@contextmanager
def disposable_postgres():
    """Never connect implicitly. Use a unique search path per exercise, including both workers."""
    dsn = os.getenv("GRAFT_DISPOSABLE_POSTGRES", "").strip()
    if not dsn:
        raise ValueError("set GRAFT_DISPOSABLE_POSTGRES to a dedicated test database")
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    from psycopg.rows import dict_row

    schema = "graft_demo_" + uuid.uuid4().hex
    try:
        config = conninfo_to_dict(dsn)
        if not all(config.get(k) for k in ("dbname", "host", "user")):
            raise ValueError("the disposable database requires an explicit host, dbname and user")
        with psycopg.connect(dsn, connect_timeout=5, autocommit=True) as db:
            db.execute(f"CREATE SCHEMA {schema}")
            try:
                def connect():
                    return psycopg.connect(dsn, row_factory=dict_row, connect_timeout=5,
                                           options=f"-c search_path={schema}")

                yield Database("postgresql://", connect=connect)
            finally:
                db.execute(f"DROP SCHEMA {schema} CASCADE")
    except psycopg.Error:
        # Database exceptions can include connection strings. Never echo the DSN.
        raise ValueError(f"disposable PostgreSQL operation failed, check test schema {schema}") from None


def run(args):
    if args.policy and args.experiment != "standard":
        raise ValueError("race and lost-reply use the original scenario policy")
    spec = read_policy(args.policy) if args.policy else None
    if spec is not None:
        pack, policy = PACKS[args.scenario], compile_policy(spec)
        if pack.tool not in policy.rules or pack.unit != policy.unit:
            raise ValueError(f"the {args.scenario} scenario calls {pack.tool} in {pack.unit}, this policy has "
                             f"{', '.join(policy.rules)} in {policy.unit}. For other tools use "
                             "graft explain POLICY --tool TOOL --scenario SCENARIO.json")
    if not args.postgres:
        report = isolated(args.scenario, spec, scenario=args.experiment)
    else:
        with disposable_postgres() as database:
            if args.experiment == "standard":
                report = run_case(database, args.scenario, spec)
            else:
                report = recovery_case(database, args.scenario, args.experiment)
    return dict(report, backend="PostgreSQL" if args.postgres else "SQLite", mode=args.experiment)


def _standard_matches(report, pack):
    """Reconcile the fixed three proposals with the local ledger, including unsigned denials."""
    rows = report["transactions"]
    if [row["resource"] for row in rows] != ["restricted", "first", "second"]:
        return False
    expected = []
    used = 0
    for row in rows:
        if (type(row["amount"]) is not int or row["amount"] != pack.amount
                or row["agent"] != ("other" if row["resource"] == "second" else "agent")):
            return False
        tx, status, reason = row["tx"], row["status"], row["reason"]
        expected.append((tx, "PROPOSED", ""))
        if status == "CONFIRMED" and reason == "":
            used += pack.amount
            expected.extend((tx, step, "") for step in ("VALIDATED", "RESERVED", "DISPATCHED", "CONFIRMED"))
            shadow = "WOULD_ALLOW"
        elif status == "DENIED" and isinstance(reason, str) and reason:
            expected.append((tx, "DENIED", reason))
            shadow = "WOULD_DENY"
        else:
            return False
        if (type(row["used"]) is not int or row["used"] != used
                or row["shadow"] != shadow or row["shadow_reason"] != reason):
            return False

    events = report["events"]
    if expected != [(e["tx"], e["status"], e["reason"]) for e in events]:
        return False
    signed = []
    for index, event in enumerate(events, 1):
        if event["seq"] != index or event["tenant"] != report["tenant"]:
            return False
        receipt = event["receipt"]
        if event["status"] in ("DISPATCHED", "CONFIRMED"):
            if not receipt:
                return False
            body = receipt["body"]
            if (body["tx"], body["status"], body["sequence"], body["timestamp"]) != (
                event["tx"], event["status"], index, event["stamp"]
            ):
                return False
            signed.append(receipt)
        elif receipt is not None:
            return False
    return canonical(signed) == canonical(report["evidence"]["receipts"])


def check(report):
    """Match the displayed actions and dispatch count to the signed chain."""
    proof = report["evidence"]
    receipts = proof["receipts"]
    n = report["dispatches"]
    pack = PACKS[report["scenario"]]
    if report["digest"] != compile_policy(report["policy"]).sha256:
        return False
    dispatched = [r["body"] for r in receipts if r["body"]["status"] == "DISPATCHED"]
    if (type(n) is not int or type(report["provider_records"]) is not int
            or n != report["provider_records"] or len(dispatched) != n):
        return False
    if n or receipts:
        trust = evidence.Trust.parse(canonical(proof["trust"]))
        if not proof["valid"] or not proof["root"] or not evidence.verify_chain(
            receipts, trust, report["tenant"], root=proof["root"], require_confirmed=True
        ):
            return False
    if report["mode"] == "standard":
        if not _standard_matches(report, pack):
            return False
        rows = [(row["resource"], row) for row in report["transactions"]]
    elif report["mode"] == "race":
        rows = list(zip(("A", "B"), report["experiment"]["outcomes"], strict=True))
    elif report["mode"] == "lost-reply":
        rows = [("A", report["experiment"]["lookup"])]
    else:
        return False
    expected = {row["tx"]: digest({"resource": resource, "unit": pack.unit, "amount": pack.amount})
                for resource, row in rows if row["status"] == "CONFIRMED"}
    if len(expected) != n or any(
        expected.get(body["tx"]) != body["arguments_sha256"]
        or body["policy_sha256"] != report["digest"] or body["tool_sha256"] != digest(pack.tool)
        for body in dispatched
    ):
        return False
    if report["mode"] == "standard":
        return n == sum(row["status"] == "CONFIRMED" for _, row in rows)
    exp = report["experiment"]
    if n != 1 or report["exposure"]["used"] != pack.amount:
        return False
    if report["mode"] == "race":
        return (sorted(row["status"] for row in exp["outcomes"]) == ["CONFIRMED", "DENIED"]
                and all(row["reason"] in ("cumulative_limit", "approval_required")
                        for row in exp["outcomes"] if row["status"] == "DENIED"))
    return (
        [r["body"]["status"] for r in receipts] == [
            "DISPATCHED", "UNKNOWN", "RECONCILIATION_REQUIRED", "CONFIRMED"
        ]
        and exp["held_before_retry"] == pack.amount and exp["attempted_close"]["status"] == "BLOCKED"
        and exp["first"]["status"] == exp["retry"]["status"] == "RECONCILIATION_REQUIRED"
        and exp["retry"]["replay"] and exp["first"]["tx"] == exp["retry"]["tx"] == exp["lookup"]["tx"]
        and exp["lookup"]["status"] == "CONFIRMED" and exp["closure"]["status"] == "closed"
    )


def export(report, folder):
    proof = report["evidence"]
    if not proof["receipts"]:
        raise ValueError("no signed provider events to export")
    folder.mkdir(mode=0o700, exist_ok=False)
    for name, value in (("chain", proof["receipts"]), ("trust", proof["trust"]), ("report", report)):
        # Evidence decoding checks canonical bytes, including the absence of a trailing newline.
        with (folder / f"{name}.json").open("xb") as stream:
            stream.write(canonical(value))
    with (folder / "root.txt").open("x", encoding="ascii") as stream:
        stream.write(proof["root"] + "\n")


def summary(report):
    pack, mode = PACKS[report["scenario"]], report["mode"]
    limit = report["policy"]["limit"]

    def fmt(n):
        return amount(n, pack.unit)

    yield f"{pack.title}  |  {report['backend']}  |  synthetic provider"
    yield f"Shared cap  {fmt(limit)} per {pack.scope}"
    if mode == "standard":
        for row in report["transactions"]:
            yield f"{row['resource']:<11} {fmt(row['amount'])}  {row['status']:<10} {row['reason']}".rstrip()
        used = report["transactions"][-1]["used"]
    else:
        exp = report["experiment"]
        used = report["exposure"]["used"]
        if mode == "race":
            for name, row in zip(("A", "B"), exp["outcomes"], strict=True):
                yield f"Worker {name}    {fmt(pack.amount)}  {row['status']:<10} {row['reason']}".rstrip()
        else:
            yield f"Lost reply  {exp['first']['status']}  |  held {fmt(exp['held_before_retry'])}"
            yield f"Close case  {exp['attempted_close']['status']}"
            for key, label in (("first", "Original"), ("retry", "Retry"), ("lookup", "Lookup")):
                row = exp[key]
                tag = "  replay" if row["replay"] else ""
                yield f"{label:<10}  {row['tx'][:12]}  {row['status']}{tag}"
            yield f"After review  {exp['closure']['status']}"
    yield f"Used {fmt(used)}  |  remaining {fmt(limit - used)}  |  provider calls {report['dispatches']}"
    proof = report["evidence"]
    if proof["valid"]:
        yield f"Verified    {len(proof['receipts'])} signed events  |  root {proof['root'][:16]}…"
    else:
        yield "No signed provider events"


def command(args):
    try:
        report = run(args)
        if not check(report):
            print("error: the simulation failed its ledger or signed evidence checks", file=sys.stderr)
            return 1
        if args.export:
            export(report, args.export)
        if args.json:
            print(json.dumps(report, sort_keys=True))
        else:
            print("\n".join(summary(report)))
            if args.export:
                print(f"Exported    {args.export}  |  chain.json, trust.json, root.txt, report.json")
        return 0
    except ImportError:
        extras = ("sign", "postgres") if args.postgres else ("sign",)
        print(f"error: this simulation needs an optional extra: {install_hint(*extras)}", file=sys.stderr)
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, signing.SigningError, RecursionError) as err:
        print(f"error: {err}", file=sys.stderr)
    return 2
