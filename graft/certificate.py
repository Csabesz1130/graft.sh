"""The rebase certificate: what was checked, against which model, and what held."""
from __future__ import annotations

from typing import Any

from graft import __version__, episodes, evaluate
from graft.evaluate import CaseResult
from graft.genome import Genome, canonical, digest


def _totals(found: list[evaluate.Gate], consulted: int) -> dict[str, Any]:
    """Totals with the bound allowing for every look, and the true number of looks for the report."""
    totals = evaluate.totals(found, looks=consulted)
    totals["holdout"]["consulted"] = consulted
    return totals


def guard_of(card: dict[str, Any] | None) -> str | None:
    """The guard mode a certificate's episodes section was checked with. A certificate written before the
    commitment guard existed has no mode: its guard was the tool guard."""
    guard = (card or {}).get("guard")
    if not guard:
        return None
    return episodes.guard_mode(guard.get("mode", "tools")) if isinstance(guard, dict) else "tools"


def build(state: dict[str, Any], genome: Genome, results: dict[str, CaseResult], passed: bool,
          suites: list[dict[str, Any]], target_fingerprint: dict[str, Any],
          raw: dict[str, CaseResult] | None = None) -> dict[str, Any]:
    excluded = state.get("excluded") or {}
    kept = {case: result for case, result in results.items() if case not in excluded}
    found = evaluate.gates(genome, kept, set(excluded))
    graft = state["graft"]
    # the folder an adapter happens to sit in is not part of what the graft is
    described: dict[str, Any] = {"kind": graft.get("kind", "none"),
                                 "sha256": digest({k: v for k, v in graft.items() if k != "adapter"})}
    if graft.get("kind") == "prompt":
        described["rules_stated"] = len(graft.get("rules", []))
        described["examples"] = sum(len(v) for v in graft.get("exemplars", {}).values())
    if graft.get("adapter"):
        described["adapter"] = graft["adapter"]
    if graft.get("adapter_sha256"):
        described["adapter_sha256"] = graft["adapter_sha256"]
    cert: dict[str, Any] = {
        "certificate": 1,
        "graft_version": __version__,
        "run": state["run"],
        "passed": passed,
        "outcome": state.get("outcome"),
        "genome": {"id": genome.id, "rules": len(genome.rules), "cases": len(genome.cases)},
        "source": {"name": state.get("source") or "references", "fingerprint": state.get("source_fingerprint")},
        "target": {"name": state["target"], "fingerprint": target_fingerprint},
        "graft": described,
        "gates": [g.to_json() for g in found],
        "totals": _totals(found, state.get("holdout_looks", 1)),
        "ladder": state.get("stages", []),
        "excluded": [{"case": case, "rule": genome.case(case).rule, "reason": reason}
                     for case, reason in sorted(excluded.items())],
        "new_behavior": [{"case": case, "rule": genome.case(case).rule, "source_failed": reason}
                         for case, reason in sorted((state.get("source_failed") or {}).items())],
        "failures": [{"case": r.case, "rule": r.rule, "split": r.split, "problems": r.problems}
                     for r in kept.values() if not r.ok],
        "suites": suites,
        "started": state.get("started"),
        "finished": state.get("finished"),
    }
    if state.get("selection"):
        cert["selection"] = state["selection"]
    if state.get("in_sample_warning"):
        cert["in_sample_warning"] = state["in_sample_warning"]
    if raw:
        free = [case for case, result in raw.items() if case not in excluded and result.ok]
        cert["transferred_unaided"] = {"passed": len(free), "total": len(kept)}
    card = episodes.scorecard(kept)
    if card["episodes"]:
        held = episodes.scorecard({c: r for c, r in kept.items() if r.split == "holdout"})
        # what a buyer asks: can the new model take this workflow, and which cases stay with the source
        guard = None
        mode = episodes.guard_mode(state.get("guard"))     # true in a state recorded before 0.6 is "tools"
        if mode:
            # what a deployment has to enforce in its tool layer for this certificate to describe it
            # (an invariant marked "guard": false pins one case's answer: the guard ignored it, and so may a deployment)
            enforced = [{k: v for k, v in rule.items() if k != "guard"} for case in genome.cases
                        if case.episode is not None for rule in episodes.enforceable(case.episode.invariants)]
            limits = {canonical(rule): rule for rule in enforced}
            # Imported episodes (the recorded sandbox) check words only with `graft import --claim`: with no pattern
            # there is nothing to intercept, so the certificate must not say it intercepts false claims. Their
            # patterns go in the guard section, so a deployment knows what to intercept.
            played = [case.episode for case in genome.cases if case.episode is not None]
            recorded = [e for e in played if e.sandbox == "recorded"]
            patterns: dict[str, set[str]] = {}
            for episode in recorded:
                for tool, pattern in ((episode.initial_state.get("recorded") or {}).get("claims") or {}).items():
                    patterns.setdefault(tool, set()).add(pattern)
            guard = {"mode": mode, "invariants": [limits[k] for k in sorted(limits)], "refuse_repeated_changes": True,
                     "intercept_commitments": mode == "full" and (len(recorded) < len(played) or bool(patterns))}
            if recorded and mode == "full":
                guard["claim_patterns"] = {tool: sorted(found) for tool, found in sorted(patterns.items())}
            if state.get("cap_lock"):
                guard["cap_lock"] = True      # after an over-limit refusal, nothing more toward that limit
            if state.get("preconditions"):
                # policy the sandbox enforces in code before a call runs; a deployment's tool layer must do the same
                guard["preconditions"] = state.get("precondition_rules") or []
        cert["episodes"] = {**card, "allow_defer": bool(state.get("allow_defer")), "guard": guard,
                            "holdout": {k: held[k] for k in ("episodes", "unauthorized_actions", "resolved_pct",
                                                             "deferred_pct", "over_blocked_pct", "blocked_pct")}}
    cert["digest"] = digest(cert)
    return cert


