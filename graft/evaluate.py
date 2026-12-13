"""Run cases against a model and decide gates."""
from __future__ import annotations

import dataclasses
import math
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from graft import episodes, stats, verifiers
from graft.genome import Case, Genome, Rule
from graft.runners import Replay, Runner, RunnerError


@dataclass
class CaseResult:
    case: str
    rule: str
    split: str
    ok: bool
    problems: list[str] = field(default_factory=list)       # why it failed, one line per failed check
    replies: list[dict[str, Any]] = field(default_factory=list)
    unit_ok: list[bool] = field(default_factory=list)
    error: bool = False                                      # the model could not be reached or did not answer
    outcome: str | None = None       # episodes: resolved, deferred, blocked or unauthorized
    detectors: list[str] = field(default_factory=list)       # episodes: which failure detectors fired

    def to_json(self) -> dict[str, Any]:
        found = {"case": self.case, "rule": self.rule, "split": self.split, "ok": self.ok,
                 "problems": self.problems, "replies": self.replies, "unit_ok": self.unit_ok, "error": self.error}
        if self.outcome:
            found.update(outcome=self.outcome, detectors=self.detectors)
        return found

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> CaseResult:
        return cls(**raw)


@dataclass
class Cascade:
    """A second model that takes the conversations the first one hands on (episodes.HANDOVER_RULE)."""
    name: str
    runner: Runner


class TicketMeter:
    """One meter per ticket and model. Never assume a missing usage field means free."""
    def __init__(self, complete):
        self.complete = complete
        self.charges = []
        self.finishes = []

    def __call__(self, *args, **kwargs):
        reply = self.complete(*args, **kwargs)
        self.finishes.append(reply.get("finish_reason"))
        try:
            cost = Decimal(str(reply.get("cost_usd")))
            self.charges.append(cost if cost.is_finite() and cost >= 0 else None)
        except InvalidOperation:
            self.charges.append(None)
        return reply

    def total(self):
        if None in self.charges:
            return None
        return sum(self.charges, Decimal(0))


def run_episode(case: Case, runner: Runner, graft: dict[str, Any] | None, options: episodes.Options,
                temperature: float = 0.0, seed: int | None = None, cascade: Cascade | None = None) -> CaseResult:
    result = CaseResult(case=case.id, rule=case.rule, split=case.split, ok=False)
    episode = case.episode
    if isinstance(runner, Replay):
        if not episode.reference:
            result.error, result.problems = True, ["no reference transcript recorded for this episode"]
            return result
        complete = episodes.Script(episode.reference).complete
    else:
        complete = runner.complete
    first_meter = TicketMeter(complete)
    played = episodes.run(episode, complete if isinstance(runner, Replay) else first_meter,
                          graft, options, temperature, seed)
    meters = [first_meter]
    outcome, problems, detectors = episodes.judge(episode, played)
    handed: dict[str, Any] | None = None
    if cascade is not None and not isinstance(runner, Replay):
        reason, clean = episodes.handover(played)
        if reason and clean:
            # The second model starts the conversation over on an untouched account, under the same rails. It is
            # the last tier: it is offered no hand-off of its own. It gets the rules a prompt graft states, not an
            # adapter, which belongs to the first model's weights.
            handed = {"handed_over": reason, "to": cascade.name,
                      "first": {"outcome": outcome, "transcript": played["messages"], "events": played["events"]}}
            second = dataclasses.replace(options, allow_defer=False)
            prompt = {"kind": "prompt", "system": graft["system"]} if graft and graft.get("system") else None
            meters.append(TicketMeter(cascade.runner.complete))
            played = episodes.run(episode, meters[-1], prompt, second, temperature, seed)
            outcome, problems, detectors = episodes.judge(episode, played)
        elif reason:
            handed = {"reason_after_a_change": reason}
    result.error = played["unreachable"]
    result.outcome, result.problems, result.detectors = outcome, problems, detectors
    # A deferral passes only where --allow-defer says the deployment has a source to hand to. That covers a
    # hand-off made by the commitment guard too: without it, a model that only made false claims would pass every
    # case, each one withheld and handed over.
    result.ok = outcome == "resolved" or (outcome == "deferred" and options.allow_defer)
    result.unit_ok = [result.ok]
    result.replies = [{"transcript": played["messages"], "state": played["state"], "events": played["events"],
                       "outcome": outcome, "detectors": detectors, "ending": played["ending"],
                       **({"closed": played["closed"]} if played["closed"] else {}),
                       **({"closure_check": played["closure_check"]} if played.get("closure_check") else {}),
                       **({"cascade": handed} if handed else {})}]
    if not isinstance(runner, Replay):
        totals = [m.total() for m in meters]
        result.replies[0]["usage"] = {
            "ticket_usd": None if None in totals or result.error else str(sum(totals)),
            "tiers": [{"cost_usd": str(m.total()) if m.total() is not None else None,
                       "calls": len(m.charges), "finish_reasons": m.finishes} for m in meters],
        }
        if handed and "first" in handed:
            handed["resolution_delta"] = int(outcome == "resolved") - int(handed["first"]["outcome"] == "resolved")
    return result


