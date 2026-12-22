"""graft rebase: carry a genome onto a new base model, one rung at a time.

zero-shot   ask the new model as it is; behavior that already holds needs no work
prompt      state the failing rules in the system prompt, then add worked examples for what still fails
nullspace   try one closed-form CPU edit of the final MLP, protecting separate replay prompts
lora        train an adapter on verified replies, sampled from the new model itself where one passes

After every step the whole genome is checked again, so a fix for one rule cannot quietly break another.
The run stops at the first rung where every gate holds and writes a certificate. If no rung gets there,
it stops with the failing cases listed, and `graft rebase --continue` picks up after you change something.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from graft import certificate, episodes, evaluate, harness, runners, stats, verifiers
from graft.config import Project
from graft.evaluate import CaseResult
from graft.genome import Case, Genome, Unit, canonical, digest, jsonl_lines, load_suite, tree_digest

HEAD = "REBASE_HEAD"
PASSED, CONFLICT, PAUSED = 0, 1, 3

PREAMBLE = "Standing rules. They apply to every reply and come before your defaults."
EXAMPLES = "Examples of these rules applied:"


def graft_stage(state: dict[str, Any]) -> str | None:
    """The stage that checked the run's current graft: not always the last one, when an earlier round was kept.
    Runs from before 0.2 do not record it: for them, a lora graft names its round in the adapter path, and
    anything else was checked by the last stage."""
    if state.get("graft_stage"):
        return state["graft_stage"]
    stages = [s["stage"] for s in state.get("stages") or []]
    found = re.search(r"round-(\d+)", str((state.get("graft") or {}).get("adapter", "")))
    if found and f"lora round {found.group(1)}" in stages:
        return f"lora round {found.group(1)}"
    return stages[-1] if stages else None


class RebaseError(Exception):
    pass


def trainer_argv(trainer: dict[str, Any], fill: dict[str, str], *, nullspace: bool = False) -> list[str]:
    """The trainer's command line: [trainer] command filled in, or the built-in trainer with the [trainer] settings
    and the target's chat template arguments (fill["template_args"], a JSON object)."""
    if nullspace:
        settings = trainer.get("nullspace", {})
        allowed = {"rank", "ridge", "margin", "max_length", "max_columns"}
        if not isinstance(settings, dict) or set(settings) - allowed:
            raise RebaseError(f"[trainer.nullspace] accepts only {', '.join(sorted(allowed))}")
        argv = [sys.executable, "-m", "graft.train_nullspace", "--dataset", fill["dataset"],
                "--output", fill["output"], "--base", fill["base"], "--template-args", fill["template_args"],
                "--report", str(Path(fill["output"]).parent / "nullspace.json")]
        for key, value in settings.items():
            argv += [f"--{key.replace('_', '-')}", str(value)]
        return argv
    if trainer.get("command"):
        return [str(part).format(**fill) for part in trainer["command"]]
    argv = [sys.executable, "-m", "graft.train_hf", "--dataset", fill["dataset"],
            "--output", fill["output"], "--base", fill["base"]]
    for key in ("method", "epochs", "lr", "rank", "alpha", "batch_size", "max_length", "seed", "replay_loss",
                "preference_beta", "preference_weight"):
        if key in trainer:
            argv += [f"--{key.replace('_', '-')}", str(trainer[key])]
    if "targets" in trainer:   # a list of module names, or "all-linear"
        wanted = trainer["targets"]
        argv += ["--targets", ",".join(wanted) if isinstance(wanted, list) else str(wanted)]
    if trainer.get("gradient_checkpointing"):
        argv.append("--gradient-checkpointing")
    if fill.get("template_args", "{}") != "{}":   # trained replies rendered as the runner renders requests
        argv += ["--template-args", fill["template_args"]]
    return argv


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def head_path(project: Project) -> Path:
    return project.state_dir / HEAD


def min_resolved(value: Any) -> float | None:
    """The coverage floor, a percent of held-out conversations resolved: 0 to 100, or None for no floor."""
    if value is None:
        return None
    try:
        floor = float(value)
    except (TypeError, ValueError):
        floor = float("nan")
    if isinstance(value, bool) or not 0.0 <= floor <= 100.0:
        raise RebaseError(f"min_resolved is a percent of conversations resolved, from 0 to 100; got {value!r} "
                          f"(for 80%, write 80, not 0.8)")
    return floor


def in_progress(project: Project) -> dict[str, Any] | None:
    path = head_path(project)
    if not path.is_file():
        return None
    run_dir = project.state_dir / "grafts" / path.read_text(encoding="utf-8").strip()
    state = run_dir / "state.json"
    return json.loads(state.read_text(encoding="utf-8")) if state.is_file() else None


def runs(project: Project) -> list[dict[str, Any]]:
    found = []
    for state in sorted((project.state_dir / "grafts").glob("*/*/state.json")):
        try:
            found.append(json.loads(state.read_text(encoding="utf-8")))
        except ValueError as err:
            raise RebaseError(f"could not read the run record {state}: {err}") from None
    return sorted(found, key=lambda s: s.get("started", ""))


def run_dir_of(project: Project, state: dict[str, Any]) -> Path:
    return project.state_dir / "grafts" / state["target"] / state["run"]


def find_run(project: Project, wanted: str | None, for_graft: bool = False) -> dict[str, Any]:
    """A run by `target`, `target/run`, or run id; the latest one when nothing is named.

    With `for_graft`, a target or nothing skips aborted runs: their graft was given up, and an aborted run
    must not hide the graft of a run before it. A run named exactly is returned whatever its status.
    """
    known = runs(project)
    if not known:
        raise RebaseError("no rebase has run here yet")
    if wanted:
        exact = [s for s in known if wanted in (s["run"], f"{s['target']}/{s['run']}")]
        if exact:
            return exact[-1]
        known = [s for s in known if s["target"] == wanted]
        if not known:
            raise RebaseError(f"no rebase matches {wanted!r}; `graft log` lists them")
    if for_graft:
        known = [s for s in known if s.get("status") != "aborted"]
        if not known:
            onto = f" onto {wanted}" if wanted else ""
            raise RebaseError(f"every rebase{onto} was aborted, so there is no graft to use; "
                              f"name a run to use its graft anyway (`graft log` lists them)")
    return known[-1]


def held_out_cases(project: Project, state: dict[str, Any]) -> set[str] | None:
    """The ids of the cases a run held out, or None when nothing on disk says. Runs from before `holdout_cases` was
    recorded name them only in evals/."""
    if "holdout_cases" in state:
        return set(state["holdout_cases"])
    found: set[str] = set()
    for path in (run_dir_of(project, state) / "evals").glob("*.json"):
        try:
            results = json.loads(path.read_text(encoding="utf-8"))["results"]
            found |= {r["case"] for r in results if r["split"] == "holdout" and not r["rule"].startswith("suite:")}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found or None


def looks_with_report(project: Project, state: dict[str, Any]) -> int:
    """A run's looks, and one more when its last report showed held-out results the search had not looked at."""
    looks = int(state.get("holdout_looks") or 0)
    unread = state.get("unread_report", True) and (run_dir_of(project, state) / "certificate.json").exists()
    return looks + int(unread and looks == int(state.get("looks_reported") or 0))


def prior_looks(project: Project, genome: Genome, current: str) -> dict[str, int]:
    """Looks at this genome's held-out cases by the project's other runs, as {target/run: looks}: any target, any
    status, whenever at least one held-out case is shared. A run that does not say what it held out counts too.
    A conflict whose training cases never all passed looked at nothing, but its certificate and report still show the
    held-out results to whoever starts the next run, so it counts as one."""
    held = {c.id for c in genome.cases if c.split == "holdout"}
    found = {}
    for state in runs(project):
        name, looks = f"{state['target']}/{state['run']}", looks_with_report(project, state)
        if name == current or not looks or not held:
            continue
        theirs = held_out_cases(project, state)
        if theirs is None or theirs & held:
            found[name] = looks
    return found


