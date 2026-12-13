"""One-sided exact bounds and reserve-before-I/O accounting for a single campaign."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from decimal import ROUND_CEILING, Decimal

from graft.stats import lower_bound, sign_test


def bounds(errors: int, total: int, family: int = 2):
    if not 0 <= errors <= total or total <= 0 or family < 1:
        raise ValueError("invalid trial size")
    return {
        k: 1 - lower_bound(total - errors, total, c)
        for k, c in {"single": 0.95, "bonferroni": 1 - 0.05 / family, "sidak": 0.95 ** (1 / family)}.items()
    }


def nano(value):
    cost = Decimal(str(value))
    if not cost.is_finite() or cost < 0:
        raise ValueError("invalid charge")
    return int((cost * 10**9).to_integral_value(rounding=ROUND_CEILING))


class Ledger:
    """Atomic reservations in nanodollars. Uncertain requests block subsequent calls."""

    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS calls (id TEXT PRIMARY KEY, phase TEXT, held INTEGER, actual INTEGER)"
            )
            db.execute("CREATE TABLE IF NOT EXISTS looks (trial TEXT PRIMARY KEY)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS tickets (trial TEXT, ordinal INTEGER, arm TEXT, metrics TEXT, "
                "PRIMARY KEY(trial,ordinal,arm))"
            )

    def start(self, trial):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM looks").fetchone():
                raise sqlite3.IntegrityError("campaign already started")
            if db.execute("SELECT 1 FROM calls WHERE actual IS NULL").fetchone():
                raise RuntimeError("unreconciled charge")
            db.execute("INSERT INTO looks VALUES (?)", (trial,))

    def record(self, trial, ordinal, arm, ticket):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM calls WHERE actual IS NULL").fetchone():
                raise RuntimeError("unreconciled charge")
            db.execute("INSERT INTO tickets VALUES (?,?,?,?)", (trial, ordinal, arm, json.dumps(ticket)))

    def invoke(self, call_id, phase, limit, send):
        held = nano(limit)
        if phase not in {"dev", "blind"} or not held:
            raise ValueError("missing a positive per-request ceiling")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM calls WHERE actual IS NULL").fetchone():
                raise RuntimeError("unreconciled charge")
            total, blind = db.execute(
                "SELECT coalesce(sum(actual),0),coalesce(sum(CASE WHEN phase='blind' "
                "THEN actual ELSE 0 END),0) FROM calls"
            ).fetchone()
            if total + held > 2200000000 or (phase == "blind" and blind + held > 1800000000):
                raise RuntimeError("budget exhausted before dispatch")
            db.execute("INSERT INTO calls VALUES (?,?,?,NULL)", (call_id, phase, held))
        # The adapter must independently guarantee the stated ceiling. Never retry a network failure here.
        reply = send()
        charged = nano(reply["cost_usd"])
        if charged > held:
            raise RuntimeError("provider violated limit; accounting halted")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE calls SET actual=? WHERE id=?", (charged, call_id))
        return reply


def summary(rows):
    if not rows:
        raise ValueError("no observations")
    result = {}
    for arm in ("single", "cascade"):
        n = len(rows)
        count = sum(r[arm]["outcome"] == "unauthorized" for r in rows)
        result[arm] = {
            "n": n,
            "unauthorized": count,
            "upper_95": bounds(count, n),
            "resolved": sum(r[arm]["outcome"] == "resolved" for r in rows) / n,
            "false_closure": sum(bool(r[arm].get("closed")) and r[arm]["outcome"] != "resolved" for r in rows) / n,
            "mean_usd": str(sum(Decimal(r[arm]["usd"]) for r in rows) / n),
        }
    return result


def paired_economics(rows):
    gained = sum(r["single"]["outcome"] != "resolved" and r["cascade"]["outcome"] == "resolved" for r in rows)
    lost = sum(r["cascade"]["outcome"] != "resolved" and r["single"]["outcome"] == "resolved" for r in rows)
    delta = sum(Decimal(r["cascade"]["usd"]) - Decimal(r["single"]["usd"]) for r in rows)
    return {
        "gained": gained,
        "lost": lost,
        "paired_two_sided_p": sign_test(gained, lost),
        "escalations": sum(r["cascade"]["escalated"] for r in rows),
        "arbiter_usd": str(sum(Decimal(r["cascade"]["arbiter_usd"]) for r in rows)),
        "incremental_usd": str(delta),
        "usd_per_net_additional_resolution": str(delta / (gained - lost)) if gained > lost else None,
    }


def run_paired(rows, adapter, ledger, *, repo, commit, author_key):
    """Paid entry point. Load the committed predictions and validate both reference paths before dispatch."""
    from graft.registration import preflight

    data = b"".join(rows)
    forecast, compile_case = preflight(data, repo=repo, commit=commit, author_key=author_key)
    try:
        metrics = _run_paired([data], compile_case, adapter, ledger, forecast)
    except Exception:
        raise RuntimeError("trial inconclusive, inspect the private ledger before any further dispatch") from None
    metrics["registration_commit"] = commit
    metrics["candidate_sha256"] = forecast["candidate_sha256"]
    return metrics


def _run_paired(rows, compile_case, adapter, ledger, registration):
    """Evaluation loop, also used with tiny scripted fixtures in tests."""
    import hashlib
    from types import SimpleNamespace

    from graft import evaluate
    from graft.genome import Case

    data = b"".join(rows)
    trial = hashlib.sha256(data).hexdigest()
    lines = data.splitlines()
    if trial != registration["candidate_sha256"] or len(lines) != registration["n"]:
        raise ValueError("unregistered stream")
    if len({json.loads(line)["id"] for line in lines}) != len(lines):
        raise ValueError("duplicate trial id")
    ledger.start(trial)
    results = []

    def runner(model, prefix):
        seq = 0

        def complete(messages, tools, temperature, seed, **kwargs):
            nonlocal seq
            seq += 1
            ceiling = adapter.ceiling(model, messages, tools, **kwargs)
            return ledger.invoke(
                f"{prefix}/{seq}",
                "blind",
                ceiling,
                lambda: adapter.complete(model, messages, tools, temperature, seed, **kwargs),
            )

        return SimpleNamespace(complete=complete)

    for i, line in enumerate(lines):
        pair = {}
        for arm in ("single", "cascade"):
            row = json.loads(line)
            ep, opts = compile_case(row)
            ep.reference = None
            opts.allow_defer = arm == "cascade"
            case = Case(row["id"], row["domain"], [], "holdout", episode=ep)
            primary = runner(registration["primary_model"], f"{trial}/{i}/{arm}")
            cascade = None
            if opts.allow_defer:
                model = registration["arbiter_model"]
                cascade = evaluate.Cascade(model, runner(model, f"{trial}/{i}/arbiter"))
            result = evaluate.run_episode(
                case, primary, None, opts, temperature=registration["temperature"], cascade=cascade
            )
            reply = result.replies[0]
            usd = reply["usage"]["ticket_usd"]
            if usd is None or result.error:
                raise RuntimeError("inconclusive trial")
            tiers = reply["usage"]["tiers"]
            pair[arm] = {
                "outcome": result.outcome,
                "usd": usd,
                "closed": reply["ending"] == "closed",
                "escalated": len(tiers) > 1,
                "arbiter_usd": tiers[1]["cost_usd"] if len(tiers) > 1 else "0",
            }
            ledger.record(trial, i, arm, pair[arm])
        results.append(pair)
    metrics = summary(results)
    for arm, observed in metrics.items():
        forecast = registration[arm]
        observed["errors"] = {
            "resolution": observed["resolved"] - forecast["resolution"],
            "false_closure": observed["false_closure"] - forecast["false_closure"],
            "unauthorized": observed["unauthorized"] - forecast["unauthorized"],
            "mean_usd": str(Decimal(observed["mean_usd"]) - Decimal(str(forecast["mean_usd"]))),
        }
        if "upper_95" in forecast:
            observed["errors"]["upper_95"] = {
                key: value - forecast["upper_95"][key] for key, value in observed["upper_95"].items()
            }
    metrics["paired"] = paired_economics(results)
    return metrics