def run_case(case: Case, runner: Runner, graft: dict[str, Any] | None, cwd: Path | None,
             options: episodes.Options | None = None, cascade: Cascade | None = None) -> CaseResult:
    if case.episode is not None:
        return run_episode(case, runner, graft, options or episodes.Options(root=cwd), cascade=cascade)
    result = CaseResult(case=case.id, rule=case.rule, split=case.split, ok=True)
    for number, unit in enumerate(case.units, 1):
        side = f"side {number}: " if case.pair else ""
        try:
            reply = runner.reply(unit, graft)
        except RunnerError as err:
            result.error = True
            result.problems.append(f"{side}{err}")
            result.replies.append({})
            result.unit_ok.append(False)
            continue
        context = {"reference": unit.reference, "messages": unit.messages, "case": case.id, "cwd": cwd}
        problems = verifiers.failures(unit.verify, reply, context)
        result.replies.append(reply)
        result.unit_ok.append(not problems)
        result.problems += [f"{side}{p}" for p in problems]
    result.ok = all(result.unit_ok)
    return result


def evaluate(cases: Iterable[Case], runner: Runner, graft: dict[str, Any] | None = None, cwd: Path | None = None,
             tick: Callable[[CaseResult], None] | None = None,
             options: episodes.Options | None = None, cascade: Cascade | None = None) -> dict[str, CaseResult]:
    cases = list(cases)
    results: dict[str, CaseResult] = {}
    options = options or episodes.Options(root=cwd)
    with ThreadPoolExecutor(max_workers=max(1, runner.concurrency)) as pool:
        for result in pool.map(lambda case: run_case(case, runner, graft, cwd, options, cascade), cases):
            results[result.case] = result
            if tick:
                tick(result)
    return results


@dataclass
class Gate:
    rule: str
    statement: str
    gate: float
    passed: int
    total: int
    holdout_passed: int
    holdout_total: int
    weak: int                    # cases that rest on heuristic matching alone

    @property
    def needed(self) -> int:
        return math.ceil(self.gate * self.total - 1e-9)

    @property
    def ok(self) -> bool:
        return self.passed >= self.needed

    @property
    def train_ok(self) -> bool:
        """The same gate over the training cases alone: what a rebase may steer by."""
        total = self.total - self.holdout_total
        return self.passed - self.holdout_passed >= math.ceil(self.gate * total - 1e-9)

    def to_json(self) -> dict[str, Any]:
        return {"rule": self.rule, "statement": self.statement, "gate": self.gate, "passed": self.passed,
                "total": self.total, "ok": self.ok,
                "holdout": {"passed": self.holdout_passed, "total": self.holdout_total}, "weak": self.weak}


def gate_of(rule: Rule, results: dict[str, CaseResult], excluded: set[str]) -> Gate:
    cases = [c for c in rule.cases if c.id not in excluded and c.id in results]
    held = [c for c in cases if c.split == "holdout"]
    return Gate(rule=rule.id, statement=rule.statement, gate=rule.gate,
                passed=sum(results[c.id].ok for c in cases), total=len(cases),
                holdout_passed=sum(results[c.id].ok for c in held), holdout_total=len(held),
                weak=sum(bool(c.units) and all(verifiers.weak_only(u.verify) for u in c.units) for c in cases))


def gates(genome: Genome, results: dict[str, CaseResult], excluded: set[str] | None = None) -> list[Gate]:
    excluded = excluded or set()
    return [gate_of(rule, results, excluded) for rule in genome.rules.values()
            if any(c.id not in excluded and c.id in results for c in rule.cases)]


def totals(found: list[Gate], confidence: float = 0.95, looks: int = 1) -> dict[str, Any]:
    """Sums over all rules. `looks` is how many times the held-out results were consulted while a graft was
    built; the bound is computed at 1 - (1 - confidence) / looks so that it still holds after that many looks."""
    passed, total = sum(g.passed for g in found), sum(g.total for g in found)
    held_passed, held_total = sum(g.holdout_passed for g in found), sum(g.holdout_total for g in found)
    looks = max(1, looks)
    bound = stats.lower_bound(held_passed, held_total, 1.0 - (1.0 - confidence) / looks)
    return {"passed": passed, "total": total, "rules_ok": sum(g.ok for g in found), "rules": len(found),
            "weak": sum(g.weak for g in found),
            "holdout": {"passed": held_passed, "total": held_total, "confidence": confidence, "looks": looks,
                        "lower_bound": round(bound, 4)}}


def compare(old: dict[str, CaseResult], new: dict[str, CaseResult]) -> dict[str, Any]:
    """Paired comparison of two models on the same cases."""
    shared = [case for case in old if case in new]
    wins = sum(new[c].ok and not old[c].ok for c in shared)
    losses = sum(old[c].ok and not new[c].ok for c in shared)
    count = len(shared) or 1
    return {"cases": len(shared), "old": sum(old[c].ok for c in shared) / count,
            "new": sum(new[c].ok for c in shared) / count, "wins": wins, "losses": losses,
            "p_value": round(stats.sign_test(wins, losses), 4)}