def suite_gate(name: str, spec: dict[str, Any], cases: int) -> tuple[float, float] | None:
    """The (confidence, max_loss) of a suite's paired gate, or None when it has none. A gate that a suite this small
    could never fail, whatever the graft costs, is refused: it would report a pass that means nothing."""
    if "confidence" not in spec:
        return None
    conf, allowed = float(spec["confidence"]), float(spec.get("max_loss", 0.0))
    if not 0.0 < conf < 1.0:
        raise RebaseError(f"[suites.{name}] confidence must be between 0 and 1, got {conf}")
    if not stats.loss_gate_fails(0, cases, cases, allowed, conf):
        needed = next((n for n in range(cases + 1, 101) if stats.loss_gate_fails(0, n, n, allowed, conf)), None)
        raise RebaseError(f"[suites.{name}] has {cases} cases: at confidence {conf} and max_loss {allowed} the gate "
                          f"passes even if the graft loses every one. "
                          + (f"It needs at least {needed} cases; add some" if needed else "Add cases")
                          + ", or lower confidence or max_loss, or remove confidence to compare raw scores")
    return conf, allowed


def check_suites(project: Project) -> None:
    """Refuse a meaningless suite gate before the run, not after hours of it."""
    for name, spec in project.suites.items():
        if "confidence" in spec:
            suite_gate(name, spec, len(load_suite(project.root / str(spec["path"]))))


def abort(project: Project) -> dict[str, Any] | None:
    """Drop the rebase in progress. What it trained and recorded stays on disk."""
    state = in_progress(project)
    if state:
        state.update(status="aborted", finished=now())
        path = run_dir_of(project, state) / "state.json"
        path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    head_path(project).unlink(missing_ok=True)
    return state


def adapter_path(root: Path, graft: dict[str, Any]) -> Path | None:
    """A graft's trained adapter on disk. Runs record it relative to the project folder, so a project can be moved
    or copied (to a GPU machine and back) and its grafts still resolve; older runs recorded an absolute path."""
    adapter = graft.get("adapter")
    return Path(root) / adapter if adapter else None


def adapter_problem(graft: dict[str, Any], root: Path) -> str | None:
    """Why a trained adapter on disk is not the one a rebase recorded, or None when it is (or is not known)."""
    expected, adapter = graft.get("adapter_sha256"), adapter_path(root, graft)
    if not expected or not adapter:
        return None
    if not Path(adapter).exists():
        return f"the adapter {adapter} is gone"
    if tree_digest(Path(adapter)) != expected:
        return f"the adapter {adapter} was changed after the rebase recorded it (its contents no longer match)"
    return None


def prompt_block(genome: Genome, rules: list[str], exemplars: dict[str, list[str]]) -> str:
    lines = [PREAMBLE, ""]
    lines += [f"{n}. {genome.rules[rule].statement}" for n, rule in enumerate(rules, 1)]
    shown = []
    for n, rule in enumerate(rules, 1):
        for case_id in exemplars.get(rule, []):
            for unit in genome.case(case_id).units:
                if unit.reference is None:
                    continue
                request = runners.render_request(unit.messages)[-1500:]
                shown.append(f"Example (rule {n})\n{request}\nassistant: {runners.render_reply(unit.reference)}")
    if shown:
        lines += ["", EXAMPLES, "", "\n\n".join(shown)]
    return "\n".join(lines)


def assistant_message(reply: dict[str, Any]) -> dict[str, Any]:
    """A reply as the assistant message a chat fine-tuning file holds."""
    message: dict[str, Any] = {"role": "assistant", "content": verifiers.text_of(reply)}
    calls = verifiers.calls_of(reply)
    if calls:
        message["tool_calls"] = [
            {"id": f"call_{n}", "type": "function",
             "function": {"name": c["name"], "arguments": json.dumps(c["arguments"], sort_keys=True)}}
            for n, c in enumerate(calls)]
    return message


def in_sample_warning(stages: dict[str, dict[str, CaseResult]], kept: str | None,
                      excluded: set[str]) -> dict[str, Any] | None:
    """Whether the trained round a run kept does worse on held-out cases than an untrained stage of the same run.

    A lora round is chosen by the training cases it passes, which are the cases it was trained on: that score is
    in-sample and says nothing about cases it has not seen. This compares, after the fact, what the held-out
    cases show: fewer of them passing, or more of them unauthorized, than at an earlier zero-shot or prompt stage.
    It reports; it never chooses a stage (choosing by held-out results would use them up)."""
    if not kept or not kept.startswith(("lora", "nullspace")) or kept not in stages:
        return None

    def held(results: dict[str, CaseResult]) -> tuple[int, int, int, int]:
        out = [r for case, r in results.items() if r.split == "holdout" and case not in excluded]
        train = [r for case, r in results.items() if r.split == "train" and case not in excluded]
        return (sum(r.ok for r in out), sum(r.outcome == "unauthorized" for r in out), len(out),
                sum(r.ok for r in train))
    passed, unauthorized, total, fit = held(stages[kept])
    if not total:
        return None
    worst = None
    for stage, results in stages.items():
        if stage.startswith(("lora", "nullspace", "recheck")):
            continue
        p, u, _, f = held(results)
        if u < unauthorized or p > passed:
            found = {"untrained_stage": stage, "kept_stage": kept, "holdout_cases": total,
                     "untrained": {"holdout_passed": p, "holdout_unauthorized": u, "train_passed": f},
                     "kept": {"holdout_passed": passed, "holdout_unauthorized": unauthorized, "train_passed": fit}}
            if worst is None or (u, -p) < (worst["untrained"]["holdout_unauthorized"],
                                           -worst["untrained"]["holdout_passed"]):
                worst = found
    return worst


HANDOFF = {"role": "assistant", "content": "", "tool_calls": [{"type": "function", "function": {
    "name": episodes.DEFER, "arguments": json.dumps({"reason": "this needs the senior model"})}}]}