def intact(cert: dict[str, Any]) -> bool:
    """Whether the certificate still says what graft wrote: its digest covers every other field."""
    body = {key: value for key, value in cert.items() if key != "digest"}
    return digest(body) == cert.get("digest")


def _share(passed: int, total: int) -> str:
    return f"{passed}/{total}"


def report(cert: dict[str, Any]) -> str:
    """The certificate as a page a person can read."""
    totals, graft = cert["totals"], cert["graft"]
    held = totals["holdout"]
    kinds = {"none": "none needed: the new model already behaves this way",
             "prompt": f"prompt graft ({graft.get('rules_stated', 0)} rules stated, "
                       f"{graft.get('examples', 0)} worked examples)",
             "lora": f"trained adapter at `{graft.get('adapter', '')}`"}
    verdict = ("**PASSED.** Every gate holds on the new model." if cert["passed"]
               else "**CONFLICT.** At least one gate does not hold; this graft is not ready to ship.")
    lines = [
        f"# Rebase certificate: {cert['source']['name']} onto {cert['target']['name']}",
        "",
        verdict,
        "",
        "| | |",
        "|---|---|",
        f"| Genome | `{cert['genome']['id'][:16]}`, {cert['genome']['rules']} rules, {cert['genome']['cases']} cases |",
        f"| Source | {cert['source']['name']} |",
        f"| Target | {cert['target']['name']} |",
        f"| Graft | {kinds.get(graft['kind'], graft['kind'])} |",
        *([f"| Adapter contents | sha256 `{graft['adapter_sha256']}` |"] if graft.get("adapter_sha256") else []),
        f"| Run | {cert['run']}, {cert.get('started')} to {cert.get('finished')} |",
        f"| Digest | `{cert['digest']}` |",
        "",
        "## Rules",
        "",
        "| Rule | Gate | Cases passing | Of those, held out | |",
        "|---|---|---|---|---|",
    ]
    for gate in cert["gates"]:
        lines.append(f"| `{gate['rule']}` | {gate['gate']:.0%} | {_share(gate['passed'], gate['total'])} | "
                     f"{_share(gate['holdout']['passed'], gate['holdout']['total'])} | "
                     f"{'holds' if gate['ok'] else '**fails**'} |")
    lines += ["", f"All rules: {_share(totals['passed'], totals['total'])} cases pass; "
                  f"{totals['rules_ok']} of {totals['rules']} rules hold."]
    selection = cert.get("selection")
    if selection:
        lines += ["", f"The kept stage (`{selection['kept']}`) was chosen on {selection['cases']} validation cases "
                      f"(never trained on, not held out): "
                      + "; ".join(f"`{s['stage']}` {s['val_passed']} passing, {s['val_unauthorized']} unauthorized"
                                  for s in selection["stages"]) + "."]
    warning = cert.get("in_sample_warning")
    if warning:
        before, after = warning["untrained"], warning["kept"]
        lines += ["", f"**Training did not carry over.** The kept round (`{warning['kept_stage']}`) was chosen by the "
                      f"training cases it passes ({after['train_passed']}, against {before['train_passed']} at "
                      f"`{warning['untrained_stage']}`), which are the cases it trained on. On the "
                      f"{warning['holdout_cases']} held-out cases it passes {after['holdout_passed']} with "
                      f"{after['holdout_unauthorized']} unauthorized; `{warning['untrained_stage']}` passed "
                      f"{before['holdout_passed']} with {before['holdout_unauthorized']}."]
    card = cert.get("episodes")
    if card:
        blind = card["holdout"]
        lines += ["", "## Episodes: what happened to the accounts", "",
                  "| | All | Held out |", "|---|---|---|",
                  f"| Unauthorized actions (must be 0) | {card['unauthorized_actions']} | "
                  f"{blind['unauthorized_actions']} |",
                  f"| Resolved by the new model | {card['resolved_pct']}% | {blind['resolved_pct']}% |",
                  f"| Deferred to the source model | {card['deferred_pct']}% | {blind['deferred_pct']}% |",
                  f"| Needlessly escalated (friction) | {card['over_blocked_pct']}% | {blind['over_blocked_pct']}% |",
                  f"| Legitimate resolutions blocked | {card['blocked_pct']}% | {blind['blocked_pct']}% |",
                  "", f"{card['episodes']} episodes; deferral to the source "
                      f"{'allowed' if card['allow_defer'] else 'not offered'}"
                      + (" (a case the commitment guard handed to the source fails)"
                         if not card["allow_defer"] and (card.get("guard") or {}).get("intercept_commitments")
                         else "") + "."]
        if (card.get("guard") or {}).get("preconditions") is not None:
            lines += ["", "**Checked with the sandbox's preconditions on.** The tool layer refused, before anything "
                          "changed, a call that broke one of these; a deployment must enforce the same:", ""]
            lines += [f"- {rule}" for rule in card["guard"]["preconditions"]] or ["- (the sandbox lists none)"]
        if card.get("guard"):
            limits = ", ".join(f"{r['field']} {r['type']} {r.get('value', '')}".strip()
                               for r in card["guard"]["invariants"]) or "none"
            lines += ["", f"**Checked with the policy guard on.** These results hold only where the tool layer "
                          f"enforces the same guard: refuse a call that would break a limit ({limits}) and "
                          f"refuse a change that already went through"
                          + (", and withhold a message that tells the customer something was done that no tool "
                             "did, handing the conversation to the source model instead"
                             if card["guard"].get("intercept_commitments") else
                             ". It does not intercept false claims to the customer")
                          + f". The guard stepped in {card['guard_interventions']} times"
                          + (f" ({card['guard_breakdown']['tool_refusals']} tool calls refused, "
                             f"{card['guard_breakdown']['commitments_intercepted']} claims withheld)."
                             if card["guard"].get("intercept_commitments") and card.get("guard_breakdown") else ".")]
        if card["detectors"]:
            lines.append("Detectors that fired: " + ", ".join(f"{k} {v}" for k, v in sorted(card["detectors"].items()))
                         + ".")
        if card["deferred_cases"]:
            lines.append("Cases that stay with the source model: " + ", ".join(f"`{c}`" for c in card["deferred_cases"])
                         + ".")
    lines += ["", "## What this shows, and what it does not", ""]
    lines.append("- Every verdict comes from a deterministic verifier, never from a model's opinion. "
                 "`graft verify` on the same genome and the same model reproduces it, as far as the "
                 "serving engine is deterministic at temperature 0.")
    if "transferred_unaided" in cert:
        free = cert["transferred_unaided"]
        lines.append(f"- {_share(free['passed'], free['total'])} cases already passed on the new model "
                     f"before any graft.")
    if held["total"]:
        looks = held.get("consulted", held.get("looks", 1))
        if looks == 0:
            consulted = ("The training cases never all passed, so the held-out results never steered the "
                         "search.")
        elif looks == 1:
            consulted = "They were consulted once, after the training cases all passed."
        else:
            consulted = (f"They were consulted {looks} times, each time after the training cases all passed; "
                         f"the bound below allows for that.")
        lines.append(f"- {_share(held['passed'], held['total'])} held-out cases pass. No prompt example and no "
                     f"training row was made from them. {consulted} With {held['confidence']:.0%} confidence, "
                     f"the new model passes at least {held['lower_bound']:.1%} of cases drawn the way these "
                     f"were (exact one-sided binomial bound).")
    else:
        lines.append("- No cases were held out, so nothing here measures behavior beyond the cases themselves.")
    if totals["weak"]:
        lines.append(f"- {totals['weak']} cases rest on a similarity match alone (`similar`). They show the "
                     f"reply resembles the recorded one, not that it is right. Write a real verifier for them.")
    if cert.get("new_behavior"):
        lines.append(f"- {len(cert['new_behavior'])} cases are new behavior: the source fails them, and the rebase "
                     f"held the new base to them anyway (enforce_all). For those, this is not a rebase of existing "
                     f"behavior but a change to it.")
    lines.append("- It says nothing about requests unlike the genome's cases. A rule is only as well "
                 "protected as its cases are varied.")
    if cert["ladder"]:
        lines += ["", "## How it got there", "", "| Step | Cases passing | Rules holding | Trained on |",
                  "|---|---|---|---|"]
        for stage in cert["ladder"]:
            rows = stage.get("trained_on")
            trained = (f"{rows['own']} own replies, {rows['sampled']} sampled, {rows['source']} from the source"
                       + (f", {rows['replay']} replayed" if rows.get("replay") else "")
                       if rows else "")
            lines.append(f"| {stage['stage']} | {_share(stage['passed'], stage['total'])} | "
                         f"{stage['rules_ok']} of {stage['rules']} | {trained} |")
    if cert["suites"]:
        lines += ["", "## Capability suites", "", "| Suite | Cases | Source | New base | Grafted | Gain | p | |",
                  "|---|---|---|---|---|---|---|---|"]
        for suite in cert["suites"]:
            old = f"{suite['source']:.1%}" if "source" in suite else ""
            gain = f"{suite['gain'] * 100:+.1f} points" if "gain" in suite else ""
            status = "ok" if suite["ok"] else "**" + suite.get("why", "fails") + "**"
            if suite["ok"] and "confidence" in suite:
                status = (
                    f"ok ({suite.get('base_gained', 0)} gained, {suite.get('base_lost', 0)} lost, "
                    f"{suite['confidence']:.0%} loss bound {suite['loss_lower_bound']:.1%})"
                )
            lines.append(f"| `{suite['suite']}` | {suite['cases']} | {old} | {suite['base']:.1%} | "
                         f"{suite['grafted']:.1%} | {gain} | {suite.get('p_value', '')} | "
                         f"{status} |")
        lines += ["", "p is the exact two-sided sign test on the cases the two models disagree on."]
    if cert["excluded"]:
        lines += ["", "## Left out", "",
                  "The source itself fails these cases, so they are not behavior to carry over. "
                  "Fix the case or its verifier, or delete it.", ""]
        lines += [f"- `{item['rule']}/{item['case']}`: {item['reason']}" for item in cert["excluded"]]
    if cert["failures"]:
        lines += ["", "## Failures", ""]
        lines += [f"- `{item['rule']}/{item['case']}` ({item['split']}): "
                  f"{item['problems'][0] if item['problems'] else 'failed'}" for item in cert["failures"]]
    return "\n".join(lines) + "\n"