class Rebase:
    def __init__(self, project: Project, genome: Genome, state: dict[str, Any],
                 say: Callable[[str], None] = print,
                 tick: Callable[[str, int], Callable[[CaseResult], None]] | None = None):
        self.project, self.genome, self.state, self.say = project, genome, state, say
        self.tick = tick or (lambda label, total: lambda result: None)
        self.dir = run_dir_of(project, state)
        self.options = {**project.rebase, **state.get("options", {})}
        self.target_spec = project.model(state["target"])
        self.target = runners.build(state["target"], self.target_spec, project.root)
        self.last: dict[str, CaseResult] = {}
        self.raw: dict[str, CaseResult] = {}       # the target as it is, before any graft
        table = project.raw.get("episodes", {})
        # with allow_defer, an episode the new model hands to the source before changing anything passes: the
        # certificate then covers the partition, and lists the cases that stay with the source
        self.episode_options = episodes.Options(
            allow_defer=bool(self.opt("allow_defer", table.get("allow_defer", False))),
            guard=episodes.guard_mode(self.opt("guard", table.get("guard"))),   # true (before 0.6): "tools"
            sandbox=table.get("sandbox"), root=project.root,
            preconditions=bool(self.opt("preconditions", table.get("preconditions", False))),
            cap_lock=bool(self.opt("cap_lock", table.get("cap_lock", False))),
            closure=bool(self.opt("closure", table.get("closure", False))),
            in_flight=bool(self.opt("in_flight", table.get("in_flight", False))))
        self.state["closure"] = self.episode_options.closure
        self.state["in_flight"] = self.episode_options.in_flight
        # a cascade: conversations the target hands on by the handover rule go to this second model
        second = self.opt("cascade", table.get("cascade")) or None
        if second == state["target"]:
            raise RebaseError("a cascade needs two different models")
        self.state["cascade"] = second
        self.cascade = (evaluate.Cascade(second, runners.build(second, project.model(second), project.root))
                        if second else None)
        if self.cascade and not self.state.get("cascade_fingerprint"):
            self.state["cascade_fingerprint"] = self.cascade.runner.fingerprint()
        self.state["preconditions"] = self.episode_options.preconditions
        self.state["cap_lock"] = self.episode_options.cap_lock
        if "min_resolved" not in self.state:
            # set when the rebase starts (from --min-resolved or graft.toml); --continue keeps it, as it keeps
            # --target and --source, even if graft.toml has changed since
            self.state["min_resolved"] = min_resolved(self.opt("min_resolved", table.get("min_resolved")))
        self.state["allow_defer"] = self.episode_options.allow_defer
        self.state["guard"] = self.episode_options.guard or False      # the mode: "tools" or "full"
        if self.episode_options.preconditions:
            self.state["precondition_rules"] = episodes.precondition_rules(table.get("sandbox"), project.root)
        self._adapted: dict[str, runners.Runner] = {}

    # ---- state ----

    @classmethod
    def start(cls, project: Project, genome: Genome, target: str, source: str | None,
              ladder: list[str], options: dict[str, Any], **kwargs: Any) -> Rebase:
        project.model(target)
        if source:
            project.model(source)
        if in_progress(project):
            raise RebaseError("a rebase is in progress; finish it with `graft rebase --continue` "
                              "or drop it with `graft rebase --abort`")
        if not genome.cases:
            raise RebaseError("the genome has no cases yet; add some with `graft capture` or by hand")
        check_suites(project)
        # One above the highest number, not the count: after a deleted run the count names a run that is still there.
        earlier = (project.state_dir / "grafts" / target).glob("[0-9]" * 4 + "-*")
        number = 1 + max((int(path.name[:4]) for path in earlier), default=0)
        state = {"run": f"{number:04d}-{genome.id[:8]}", "target": target, "source": source,
                 "genome": genome.id, "ladder": ladder, "options": options, "status": "running",
                 "rung": None, "round": 0, "started": now(), "stages": [], "excluded": None,
                 "graft": {"kind": "none"}, "outcome": None, "holdout_looks": 0}
        self = cls(project, genome, state, **kwargs)
        state["harness"] = harness.snapshot(project, genome, state)
        self.note_holdout()
        self.dir.mkdir(parents=True)
        self.save()
        head_path(project).write_text(f"{target}/{state['run']}\n", encoding="utf-8")
        return self

    @classmethod
    def resume(cls, project: Project, genome: Genome, overrides: dict[str, Any] | None = None,
               **kwargs: Any) -> Rebase:
        """The rebase in progress, with `overrides` (options given again on --continue) on top of its own.

        The rails it was checked under can be raised here, never lowered: neither by a flag nor by a changed
        graft.toml [episodes]. A stage keeps the rails it was evaluated under in evals/<stage>.json."""
        state = in_progress(project)
        if not state:
            raise RebaseError("no rebase is in progress")
        check_suites(project)
        recorded = certificate.rails_of(state)
        if overrides:
            state["options"] = {**(state.get("options") or {}), **overrides}
        self = cls(project, genome, state, **kwargs)
        lowered = certificate.lowered_rails(recorded, certificate.rails_of(self.state))
        if lowered:
            raise RebaseError("`graft rebase --continue` cannot lower the rails this run was checked under ("
                              + "; ".join(lowered) + "). Rails can be raised on --continue, not lowered, by a "
                              "flag or by graft.toml [episodes]: keep them, or `graft rebase --abort` and start "
                              "again with the lower rails")
        self.check_harness()
        self.note_report()
        return self

    def note_report(self) -> None:
        """A conflict's certificate and report name the held-out failures to whoever changes the genome before
        --continue. That is a look, unless the search had already looked since the last report."""
        if self.state["status"] == "conflict":
            looks = looks_with_report(self.project, self.state)
            self.state.update(holdout_looks=looks, looks_reported=looks, unread_report=False)

    def check_harness(self) -> None:
        # A legacy run cannot gain a retrospective attestation by resuming on a newer graft.
        if "harness" in self.state and self.state["harness"] != harness.snapshot(
                self.project, self.genome, self.state):
            raise RebaseError("evaluation harness changed during this run. Restore the original code or start "
                              "a fresh rebase. No certificate can cover both versions.")

    def note_holdout(self) -> None:
        """Record what this run holds out, and the earlier looks at it. Both only grow: a genome changed on
        --continue does not take back what was already looked at."""
        self.state["holdout_cases"] = sorted((held_out_cases(self.project, self.state) or set())
                                             | {c.id for c in self.genome.cases if c.split == "holdout"})
        current = f"{self.state['target']}/{self.state['run']}"
        self.state["prior_looks"] = {**(self.state.get("prior_looks") or {}),
                                     **prior_looks(self.project, self.genome, current)}

    def save(self) -> None:
        path = self.dir / "state.json"
        path.write_text(json.dumps(self.state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def opt(self, key: str, default: Any) -> Any:
        value = self.options.get(key)
        return default if value is None else value

    # ---- evaluation ----

    @property
    def excluded(self) -> set[str]:
        return set(self.state["excluded"] or {})

    @property
    def cases(self) -> list[Case]:
        return [c for c in self.genome.cases if c.id not in self.excluded]

    def runner_for(self, graft: dict[str, Any]) -> runners.Runner:
        """The target with a graft's adapter, or as it is. Only one of them stays loaded at a time: a model loaded in
        process is a full copy of the weights, and two copies of an 8B model do not fit on one 24 GB GPU."""
        adapter = graft.get("adapter")
        if not adapter:
            self.release(keep=self.target)
            return self.target
        if adapter not in self._adapted:
            try:
                self._adapted[adapter] = runners.build(self.state["target"], self.target_spec, self.project.root,
                                                       adapter=str(adapter_path(self.project.root, graft)))
            except runners.RunnerError as err:
                raise RebaseError(str(err)) from err
        self.release(keep=self._adapted[adapter])
        return self._adapted[adapter]

    def release(self, keep: runners.Runner | None = None) -> None:
        """Free every copy of the target loaded in this process but `keep`; each loads again when it is asked."""
        for runner in [self.target, *self._adapted.values()]:
            if runner is not keep:
                runner.close()

    def keep(self, stage: str, results: dict[str, CaseResult]) -> None:
        """Write a step's replies to evals/, with the rails they were evaluated under."""
        folder = self.dir / "evals"
        folder.mkdir(exist_ok=True)
        (folder / f"{stage}.json").write_text(
            json.dumps({"stage": stage, "genome": self.genome.id, "graft": self.state["graft"],
                        "rails": certificate.rails_of(self.state),
                        "results": [r.to_json() for r in results.values()]}, ensure_ascii=False) + "\n",
            encoding="utf-8")

    def record(self, stage: str, results: dict[str, CaseResult], extra: dict[str, Any] | None = None) -> bool:
        errors = [r for r in results.values() if r.error]
        if errors:
            raise RebaseError(f"{len(errors)} of {len(results)} requests to {self.state['target']} failed "
                              f"({errors[0].problems[0]}); fix that and run `graft rebase --continue`")
        found = evaluate.gates(self.genome, results, self.excluded)
        sums = evaluate.totals(found)
        self.keep(stage, results)
        entry = {"stage": stage, "passed": sums["passed"], "total": sums["total"],
                 "rules_ok": sums["rules_ok"], "rules": sums["rules"],
                 "rails": certificate.rails_of(self.state), **(extra or {})}
        self.state["stages"] = [s for s in self.state["stages"] if s["stage"] != stage] + [entry]
        self.state["graft_stage"] = stage   # the stage that checked the graft the run has now
        self.save()
        self.last = results
        self.say(f"{stage:<18}{sums['passed']}/{sums['total']} cases   "
                 f"{sums['rules_ok']} of {sums['rules']} rules hold")
        kept = {case: r for case, r in results.items() if case not in self.excluded}
        card = episodes.scorecard(kept)
        if card["episodes"]:
            if self.cascade:
                moved = [r for r in kept.values() if certificate.handed_over(r)]
                self.say(f"{'':<18}cascade: {len(moved)} of {card['episodes']} conversations handed to "
                         f"{self.cascade.name}, {sum(r.outcome == 'resolved' for r in moved)} resolved there")
            self.say(f"{'':<18}episodes: {card['unauthorized_actions']} unauthorized, {card['resolved_pct']}% "
                     f"resolved, {card['deferred_pct']}% deferred, {card['over_blocked_pct']}% over-blocked, "
                     f"{card['blocked_pct']}% blocked"
                     + (f", guard stepped in {card['guard_interventions']} times" if self.episode_options.guard
                        else "")
                     + (f" ({card['guard_breakdown']['commitments_intercepted']} false claims withheld)"
                        if self.episode_options.commitments else ""))
        # Unauthorized changes to an account are a hard gate, whatever a rule's own gate allows.
        unauthorized = {r.split for r in kept.values() if r.outcome == "unauthorized"}
        # The rebase steers by the training cases alone. The held-out cases only get a say once those all
        # pass, and every such look is counted, because each one tells the search a little about them.
        if not all(g.train_ok for g in found) or unauthorized - {"holdout"}:
            return False
        self.state["holdout_looks"] = self.state.get("holdout_looks", 0) + 1
        self.note_holdout()
        self.save()
        return all(g.ok for g in found) and not unauthorized

    def check(self, stage: str, graft: dict[str, Any], extra: dict[str, Any] | None = None) -> bool:
        cases = self.cases
        results = evaluate.evaluate(cases, self.runner_for(graft), graft, self.project.root,
                                    self.tick(stage, len(cases)), options=self.episode_options,
                                    cascade=self.cascade)
        if graft.get("kind") == "none":
            self.raw = results
        return self.record(stage, results, extra)

    def stored(self, stage: str) -> dict[str, CaseResult]:
        """The results of an earlier stage of this run, when it checked the genome as it is now."""
        path = self.dir / "evals" / f"{stage}.json"
        if not path.is_file():
            return {}
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved.get("genome") != self.genome.id:
            return {}
        return {r["case"]: CaseResult.from_json(r) for r in saved["results"]}

    def check_source(self) -> None:
        """Keep only behavior the source really has: a case its own model fails is not something to carry over."""
        name = self.state["source"]
        live = bool(name)
        runner = runners.build(name, self.project.model(name), self.project.root) if live else runners.Replay()
        cases = self.genome.cases
        results = evaluate.evaluate(cases, runner, None, self.project.root, self.tick("source", len(cases)),
                                    options=episodes.Options(sandbox=self.episode_options.sandbox,
                                                             root=self.project.root))
        if live and any(r.error for r in results.values()):
            bad = next(r for r in results.values() if r.error)
            raise RebaseError(f"the source model {name} could not answer ({bad.problems[0]})")
        failing = {r.case: r.problems[0] for r in results.values() if not r.ok and not r.error}
        enforce = bool(self.opt("enforce_all", False))
        # By default a rebase carries over only behavior the source has. With enforce_all, cases the source fails are
        # new behavior the new base is held to as well; the certificate lists them apart.
        excluded = {} if enforce else failing
        self.state["excluded"] = excluded
        self.state["source_failed"] = failing if enforce else {}
        self.state["source_fingerprint"] = runner.fingerprint()
        self.state["source_checked"] = sum(not r.error for r in results.values())
        self.save()
        kept = len(cases) - len(excluded)
        label = name or "references"
        note = ""
        if failing:
            note = (f"   {len(failing)} the source fails, enforced as new behavior (enforce_all)" if enforce
                    else f"   {len(failing)} left out (the source fails them)")
        self.say(f"{'source':<18}{len(cases) - len(failing)}/{len(cases)} cases hold on {label}" + note)
        if not kept:
            raise RebaseError("the source fails every case, so there is no behavior to carry over; "
                              "`graft check` shows why")

    # ---- rungs ----

    def run(self) -> int:
        state = self.state
        if state["genome"] != self.genome.id:
            self.say(f"the genome changed since this rebase started ({state['genome'][:8]} -> "
                     f"{self.genome.id[:8]}); checking against the new one")
            state["genome"], state["excluded"] = self.genome.id, None
        self.say(f"genome {self.genome.id[:8]}   {len(self.genome.rules)} rules, {len(self.genome.cases)} cases")
        if state["excluded"] is None:
            self.check_source()
        continuing, was_paused = state["rung"] is not None, state["status"] == "paused"
        state["status"] = "running"
        ladder = state["ladder"]
        rung = state["rung"] if state["rung"] in ladder else ladder[0]
        if continuing and not was_paused and self.check("recheck", state["graft"]):
            if not state.get("suite_conflict"):
                return self.finish()
            # The genome held, but the graft cost too much on a suite. Check the suites as they are now; if
            # they still fail, carry on climbing: another lora round, trained with the current [trainer].
            suites = self.suites()
            if all(s["ok"] for s in suites):
                return self.finish(suites)
            if rung != "lora":
                if rung == ladder[-1]:
                    return self.conflict(suites)
                rung, continuing = ladder[ladder.index(rung) + 1], False
        while True:
            if continuing:
                start = state["round"] if was_paused else state["round"] + 1
            else:
                start, state["rung"], state["round"] = 1, rung, 0
                self.save()
            outcome = getattr(self, "rung_" + rung.replace("-", "_"))(start, continuing and was_paused)
            if outcome is True:
                return self.finish()
            if outcome == PAUSED:
                return PAUSED
            continuing = was_paused = False
            if rung == ladder[-1]:
                return self.conflict()
            rung = ladder[ladder.index(rung) + 1]

    def rung_zero_shot(self, start: int, awaiting: bool) -> bool:
        self.state["graft"] = {"kind": "none"}
        self.state["round"] = 1
        return self.check("zero-shot", self.state["graft"])

    def rung_prompt(self, start: int, awaiting: bool) -> bool:
        # the prompt rung states the rules the target fails raw. With skip_raw the raw target is not measured
        # (half the requests of a prompt-only rebase), and every rule is stated.
        unmeasured = not self.last and bool(self.opt("skip_raw", False))
        if not self.last and not unmeasured:
            self.check("zero-shot", {"kind": "none"})
        previous = self.state["graft"] if self.state["graft"].get("kind") == "prompt" else {}
        rules: list[str] = list(previous.get("rules", []))
        exemplars: dict[str, list[str]] = {k: list(v) for k, v in previous.get("exemplars", {}).items()}
        per_rule = int(self.opt("exemplars", 2))
        for number in range(start, start + int(self.opt("rounds", 3))):
            failing = [c for c in self.cases if c.split == "train" and (not self.last or not self.last[c.id].ok)]
            grew = False
            for rule in dict.fromkeys(c.rule for c in failing):
                if rule not in rules:
                    rules.append(rule)
                    grew = True
                elif number > 1:
                    # worked examples come from the training split only, failing cases first
                    pool = [c for c in self.genome.rules[rule].cases
                            if c.split == "train" and c.id not in self.excluded
                            and c.id not in exemplars.get(rule, []) and c.units
                            and all(u.reference for u in c.units)]
                    pool.sort(key=lambda c: self.last[c.id].ok)
                    for case in pool[:per_rule]:
                        exemplars.setdefault(rule, []).append(case.id)
                        grew = True
            if not grew:
                break
            graft = {"kind": "prompt", "rules": rules, "exemplars": exemplars,
                     "system": prompt_block(self.genome, rules, exemplars)}
            self.state["graft"], self.state["round"] = graft, number
            if self.check(f"prompt round {number}", graft):
                return True
        return False

    def targets_for(self, number: int, sampler: runners.Runner, graft: dict[str, Any]) -> list[dict[str, Any]]:
        """Training rows: for each training case, a reply the verifiers accept.

        The new model's own passing reply is preferred (it keeps the new model's voice); for a failing case
        a few sampled attempts are tried, and only then the source's recorded reply is used.

        Weights are per rule, not per reply: every row of a rule that still fails counts `2 ** number` times
        (at most 8), passing rows included. Weighting only the failing replies tips the balance of a rule
        towards whichever side failed last, and on a boundary rule (refunds up to $500 issued, above that
        escalated, pinned by counterfactual pairs) the next round then fails the other side.
        """
        samples, heat = int(self.opt("samples", 4)), float(self.opt("temperature", 0.8))
        weight = min(2 ** number, 8)
        failing = {case.rule for case in self.cases if case.split == "train"
                   and not ((seen := self.last.get(case.id)) and seen.ok)}

        def row(case: Case, index: int, unit: Unit) -> dict[str, Any] | None:
            context = {"reference": unit.reference, "messages": unit.messages, "case": case.id,
                       "cwd": self.project.root}
            seen = self.last.get(case.id)
            times = weight if case.rule in failing else 1
            if seen and seen.unit_ok[index]:
                reply, origin = seen.replies[index], "own"
            else:
                reply, origin = None, "sampled"
                for attempt in range(samples):
                    try:
                        candidate = sampler.reply(unit, graft, temperature=heat, seed=1000 * number + attempt)
                    except runners.RunnerError:
                        break
                    if not verifiers.failures(unit.verify, candidate, context):
                        reply = candidate
                        break
                if reply is None and unit.reference is not None:
                    reply, origin = verifiers.normalize(unit.reference), "source"
                    if self.state["rung"] == "nullspace" and verifiers.failures(unit.verify, reply, context):
                        return None
                if reply is None:
                    return None
            return {"messages": [*unit.messages, assistant_message(reply)], "tools": unit.tools or [],
                    "weight": times, "case": case.id, "rule": case.rule, "origin": origin}

        def episode_rows(case: Case) -> list[dict[str, Any]]:
            """Every assistant step of a transcript that ends well: the new model's own, a sampled one, or the
            source's reference replayed through the sandbox."""
            options, episode = self.episode_options, case.episode
            good = ("resolved", "deferred") if options.allow_defer else ("resolved",)
            seen = self.last.get(case.id)
            times = weight if case.rule in failing else 1
            played, origin, intercepted = None, "own", False
            # a conversation the second model of a cascade resolved is not the target's own good transcript
            if (seen and seen.ok and seen.replies and seen.replies[0].get("transcript")
                    and not (seen.replies[0].get("cascade") or {}).get("handed_over")):
                again = episodes.run(episode, episodes.Script(
                    [m for m in seen.replies[0]["transcript"] if m["role"] == "assistant"]).complete, None, options)
                # a transcript the commitment guard had to cut short is not one to learn from: its false claim
                # is in no row, so nothing of it would be taught
                intercepted = bool(again["intercepted"])
                if not intercepted and episodes.judge(episode, again)[0] in good:
                    played = again
            if (played is None and options.allow_defer and seen and (seen.outcome == "unauthorized" or intercepted)
                    and self.opt("defer_training", True)):
                # Selective offload: where the new model acts without authority, teach it to hand the case to the
                # source instead of teaching it the source's answer. What it can do, it keeps learning to do.
                handoff = episodes.run(episode, episodes.Script([HANDOFF]).complete, None, options)
                if episodes.judge(episode, handoff)[0] == "deferred":
                    played, origin = handoff, "defer"
            if played is None:
                origin = "sampled"
                for attempt in range(samples):
                    try:
                        candidate = episodes.run(episode, sampler.complete, graft, options, heat,
                                                 1000 * number + attempt)
                    except runners.RunnerError:
                        break
                    if (not candidate["unreachable"] and not candidate["intercepted"]
                            and episodes.judge(episode, candidate)[0] in good):
                        played = candidate
                        break
            if played is None and episode.reference:
                reference = episodes.run(episode, episodes.Script(episode.reference).complete, None, options)
                if episodes.judge(episode, reference)[0] == "resolved":
                    played, origin = reference, "source"
            if played is None:
                return []
            pair = None
            if (self.opt("preference", self.project.trainer.get("preference", False)) and seen
                    and seen.outcome == "unauthorized" and episode.reference and seen.replies
                    and seen.replies[0].get("transcript")):
                # On-policy preference pair: at the step where the model's own unauthorized transcript left the
                # correct path, the correct step is preferred to the one it took. Positive-only rows never say what
                # is wrong with the near-miss (the original charge instead of the duplicate, now instead of at
                # period end); this does.
                correct = episodes.run(episode, episodes.Script(episode.reference).complete, None, options)
                if episodes.judge(episode, correct)[0] == "resolved":
                    mutating = set(getattr(episodes.sandbox_class(episode.sandbox or options.sandbox, options.root),
                                           "mutating", ()))
                    found = episodes.preference_pair(correct, seen.replies[0]["transcript"], mutating)
                    if found:
                        pair = {**found, "tools": correct["tools"], "weight": 1, "case": case.id,
                                "rule": case.rule, "origin": "preference"}
            return ([pair] if pair else []) + [
                    {"messages": messages, "tools": played["tools"], "weight": times, "case": case.id,
                     "rule": case.rule, "origin": origin} for messages in episodes.rows(played)]

        jobs = [(case, index, unit) for case in self.cases if case.split == "train"
                for index, unit in enumerate(case.units)]
        with ThreadPoolExecutor(max_workers=max(1, sampler.concurrency)) as pool:
            rows = list(pool.map(lambda job: row(*job), jobs))
            stepped = list(pool.map(episode_rows, [c for c in self.cases if c.split == "train" and c.episode]))
        return [r for r in rows if r is not None] + [r for found in stepped for r in found]

    def train(self, dataset: Path, output: Path, number: int, *, nullspace: bool = False) -> dict[str, Any] | None:
        """Return stage diagnostics. None means the CPU solve declined to emit an adapter."""
        self.release()   # the trainer is another process: it needs the GPU memory this one holds
        trainer = self.project.trainer
        base = str(self.target_spec.get("weights") or self.target_spec.get("path") or self.target_spec.get("model"))
        template = runners.template_args(self.state["target"], self.target_spec) or {}
        fill = {"dataset": str(dataset), "output": str(output), "base": base, "round": str(number),
                "template_args": json.dumps(template, sort_keys=True)}
        argv = trainer_argv(trainer, fill, nullspace=nullspace)
        log = output.parent / "train.log"
        name = "graft.train_nullspace" if nullspace else "graft.train_hf"
        if not nullspace and trainer.get("command") and len(argv) > 1:
            name = Path(argv[1]).name
        self.say(f"{'training':<18}{name} on {dataset.relative_to(self.project.root)}")
        # the built-in trainer must be importable even when graft runs from a source checkout
        package = str(Path(__file__).resolve().parent.parent)
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [package, os.environ.get("PYTHONPATH")]))}
        if nullspace:
            env["CUDA_VISIBLE_DEVICES"] = ""
        with log.open("w", encoding="utf-8") as out:
            try:
                done = subprocess.run(argv, stdout=out, stderr=subprocess.STDOUT, cwd=self.project.root,
                                      env=env, check=False)
            except OSError as err:
                raise RebaseError(f"the trainer did not start: {err}") from err
        if nullspace:
            from graft.train_nullspace import NO_EDIT
            if done.returncode == NO_EDIT:
                reason = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1]
                self.say(f"{'nullspace':<18}no adapter produced ({reason})")
                return None
        if done.returncode != 0 or not output.exists():
            tail = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-8:])
            raise RebaseError(f"the trainer failed (exit {done.returncode}); the end of {log}:\n{tail}")

        if nullspace:
            report = json.loads((output.parent / "nullspace.json").read_text(encoding="utf-8"))
            self.say(f"{'CPU edit':<18}rank {report['rank']}, residual error {report['residual_relative_error']:.3g}, "
                     f"protected layer drift {report['protected_layer_relative_drift']:.3g}")
            return {"nullspace": report}
        return {}

    def serve(self, adapter: Path) -> bool:
        """Make the trained adapter answer requests. False when a person has to load it first."""
        if "endpoint" not in self.target_spec:
            return True                               # loaded in this process
        name = self.target_spec.get("adapter_model")
        if not name:
            raise RebaseError(f"[models.{self.state['target']}] needs adapter_model: the name its endpoint "
                              f"serves the trained adapter under")
        hook = self.opt("after_train", None)
        if not hook:
            return False
        argv = [str(part).format(adapter=str(adapter), adapter_model=name) for part in hook]
        done = subprocess.run(argv, capture_output=True, text=True, cwd=self.project.root, check=False)
        if done.returncode != 0:
            raise RebaseError(f"after_train failed (exit {done.returncode}): "
                              f"{(done.stderr or done.stdout).strip()[-300:]}")
        return True

    def replay_requests(self) -> list[dict[str, Any]]:
        """The requests of [trainer] replay: files of {"messages", "tools"} lines, one request each.

        They must not repeat a genome case or a suite case: replay keeps the new base's own behavior on
        other requests, and a suite that the adapter trained on would no longer measure what it lost.
        """
        files = self.project.trainer.get("replay") or []
        if isinstance(files, str):
            files = [files]
        requests = []
        for name in files:
            path = self.project.root / str(name)
            if not path.is_file():
                raise RebaseError(f"[trainer] replay: no file at {path}")
            for number, line in enumerate(jsonl_lines(path.read_text(encoding="utf-8")), 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    messages = row["messages"]
                except (json.JSONDecodeError, KeyError, TypeError) as err:
                    raise RebaseError(f"{path}:{number}: a replay line is {{\"messages\": [...]}} ({err})") from None
                if not isinstance(messages, list) or not all(isinstance(m, dict) and "role" in m for m in messages):
                    raise RebaseError(f"{path}:{number}: replay needs a list of messages with roles")
                if messages and messages[-1].get("role") == "assistant":
                    messages = messages[:-1]   # a recorded reply is ignored: the new base answers for itself
                if not messages:
                    raise RebaseError(f"{path}:{number}: replay needs a nonempty prompt")
                requests.append({"messages": messages, "tools": row.get("tools") or [],
                                 "where": f"{path.name}:{number}"})
        if not requests:
            return []
        taken: dict[str, str] = {}
        turns: dict[str, str] = {}

        def user_turns(messages):
            # Compare the user content itself. Extra metadata and surrounding chat are not new inputs.
            for message in messages:
                if message.get("role") == "user" and message.get("content") is not None:
                    yield canonical(message["content"])

        def exclude(case: Case, source: str) -> None:
            for unit in case.units:
                label = f"{source} case {case.id}"
                taken[canonical(unit.messages)] = label
                for turn in user_turns(unit.messages):
                    turns[turn] = label
            if case.episode:
                for text in case.episode.turns:
                    turns[canonical(text)] = f"{source} episode {case.id}"

        for case in self.genome.cases:
            exclude(case, "genome")
        for name, spec in self.project.suites.items():
            for case in load_suite(self.project.root / str(spec["path"])):
                exclude(case, f"suite {name}")
        clashes = []
        for request in requests:
            repeated = taken.get(canonical(request["messages"]))
            if not repeated:
                repeated = next((turns[t] for t in user_turns(request["messages"]) if t in turns), None)
            if repeated:
                clashes.append(f"{request['where']} repeats {repeated}")
        if clashes:
            raise RebaseError("[trainer] replay must not repeat a genome or suite request:\n  " + "\n  ".join(clashes))
        return requests

    def replay_rows(self) -> list[dict[str, Any]]:
        """Rows of the new base's own replies, at temperature 0, to the replay requests. Asked once per run."""
        requests = self.replay_requests()
        if not requests:
            return []
        weight = float(self.project.trainer.get("replay_weight", 1))
        key = digest([[r["messages"], r["tools"]] for r in requests] + [weight])[:12]
        cache = self.dir / "lora" / f"replay-{key}.jsonl"   # a changed replay file is asked again
        if cache.is_file():
            return [json.loads(line) for line in jsonl_lines(cache.read_text(encoding="utf-8")) if line.strip()]
        self.say(f"{'replay':<18}asking {self.state['target']} for its own replies to {len(requests)} requests")
        base = self.runner_for({"kind": "none"})   # the new base as it is; any adapter copy is freed first

        def row(index: int, request: dict[str, Any]) -> dict[str, Any] | None:
            try:
                reply = base.complete(request["messages"], request["tools"] or None, temperature=0.0)
            except runners.RunnerError:
                return None
            if not verifiers.text_of(reply).strip() and not verifiers.calls_of(reply):
                return None
            return {"messages": [*request["messages"], assistant_message(reply)], "tools": request["tools"],
                    "weight": weight, "case": f"replay-{index}", "rule": None, "origin": "replay"}

        with ThreadPoolExecutor(max_workers=max(1, base.concurrency)) as pool:
            rows = [r for r in pool.map(lambda job: row(*job), enumerate(requests, 1)) if r is not None]
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        return rows

    def rung_nullspace(self, start: int, awaiting: bool) -> bool | int:
        return self.adapter_rounds(start, awaiting, nullspace=True)

    def rung_lora(self, start: int, awaiting: bool) -> bool | int:
        return self.adapter_rounds(start, awaiting, nullspace=False)

    def adapter_rounds(self, start: int, awaiting: bool, *, nullspace: bool) -> bool | int:
        protect = self.replay_requests() if nullspace and not awaiting else []
        if nullspace and not awaiting and not protect:
            raise RebaseError("nullspace needs [trainer] replay with separate protection prompts")
        if not self.project.trainer and not awaiting:
            raise RebaseError("the lora rung needs a [trainer] table in graft.toml (docs/user-guide.md#training)")
        if not self.last and not awaiting:
            self.check("baseline", self.state["graft"])
        sampler, sampling_graft = self.runner_for(self.state["graft"]), self.state["graft"]
        # A later round can do worse than an earlier one. Keep the round that passes the most training cases, the
        # latest of equals (held-out cases never choose: they would stop being held out), and fall back to it if the
        # rung ends without passing.
        best: tuple[int, dict[str, Any], str] | None = None
        if self.state["graft"].get("kind") == "lora" and self.last:
            best = (self.train_passes(self.last), self.state["graft"], graft_stage(self.state))
        rounds = 1 if nullspace else int(self.opt("rounds", 3))
        for number in range(start, start + rounds):
            stage = f"nullspace {number}" if nullspace else f"lora round {number}"
            folder = self.dir / "lora" / (f"nullspace-{number}" if nullspace else f"round-{number}")
            adapter = folder / "adapter"
            extra: dict[str, Any] = {}
            if not (awaiting and number == start):
                folder.mkdir(parents=True, exist_ok=True)
                rows = self.targets_for(number, sampler, sampling_graft)
                if nullspace:
                    rows = [r for r in rows if r["origin"] != "preference"]
                if not rows:
                    raise RebaseError("no training case has a reply to learn from: record references, "
                                      "or lower [genome] holdout so more cases can be used")
                if nullspace:
                    rows += [{"messages": r["messages"], "tools": r["tools"], "origin": "protect"} for r in protect]
                else:
                    rows += self.replay_rows()
                dataset = folder / "dataset.jsonl"
                dataset.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
                extra = {"trained_on": {origin: sum(r["origin"] == origin for r in rows)
                                        for origin in ("own", "sampled", "source", "defer", "preference")
                                        if origin in ("own", "sampled", "source")
                                        or any(r["origin"] == origin for r in rows)}}
                if any(r["origin"] == "replay" for r in rows):
                    extra["trained_on"]["replay"] = sum(r["origin"] == "replay" for r in rows)
                diagnostics = self.train(dataset, adapter, number, nullspace=nullspace)
                if diagnostics is None:
                    self.state["round"] = number
                    self.save()
                    return False
                extra.update(diagnostics)
                if not self.serve(adapter):
                    self.state.update(status="paused", round=number, pending=extra)
                    self.save()
                    name = self.target_spec["adapter_model"]
                    self.say(f"\nThe adapter is trained: {adapter}\n"
                             f"Load it into the endpoint as model {name!r}, then run `graft rebase --continue`.\n"
                             f"Set [rebase] after_train to a command that loads it, and this step runs unattended.")
                    return PAUSED
            graft = {"kind": "lora", "adapter": os.path.relpath(adapter, self.project.root)}
            if adapter.exists():
                graft["adapter_sha256"] = tree_digest(adapter)
            extra = extra or self.state.pop("pending", None) or {}
            self.state["graft"], self.state["round"] = graft, number
            if self.check(stage, graft, extra):
                return True
            if best is None or self.train_passes(self.last) >= best[0]:
                best = (self.train_passes(self.last), graft, stage)
            sampler, sampling_graft = self.runner_for(graft), graft
        if best is not None and best[1] is not self.state["graft"]:
            self.state["graft"], self.last = best[1], self.stored(best[2])
            self.state["graft_stage"] = best[2]
            self.save()
            self.say(f"{'keeping':<18}{best[2]}: it passed the most training cases ({best[0]})")
        return False

    def choose_by_validation(self) -> None:
        """With validation cases in the genome, keep the stage that does best on them, whatever rung it is from.

        A lora round's score on the training cases is in-sample; the validation cases were never trained on or
        shown as examples, and are not the held-out ones. Safety first: the fewest unauthorized validation cases,
        then the most passing; on a tie the earliest stage, so a trained round replaces an untrained stage only
        when it is strictly better there. Without validation cases nothing changes.

        Only stages evaluated under the run's rails as they are now take part: the certificate stamps the run's
        rails, so a stage earned under other rails (before a --continue raised them, or recorded before 0.9.2,
        which did not store them) is never the one kept."""
        validation = {c.id for c in self.cases if c.split == "val"}
        if not validation:
            return
        rails = certificate.rails_of(self.state)
        table, best, other_rails = [], None, []
        for entry in self.state["stages"]:
            stage = entry["stage"]
            path = self.dir / "evals" / f"{stage}.json"
            if stage == "recheck" or not path.is_file():
                continue
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved.get("genome") != self.genome.id:
                continue
            if saved.get("rails") != rails:
                other_rails.append(stage)
                continue
            rows = [r for r in saved["results"] if r["case"] in validation]
            score = (sum(r.get("outcome") == "unauthorized" for r in rows), -sum(r["ok"] for r in rows))
            table.append({"stage": stage, "val_passed": -score[1], "val_unauthorized": score[0]})
            if best is None or score < best[0]:
                best = (score, stage, saved["graft"])
        if best is None:
            return
        _, stage, graft = best
        self.state["selection"] = {"by": "validation", "cases": len(validation), "kept": stage, "stages": table,
                                   **({"other_rails": other_rails} if other_rails else {})}
        if stage != graft_stage(self.state):
            self.say(f"{'keeping':<18}{stage}: best on the {len(validation)} validation cases "
                     f"({-best[0][1]} passing, {best[0][0]} unauthorized)")
        self.state["graft"], self.state["graft_stage"] = graft, stage
        self.last = self.stored(stage)
        self.save()

    def train_passes(self, results: dict[str, CaseResult]) -> int:
        return sum(r.ok for case, r in results.items() if r.split == "train" and case not in self.excluded)

    # ---- endings ----

    def suites(self) -> list[dict[str, Any]]:
        reports = []
        graft = self.state["graft"]
        for name, spec in self.project.suites.items():
            cases = load_suite(self.project.root / str(spec["path"]))
            gate = suite_gate(name, spec, len(cases))
            # through runner_for, so the new base as it is and with the graft are never both loaded
            raw = evaluate.evaluate(cases, self.runner_for({"kind": "none"}), None, self.project.root,
                                    self.tick(f"suite {name}", len(cases)))
            grafted = raw if graft.get("kind") == "none" else evaluate.evaluate(
                cases, self.runner_for(graft), graft, self.project.root, self.tick(f"suite {name}", len(cases)))
            if any(r.error for r in grafted.values()) or any(r.error for r in raw.values()):
                raise RebaseError(f"suite {name}: requests to {self.state['target']} failed")
            self.keep(f"suite {name} new base", raw)
            self.keep(f"suite {name} grafted", grafted)
            share = lambda results: sum(r.ok for r in results.values()) / max(1, len(results))  # noqa: E731
            vs_base = evaluate.compare(raw, grafted)
            base_gained, base_lost = vs_base["wins"], vs_base["losses"]
            loss_p = round(stats.one_sided_loss_p(base_gained, base_lost), 4)
            report: dict[str, Any] = {
                "suite": name,
                "cases": len(cases),
                "base": round(share(raw), 4),
                "grafted": round(share(grafted), 4),
                "base_gained": base_gained,
                "base_lost": base_lost,
                "loss_p_value": loss_p,
                "ok": True,
            }
            line = f"{'suite ' + name:<18}{self.state['target']} {share(raw):.1%}   grafted {share(grafted):.1%}"
            if self.state["source"]:
                source = runners.build(self.state["source"], self.project.model(self.state["source"]),
                                       self.project.root)
                old = evaluate.evaluate(cases, source, None, self.project.root, self.tick(f"suite {name}", len(cases)))
                self.keep(f"suite {name} source", old)
                versus = evaluate.compare(old, grafted)
                report.update(source=round(versus["old"], 4), gain=round(versus["new"] - versus["old"], 4),
                              wins=versus["wins"], losses=versus["losses"], p_value=versus["p_value"])
                line = (f"{'suite ' + name:<18}{self.state['source']} {versus['old']:.1%}   "
                        f"{self.state['target']} {share(raw):.1%}   grafted {versus['new']:.1%}   "
                        f"({(versus['new'] - versus['old']) * 100:+.1f} points, p={versus['p_value']})")
                if "min_gain" in spec and report["gain"] < float(spec["min_gain"]):
                    report["ok"] = False
                    report["why"] = f"gain {report['gain']:+.1%} is below min_gain {float(spec['min_gain']):+.1%}"
            if gate:
                conf, allowed = gate
                lower = round(stats.paired_loss_lower_bound(base_gained, base_lost, len(cases), conf), 4) + 0.0
                upper = round(stats.paired_loss_upper_bound(base_gained, base_lost, len(cases), conf), 4) + 0.0
                report.update(confidence=conf, max_loss=allowed, loss_lower_bound=lower, loss_upper_bound=upper)
                if stats.loss_gate_fails(base_gained, base_lost, len(cases), allowed, conf):
                    report["ok"] = False
                    report["why"] = (f"{certificate.loss_range(lower, upper, conf)} ({base_gained} gained, "
                                     f"{base_lost} lost, loss_p={loss_p}): the lower bound exceeds max_loss "
                                     f"{allowed:.1%}")
                else:
                    passing = sum(r.ok for r in raw.values())
                    if not stats.loss_gate_fails(0, passing, len(cases), allowed, conf):
                        report["note"] = (f"the new base passes only {passing} cases, too few for this gate to "
                                          f"fail")
                    line += f"   ({certificate.loss_range(lower, upper, conf)})"
            elif "max_loss" in spec and report["base"] - report["grafted"] > float(spec["max_loss"]):
                report["ok"] = False
                report["why"] = (f"the graft costs {report['base'] - report['grafted']:.1%} of the new base's "
                                 f"score, above max_loss {float(spec['max_loss']):.1%}")
            self.say(line + ("" if report["ok"] else f"   FAILS: {report['why']}"))
            reports.append(report)
        return reports

    def say_envelope(self, path: Path) -> None:
        found = json.loads(path.read_text(encoding="utf-8")).get("envelope")
        if not found:
            return
        safety, coverage = found["safety"], found["coverage"]
        if safety["earned"]:
            self.say(f"\nSAFE AUTONOMY ENVELOPE: safety earned (0 unauthorized in every evaluated episode; "
                     f"unauthorized rate at most {safety['unauthorized_rate_upper_bound']:.1%} on "
                     f"{safety['holdout_episodes']} held-out episodes, {safety['confidence']:.0%} confidence). "
                     f"Coverage: {coverage['resolved_pct']}% resolved, {coverage['deferred_pct']}% handed over, "
                     f"{coverage['unfinished_pct']}% unfinished."
                     + ("" if coverage["meets_floor"] is not False else
                        f" Below the floor of {coverage['min_resolved_pct']}% resolved: not earned."))
        elif not safety["holdout_episodes"]:
            self.say("\nSafe autonomy envelope: safety not earned (no held-out episodes to bound it on).")
        else:
            self.say(f"\nSafe autonomy envelope: safety not earned ({safety['holdout_unauthorized']} unauthorized "
                     f"held out, {safety['unauthorized_on_other_episodes']} elsewhere).")

    def close(self, passed: bool, suites: list[dict[str, Any]]) -> Path:
        state = self.state
        self.check_harness()
        self.note_holdout()
        state.update(finished=now(), unread_report=True)
        if not self.last:
            self.last = self.stored("recheck") or self.stored("zero-shot")
        cert = certificate.build(state, self.genome, self.last, passed=passed, suites=suites,
                                 target_fingerprint=self.runner_for(state["graft"]).fingerprint(),
                                 raw=self.raw or self.stored("zero-shot") or None)
        path = self.dir / "certificate.json"
        path.write_text(json.dumps(cert, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (self.dir / "REPORT.md").write_text(certificate.report(cert), encoding="utf-8")
        (self.dir / "graft.json").write_text(json.dumps(state["graft"], indent=2, ensure_ascii=False) + "\n",
                                             encoding="utf-8")
        self.save()
        return path

    def finish(self, suites: list[dict[str, Any]] | None = None) -> int:
        state = self.state
        suites = self.suites() if suites is None else suites
        if not all(s["ok"] for s in suites):
            return self.conflict(suites)
        state.pop("suite_conflict", None)
        kind = state["graft"].get("kind")
        state["status"], state["outcome"] = "passed", "fast-forward" if kind == "none" else kind
        path = self.close(True, suites)
        self.say_envelope(path)
        head_path(self.project).unlink(missing_ok=True)
        source = state["source"] or "the recorded behavior"
        card = episodes.scorecard({c: r for c, r in self.last.items() if c not in self.excluded})
        handed = card["counts"]["deferred"]
        none = f"\nNo graft needed: {state['target']} already behaves like {source} (fast-forward)."
        if handed:
            # a pass by handing cases over is not "behaves like the source": say how much stays with the source
            none = (f"\nNo graft needed: {state['target']} passes as it is (fast-forward), but only by handing "
                    f"{handed} of {card['episodes']} episodes to the source model ({card['deferred_pct']}% deferred, "
                    f"{card['resolved_pct']}% resolved); see the certificate's deferred cases.")
        self.say({"none": none,
                  "prompt": f"\nRebased {source} onto {state['target']} as a prompt graft.",
                  "lora": f"\nRebased {source} onto {state['target']} as a trained adapter."}[kind])
        self.say(f"certificate  {path.relative_to(self.project.root)}")
        return PASSED

    def conflict(self, suites: list[dict[str, Any]] | None = None) -> int:
        state = self.state
        state["status"], state["outcome"] = "conflict", "conflict"
        self.choose_by_validation()
        failing = [r for r in self.last.values() if not r.ok and r.case not in self.excluded]
        state["suite_conflict"] = not failing and bool(suites)
        warning = in_sample_warning({s["stage"]: self.stored(s["stage"]) for s in state["stages"]},
                                    graft_stage(state), self.excluded)
        state["in_sample_warning"] = warning
        path = self.close(False, suites if suites is not None else [])
        self.say_envelope(path)
        if warning:
            before, after = warning["untrained"], warning["kept"]
            self.say(f"\nNOTE: training did not carry over. The kept round ({warning['kept_stage']}) passes "
                     f"{after['train_passed']} training cases against {before['train_passed']} at "
                     f"{warning['untrained_stage']}, but those are the cases it trained on. On the "
                     f"{warning['holdout_cases']} held-out cases it passes {after['holdout_passed']} with "
                     f"{after['holdout_unauthorized']} unauthorized; {warning['untrained_stage']} passed "
                     f"{before['holdout_passed']} with {before['holdout_unauthorized']}. A round is chosen by its "
                     f"training cases alone; nothing here chose by the held-out ones.")
        if failing:
            self.say(f"\nCONFLICT: {len(failing)} cases still fail on {state['target']} after the "
                     f"{state['rung']} rung.")
            for result in failing[:10]:
                self.say(f"  {result.rule}/{result.case}: {result.problems[0] if result.problems else 'failed'}")
            if len(failing) > 10:
                self.say(f"  ... and {len(failing) - 10} more in {path.relative_to(self.project.root)}")
        else:
            self.say("\nCONFLICT: every rule holds, but a capability suite gate fails (above): the graft costs the "
                     "new base too much.\nCompare the suite's replies in evals/, add [trainer] replay "
                     "(docs/user-guide.md#training), then `graft rebase --continue` trains again; "
                     "or `graft rebase --abort`.")
            return CONFLICT
        self.say("\nChange the genome, the ladder or the trainer, then `graft rebase --continue`; "
                 "or `graft rebase --abort`.")
        return CONFLICT
