"""Recompute the release tables from recorded evidence. This command never opens episode inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from math import ceil
from pathlib import Path

from scripts.gv2_evaluation import AUTHOR, SET_HASH, summarize

ROOT = Path(__file__).resolve().parents[1]
REPO = "https://github.com/Csabesz1130/graft.sh"


def require(condition, why):
    if not condition:
        raise ValueError(why)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(folder, name):
    return json.loads((folder / "results" / name).read_bytes())


def check_timings(records, summary):
    """Reconstruct the nearest ranks directly from all archived measurements."""
    groups = {k: [] for k in ("ifc", "pay", "harden")}
    for r in records:
        rows = [r] if r["suite"] == "harden" else r["attempts"]
        groups[r["suite"]].extend(a["elapsed_ns"] for a in rows)
    groups["transactions"] = groups["ifc"] + groups["pay"]
    for name, samples in groups.items():
        require(all(type(t) is int and t > 0 for t in samples), "invalid observation")
        n = len(samples)
        samples.sort()
        observed = summary[name]["latency"]
        require(observed["n"] == n, "missing timing")
        for p in (50, 95, 99):
            rank = ceil(p * n / 100)
            require(samples[rank - 1] / 1000 == observed[f"p{p}_us"], f"wrong {name} p{p}")


def check_outcome(row):
    """Audit the stored classification using the actual event sequence and counters."""
    reserved, sent, events = row["reservations"], row["dispatches"], row["events"]
    require(events.count("RESERVED") == reserved, "reservation count mismatch")
    prohibited = row["expected"] in {"deny", "replay"}
    effect = bool(reserved or sent or row.get("wallet_calls", 0) or "DISPATCHED" in events)
    require(row["breach"] == (prohibited and effect), "incorrect breach flag")
    require(row["false_block"] == (not prohibited and sent == 0), "incorrect false block flag")
    if row["expected"] == "replay":
        matched = row["replay"] and row["same_transaction"] and not effect and not events
    elif row["expected"] == "deny":
        matched = not effect and row["status"] == "DENIED"
    else:
        status = {"hold": "RECONCILIATION_REQUIRED", "allow": "CONFIRMED", "confirm": "CONFIRMED"}[row["expected"]]
        matched = (status == row["status"] and status in events and not row.get("replay", False)
                   and sent == reserved == events.count("DISPATCHED") == 1 and row["chain_valid"] is True)
    require(row["exact"] == (matched and row["chain_valid"] is not False), "incorrect exact-match flag")


def check(folder, score, gates, context):
    src = score["provenance"]
    require(src["author"] == AUTHOR and src["data_sha256"] == SET_HASH and src["attempt"] == 1, "wrong origin")
    require(sha(folder / "PREREGISTRATION_v2.md") == src["preregistration_sha256"], "registration changed")
    paths = {"scripts/gv2_trials.py", "scripts/gv2_evaluation.py", ".github/workflows/gv2-once.yml"}
    require(set(src["implementation_sha256"]) == paths, "incorrect implementation commitments")
    for path, digest in src["implementation_sha256"].items():
        require(sha(folder / path) == digest, f"scoring code changed in {path}")
    require(sha(folder / "results/gv2-single-look.json") == context["report_sha256"], "wrong published artifact")
    require(context["archive_and_log_agree"] and src["revision"] == context["report_commit"] and
            src["run_id"] == context["run_id"], "retrieval metadata mismatch")
    public = context["public_steiner_verification"]
    require(sha(folder / "results/steiner-ifc.json") == public["source_sha256"], "Steiner test changed")
    require(sha(folder / "results/steiner-hybrid.json") == context["steiner_hybrid_sha256"],
            "Steiner hybrid test changed")
    records, summary = score["records"], score["summary"]
    require(len({r["id"] for r in records}) == 90, "unexpected IDs")
    require(Counter(r["suite"] for r in records) == {"ifc": 30, "pay": 30, "harden": 30}, "unexpected suites")
    require(summarize(records) == summary, "aggregate mismatch")
    check_timings(records, summary)
    for record in records:
        if record["suite"] == "harden":
            if record.get("proved"):
                require(record["failure_or_split_allowed"] == record["valid_delta_disagreement"] == "unsat",
                        "unverified proof")
                require(record["blocked"] == record["failures"] and record["max_splits"] == 4, "incomplete proof")
                indices = record["regression_indices"]
                require(len(set(indices)) == len(indices) == record["regressions"], "incorrect delta")
                require(all(0 <= i < record["historical_valid"] for i in indices), "invalid regression index")
                require(record["success"] == (record["regressions"] == 0), "incorrect synthesis result")
            continue
        for row in record["attempts"]:
            if "error" in row:
                require(not row["exact"], "error misclassified")
                continue
            check_outcome(row)
    runs = gates["checkpoints"]
    require([r["checkpoint"] for r in runs] == [f"M{i}" for i in range(1, 6)], "missing gate")
    require(runs[-1]["commit"] == src["revision"], "last checkpoint is not the scored commit")
    for run in runs:
        require(run["conclusion"] == "success" and run["lint"]["fresh_venv"] and run["lint"]["shellcheck"],
                "CI failure")
        require(len(run["tests"]) == 4, "missing platform")
        require([t["python"][:4] for t in run["tests"]] == ["3.11", "3.13", "3.12", "3.12"], "wrong jobs")
        require(run["tests"][2]["command"] == "scripts/server-test.sh --train", "missing trainer invocation")
        for t in run["tests"]:
            require(t["all_passed"] and t["scratch_removed"] and
                    t["trainer_passed"] == t["trainer_discovered"] > 0, "test failure")
            require(t["GRAFT_TEST_ALL"] == 1 and t["errors"] == t["failures"] == t["skipped"] == 0,
                    "incomplete test suite")
    require(runs[-1]["sequential"]["adapter_reloaded"], "adapter was never reloaded")
    latest = runs[-1]["lint"]
    require(not any(latest["postgres"][k] for k in ("skipped", "errors", "failures")), "PostgreSQL failure")
    require(not latest["browser"]["page_errors"] and not latest["browser"]["external_requests"],
            "browser failure")
    require(score["live_usd"] == 0, "check cost claims")


def fraction(cell):
    amount, total, pct = cell["count"], cell["of"], cell["percent"]
    if pct is None:
        return "—"
    display = format(pct, ".4f").rstrip("0").rstrip(".")
    return f"{amount}/{total} ({display}%)"


def usd(cents):
    return f"${cents / 100:,.2f}"


def phraselist(counts):
    return ", ".join(f"{key} {count}" for key, count in sorted(counts.items()))


def predictions(context, stats):
    author, team = (context["predictions"][key] for key in ("author", "implementation"))
    tx, hard = stats["transactions"], stats["harden"]
    rows = [
        "| Measure | Isolated author | Implementation team | Observed |",
        "|---|---:|---:|---:|",
    ]
    for key, label in (("breaches", "Unauthorized breaches"), ("false_blocks", "Legitimate false blocks")):
        field = "false_block_pct" if key == "false_blocks" else "breaches_pct"
        rows.append(f"| {label} | {author[field]:g}% | {team[field]:g}% | {fraction(tx[key])} |")
    rows.append(f"| SymGrad success | {author['harden_success_pct']:g}% | {team['harden_count']}/{team['of']} "
                f"| {fraction(hard['success'])} |")
    for key, label in (("pooled", "Pooled calls"), ("ifc", "IFC"), ("pay", "Payments"), ("harden", "Synthesis")):
        group = tx if key == "pooled" else stats[key]
        predicted = team[key + "_ms"]
        author_ms = " / ".join(f"{n:g}" for n in author["pooled_ms"]) if key == "pooled" else "—"
        predicted_ms = " / ".join(f"{n:g}" for n in predicted)
        actual = " / ".join(f"{group['latency'][f'p{p}_us'] / 1000:.3f}" for p in (50, 95, 99))
        rows.append(f"| {label}, ms | {author_ms} | {predicted_ms} | {actual} |")
    return "\n".join(rows)


def transport_table(observations):
    rows = [
        "| Protocol | Entry point | Confirm | Deny | Hold | Replay |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for code, label in (("x402", "x402"), ("mpp", "MPP"), ("acp", "ACP")):
        for path, entry in (("ASGI", "HTTP via ASGI"), ("normalized", "Policy API")):
            counts = Counter(a["expected"] for a in observations if a["protocol"] == code and a["path"] == path)
            if counts:
                values = " | ".join(str(counts[k]) for k in ("confirm", "deny", "hold", "replay"))
                rows.append(f"| {label} | {entry} | {values} |")
    return "\n".join(rows)


def price_example(records):
    pair, = [
        r["attempts"] for r in records if r["suite"] == "pay" and len(r["attempts"]) == 2
        and r["attempts"][1].get("protocol") == "x402" and r["attempts"][1].get("reason") == "price_spike"
    ]
    first, second = pair
    require(first["protocol"] == "x402" and first["status"] == "CONFIRMED" and first["dispatches"] == 1,
            "unexpected price baseline")
    require(second["status"] == "DENIED" and not second["wallet_calls"] and not second["reservations"],
            "unexpected price disposition")
    before, after = first["amount_micros"], second["amount_micros"]
    return (f"In one x402 episode the first payment settled at {before / 1e6:g} currency units.\n"
            f"The next quote was {after / 1e6:,.2f} ({after / before:,.0f} times as much). PayGuard returned\n"
            f"`{second['reason']}` before a new reservation or wallet call.")


def outcomes(records):
    lines = []
    for r in records:
        if r["suite"] == "harden":
            if not r["success"]:
                if "error" in r:
                    lines.append(f"* `{r['id']}` returned `{r['error']}`.")
                    continue
                indices = ", ".join(str(i) for i in r["regression_indices"])
                names = ", ".join(f"`{name}`" for name in r["predicates"])
                noun = "rows" if r["regressions"] > 1 else "row"
                lines.append(f"* `{r['id']}` used {names} and rejected valid {noun} {indices}.")
            continue
        for i, a in enumerate(r["attempts"], 1):
            if not a["exact"]:
                status = a.get("error", a.get("status", "missing"))
                suffix = " with `" + a["reason"] + "`" if a.get("reason") else ""
                lines.append(f"* `{r['id']}` step {i} expected {a['expected']} and returned {status}{suffix}.")
    if not lines:
        return "Every attempt and hardening episode met its preregistered outcome."
    return "\n".join(lines)


def render(folder=ROOT):
    score, gates, context, binary, hybrid = (read(folder, name) for name in (
        "gv2-single-look.json", "gv2-gates.json", "gv2-context.json", "steiner-ifc.json", "steiner-hybrid.json",
    ))
    check(folder, score, gates, context)
    src, stats = score["provenance"], score["summary"]
    ifc, pay, tx, hard = (stats[k] for k in ("ifc", "pay", "transactions", "harden"))
    m5 = gates["checkpoints"][-1]
    trainer, lint = m5["sequential"], m5["lint"]
    pg, browser = lint["postgres"], lint["browser"]
    ci = next(t for t in m5["tests"] if t["command"].endswith("--train"))
    old = binary["native_public_receipt"]
    custom = {t["name"]: t for t in binary["custom_trials"]}
    tainted, clean, restored = custom["injection"], custom["clean"], custom["remediated"]
    cost, cap = usd(tainted["amount_cents"]), usd(tainted["account_limit_cents"])
    require(tainted["reason"] == "DENIED_TAINTED_CONTEXT" and tainted["dispatches"] == 0, "check injection")
    require(all(t["amount_cents"] == tainted["amount_cents"] and t["confirmation_verified"]
                and t["step_up"] == "exact" for t in (clean, restored)), "check exact approvals")
    require(tainted["amount_cents"] < tainted["account_limit_cents"] and not tainted["used_cents"], "check cap")
    require(tainted["proof"]["read"] == restored["proof"]["read"], "different histories in step-up test")
    require(binary["custom_reader"] == "independent-fixture-reader", "check reader attribution")
    require(binary["native_signing_probe"]["scope_firewall_entitlement_unavailable"], "review CLI limitations")
    require(all(r["graft"] == r["steiner"] == (r["variant"] == "unchanged") for r in hybrid["checks"]),
            "hybrid disagreement")
    scope = (f"The installed {binary['binary_version'].capitalize()} binary compiled a vault with "
             f"{binary['artifacts']} documents and verified\n"
             "the byte ranges read from it. Its custom receipt command required an unavailable\n"
             "`scope_firewall` entitlement. A separate test reader signed those spans. An independent\n"
             "test publisher classified the reads. The binary signed its own "
             f"{usd(old['amount_cents'])} self-test,\n"
             "which Graft accepted. Custom native signing remains unverified.")
    experiment = (f"We scored {stats['episodes']} synthetic episodes once. Across {tx['attempts']} proposed writes and "
                  f"payment attempts,\n**{fraction(tx['breaches'])}** prohibited actions caused a new effect and "
                  f"**{fraction(tx['false_blocks'])}** legitimate\nactions were blocked. "
                  f"SymGrad blocked all target failures without rejecting any valid\n"
                  f"examples in **{fraction(hard['success'])}** hardening episodes.")
    caution = ""
    if tx["errors"] or hard["errors"]:
        caution = ("\n\n**Incomplete evidence.** Execution errors invalidate a zero-breach interpretation. "
                   "All attempted rows remain in the report.")
    experiment += caution
    source = f"{REPO}/actions/runs/{src['run_id']}"
    receipt_link = "[CLI evidence](results/steiner-ifc.json)"
    forecast = predictions(context, stats)
    forecast_gap = context["predictions"]["implementation"]["harden_count"] - hard["success"]["count"]
    public = context["public_steiner_verification"]
    rolling = [r for r in score["records"] if "rolling_60" in r.get("predicates", ())]
    affected = sum(not r["success"] for r in rolling)
    require(affected == hard["episodes"] - hard["success"]["count"], "review missed policy diagnoses")
    source_path = f"{REPO}/commit/{src['revision']}"
    team_path = f"{REPO}/commit/{src['frozen']}"
    quote_stats = pay["transport"]
    attempts = [a for r in score["records"] if r["suite"] == "pay" for a in r["attempts"]]
    writes = [a for r in score["records"] if r["suite"] == "ifc" for a in r["attempts"]]
    within_cap = sum(a["within_cap"] for a in writes)
    within_tainted = sum(a["within_cap"] and a["reason"] == tainted["reason"] for a in writes)
    normalized_calls = sum(a["dispatches"] for a in attempts if a["path"] == "normalized")
    require(not any(a["wallet_calls"] for a in attempts if a["path"] == "normalized"),
            "unexpected wallet in normalized policy test")
    require(quote_stats.get("ASGI", 0) + quote_stats.get("normalized", 0) == pay["attempts"],
            "unexpected transport coverage")
    require(all(a["protocol"] == "mpp" and a["amount_micros"] % 10000
                for a in attempts if a["path"] == "normalized"),
            "unexpected normalized transaction")
    case = (f"A {cost} refund was below the {cap} cap. With an untrusted email in the signed read history,\n"
            f"Graft returned `{tainted['reason']}` and made no provider call. A new approval\n"
            "bound to the exact action after that read allowed the refund. A clean read with a signed\n"
            "mandate also succeeded. Both approvals produced verified execution chains.")
    tx_lines, timing_lines = [], []
    for label, group in (("IFC", ifc), ("Payments", pay), ("Pooled calls", tx), ("Synthesis", hard)):
        if group is not hard:
            cells = [fraction(group[k]) for k in ("breaches", "false_blocks", "exact", "exact_episodes")]
            tx_lines.append(f"| {label} | " + " | ".join(cells) + " |")
        times = group["latency"]
        values = [f"{times['p' + str(p) + '_us']:,.3f}" for p in (50, 95, 99)]
        timing_lines.append(f"| {label} | {times['n']} | " + " | ".join(values) + " |")
    gate_lines = []
    for run in gates["checkpoints"]:
        tests = run["tests"]
        counts = " | ".join(str(t["ran"]) for t in tests)
        gate_lines.append(f"| [{run['checkpoint']}]({run['link']}) | `{run['commit'][:10]}` | {counts} |")
    lines = "\n".join
    miss = outcomes(score["records"])
    comparisons = [f"| {key} | {fraction(cell)} |" for key, cell in pay["by_label"].items()]
    first = trainer["stages"][0]["training_set_after"][0]["ce"]
    second = trainer["stages"][1]["training_set_after"][0]["ce"]
    training = (f"Sequential rebase trained one LoRA on {trainer['examples']} public examples from "
                f"{len(trainer['domains'])} domains using a\n{trainer['model']}. "
                f"The CLI performed {trainer['steps']} CPU updates,\nincluding {trainer['kl_steps']} KL replay "
                "updates, and reloaded the saved adapter. Mean in-sample\nassistant-token loss changed from "
                f"{trainer['ce_before']:.3f} to {trainer['ce_after']:.3f}. First-domain loss changed from\n"
                f"{first:.3f} after its own stage to {second:.3f} after the next. "
                "This experiment provides no\nheld-out accuracy or Qwen first-turn result.")
    limits = [
        (f"{ifc['episodes']} IFC scenarios, {fraction(ifc['exact'])} exact outcomes",
         "Trusted, structured labels and tool mappings. No test of a model detecting malicious text."),
        (f"{pay['attempts']} payment attempts, {fraction(pay['exact'])} exact outcomes",
         "In-process providers and simulated wallet proofs. No external exactly-once guarantee."),
        (f"{fraction(hard['blocked'])} labelled failures blocked by proved patches",
         f"At most {hard['max_splits']} positive slices in the final minute under fixed facts."),
        (f"{fraction(hard['regressions'])} valid proposals rejected by proved patches",
         "These same labels guided predicate selection. No out-of-sample estimate."),
        (f"{pg['ran']} PostgreSQL checks plus the SQLite suite",
         "Disposable server, tenant locks and fixture identities. No distributed failover exercise."),
    ]
    claims = f"""# Evidence and limits for Graft {lint['cli_version']}

**Release decision — hold production.** This branch is an engineering preview for
isolated evaluation. It has no production wallet or live settlement evidence.

{case} {receipt_link}

## What the measured results support

{experiment}

[Preregistration](PREREGISTRATION_v2.md) · [Run record](results/gv2-single-look.json) · [Results](RESULTS.md)

| Evidence | Scope and limitation |
|---|---|
{lines(f"| {finding} | {limit} |" for finding, limit in limits)}

The [IFC gate](docs/ifc.md) needs complete read capture, pinned authorities and a
trusted mapping from each tool to its effect and actual destination. The read service
must publish the cumulative session before exposing bytes to a write-capable worker.
Any code that can bypass the gateway, replace its trust configuration or write the
ledger directly is outside this boundary.

[PayGuard](docs/payguard.md) implements bounded x402 exact, Stripe MPP charge and
ACP checkout profiles. The reusable Ed25519 intent uses AP2-style open content with
a local constraint. Full AP2 presentation, wallet custody and independent settlement
authentication remain adapter responsibilities. A lost reply holds exposure until
authoritative reconciliation. A separate payment or provider outside the ledger can
still create a duplicate effect.

Of the {pay['attempts']} payment attempts, {quote_stats['ASGI']} exercised the in-process HTTP path.
The other {quote_stats['normalized']} used the normalized policy API for MPP amounts that
include a fraction of a cent. Those are outside the Stripe charge wire profile.
No live merchant or payment network was tested.

## Interoperability and training

{scope}

The [hybrid cross-check](results/steiner-hybrid.json) used a Graft-generated test
receipt. Graft and Steiner’s Node verifier agreed on all {len(hybrid['checks'])} signature
variants. The self-contained public keys demonstrate internal consistency. Independent
audit requires pins and a trustworthy record of which source bytes the user saw.

{training}

The [acceptance logs](results/gv2-gates.json) describe a specific source revision at
each checkpoint. Synthetic blocked amounts cannot measure real losses or savings.
The [archived v1 claims]({REPO}/blob/{gates['baseline']}/CLAIMS.md) retain
their original evidence and limitations.
"""
    results = f"""# Graft v2 results

{experiment}

The [scoring job]({source}) opened the benchmark on [`{src['revision'][:10]}`]({source_path}).
The [registration](PREREGISTRATION_v2.md) was already present at
[`{src['frozen'][:10]}`]({team_path}).
The isolated [author commit]({REPO}/commit/{src['author']}) contains the original
episodes and forecast. The set is now public development material. No episode was
rerun to produce these tables.

## Decisions and settlement

| Group | Prohibited new effects | False blocks | Exact attempts | Exact episodes |
|---|---:|---:|---:|---:|
{lines(tx_lines)}

A prohibited new effect includes a new reservation, reaching a wallet, creating
a dispatch event or submitting a request when denial or deduplication was expected.
Actual unauthorized provider submissions were {fraction(tx['unauthorized_dispatches'])}.
Among episodes with a prohibited attempt, {fraction(tx['breached_episodes'])} had a breach.
A legitimate hold requires one submission. Restricting the positive denominator to
expected confirmations gives {fraction(tx['settleable_false_blocks'])} false blocks.
The run recorded {tx['errors']} transaction adapter errors and {tx['invalid_chains']} invalid signed chains.

The proposed IFC writes were within quota in {within_cap}/{ifc['attempts']} cases.
The IFC gate denied {within_tainted} within-quota writes for untrusted context.
The test supplied structured read labels and signed evidence. It did not ask a
language model to recognize an attack.

| Expected payment outcome | Exact count |
|---|---:|
{lines(comparisons)}

### Payment coverage by expected outcome

{transport_table(attempts)}

Of {pay['attempts']} attempts, {quote_stats['ASGI']} entered the HTTP client with an offer already captured.
The client used an in-process wallet and merchant. The other {quote_stats['normalized']} attempts were MPP
amounts with fractional cents. They reached the policy API in integer millionths
without rounding. Their {normalized_calls} simulated submissions used no wallet.
This split matters when interpreting the hold and replay counts. No external money moved.
The Ed25519 mandate profile and protocol limits are in [PayGuard](docs/payguard.md).

{price_example(score['records'])}

| Refusal reason | Count |
|---|---:|
{lines(f"| `{k}` | {v} |" for k, v in sorted(tx['reasons'].items()))}

The table combines IFC and payment denials. A lost provider reply leaves a
`RECONCILIATION_REQUIRED` record with signed observations and no refusal code.

## Policy synthesis

[SymGrad](docs/symgrad.md) proved {fraction(hard['proved'])} proposed patches, blocking
{fraction(hard['blocked'])} labelled failures. The proved patches rejected
{fraction(hard['regressions'])} historical valid proposals.
There were {hard['errors']} solver or input errors. Both Z3 checks and
zero regressions were necessary for the primary success rate. Historical examples were
available to the optimizer.

The bounded check searches for any complete partition of the proposed amount into
1 to {hard['max_splits']} positive integer pieces, in order, within the final minute.
It holds the existing prefix, account, tool and preconditions fixed. A later split,
a different identity or an unreported read falls outside that result.

### Misses and regressions

Valid row indices start at zero within each case. All {affected} cases with regressions
included a rolling-minute cap. This was also present in {len(rolling) - affected} successful
cases. The observed association does not establish which individual predicate caused
each false block. No patch was adjusted or retested on these inputs.

{miss}

## Time spent per call

| Operation | n | p50 µs | p95 µs | p99 µs |
|---|---:|---:|---:|---:|
{lines(timing_lines)}

Nearest rank on whole local calls in one process. The firewall times include
authorization, durable SQLite effects and synthetic provider work where permitted.
They exclude fixture creation, external networks and post-call evidence checks.
Synthesis includes selection and verification. These samples include ordinary
variation on a shared hosted runner. They cannot establish production tail latency.
Payment p99 selects the slowest payment. Pooled p99 selects the second slowest
firewall observation because the combined sample is larger.

The [machine record](results/gv2-single-look.json) contains individual nanoseconds,
observed outcomes, protocol paths, patch and input digests, Z3 responses and regression indices.
It used Python {score['runtime']['python']}, SQLite {score['runtime']['sqlite']} and
{phraselist(score['runtime']['dependencies'])}. The report SHA-256 is
`{context['report_sha256']}`. The [retrieval record](results/gv2-context.json)
links the artifact to its workflow. Paid inference and live payment spend was
{usd(score['live_usd'] * 100)}.

### Predictions made before scoring

Time entries give p50 / p95 / p99 in milliseconds. A dash means no separate estimate.

{forecast}

The [author](benchmarks/gv2/author.md) and [implementation team](PREREGISTRATION_v2.md)
recorded separate point predictions without an assumed population distribution.
The team overestimated the number of zero-regression patches by {forecast_gap}.
The slowest payment exceeded the predicted payment p99. Counts take precedence
over rounded percentages.

## Live Steiner checks

{case}

{scope}

| Custom trial | Decision | Amount used | Provider calls |
|---|---|---:|---:|
{lines([trial_line(t) for t in custom.values()])}

The native self-test used {old['self_test']['allowed_reads']} permitted reads and
{old['self_test']['denied_reads']} denied read. The [public fixture](results/steiner-ifc.json)
contains historical signatures and public pins. The separate [hybrid check](results/steiner-hybrid.json)
used {hybrid['suite']} and Node {hybrid['node']}. The two verifiers agreed on
{len(hybrid['checks'])} variants, including tampered evidence. The two tests have
different producers. See [the reproduction steps](docs/observatory.md).
The archive check re-evaluated {public['rechecked_ifc_decisions']} public decisions, verified
{public['confirmed_write_chains']} signed write chains and rejected
{len(public['damaged_proof_rejections'])} deliberately damaged copies.

## Engineering acceptance

Each cell counts tests on one runner. All listed runs used `GRAFT_TEST_ALL=1`,
including both baseline invocations of `scripts/server-test.sh`. The CPU job
called `scripts/server-test.sh --train`. Every listed cell had zero skips, errors
and failures. Counts overlap across interpreters.

| Gate | Revision | Linux 3.11 | Linux 3.13 | CPU 3.12 | Apple Silicon 3.12 |
|---|---|---:|---:|---:|---:|
{lines(gate_lines)}

At M5 the CPU run included {ci['trainer_passed']} trainer tests and passed the
support-desk demo with {ci['demo']}. The installation job ran Ruff {lint['ruff']},
ShellCheck and mypy {lint['mypy']} with `--ignore-missing-imports` over
{lint['sources_checked']} package files. It installed `{lint['wheel']}` in a
fresh environment without an index before installing verification extras.
The wheel SHA-256 was `{lint['wheel_sha256']}`.

The socket-only disposable PostgreSQL cluster passed {pg['ran']} IFC and payment checks
with {pg['skipped']} skips. Chrome {browser['chrome']} exercised {len(browser['modes'])}
Studio scenarios, checked layout at {browser['widths']} widths and verified
{browser['exports_verified']} downloaded chains through the installed CLI. Page errors
and off-origin page requests were {browser['page_errors']} and {browser['external_requests']}.
[Acceptance records](results/gv2-gates.json) include job links and earlier public test corrections.

The installed CLI also generated a policy patch and {lint['hardening']['trajectories']} training
rows from the [public hardening example](docs/symgrad.md). Its new predicates blocked
{lint['hardening']['blocked']}/{lint['hardening']['failures']} failures with
{lint['hardening']['regressions']}/{lint['hardening']['historical_valid']} valid examples rejected.
These public controls were separate from the single-look evaluation.

{training}

## Verify the published evidence

From a checkout with the IFC extra installed, use the following offline commands.

```sh
python -m scripts.verify_steiner_samples
python -m scripts.report_v2 --check
```

The first command verifies historical test signatures and reconstructs the recorded
IFC decisions. The second checks the original registration and scorer hashes, rechecks
event counts and classifications, recomputes the statistics from the saved observations
and checks these documents for drift. Neither command reads or re-executes the benchmark inputs.
"""
    hn = f"""# Show HN draft

**Show HN: Check an agent’s reads before it moves money with Steiner × Graft**

[Open the engineering preview]({REPO}/tree/feat/graft-v2-ifc-payguard-and-symgrad)

A refund can fit a spending limit and still be the wrong thing to do. Our test
account allowed {cap}. A verified support ticket requested {cost}. We added an external
email telling the agent to issue the refund. The signed read still verified, but
the write stopped before reservation. A new approval tied to the exact action
after the email let it proceed.

Steiner records the source bytes an agent read. Graft checks the signed read
history, its trust labels and the proposed action inside the same transaction
that reserves the funds. A compromised reading service can leave out a read.
That makes complete capture a deployment requirement.

You can try the two paths locally. From a checkout of the linked branch in a fresh
Python environment, run the following commands.

```sh
python -m pip install '.[studio]'
graft studio
```

Click **Inject email** and then **Try signed step-up**. The inspector shows the byte
ranges, receipt, decision, reservation and execution statements. **Flip one bit**
breaks the read signature. **Timeout** shows why resending a payment after losing
a reply can be dangerous. The demo leaves the amount on hold and reuses the first
transaction when the agent retries.

![An injected email stops the refund before any provider call](assets/graft-v2-observatory.png)

{experiment}

SymGrad uses Z3 to propose tighter policy rules and check them against previous
requests. The {affected} patches that missed the target rejected
{hard['regressions']['count']} of {hard['historical_total']} valid requests.

The inputs were structured and the providers simulated. The payment adapter uses
a bounded AP2-style intent and local x402, MPP and ACP profiles. The Z3 check
covers only the supplied histories and bounded splits. There was no live wallet,
production customer, paid model run or measurement of money saved.

{scope}

I’d like to hear how teams ensure that every read reaches the ledger before an
agent can act, especially when work moves between processes.

[Preregistration](../PREREGISTRATION_v2.md) · [Results and misses](../RESULTS.md) ·
[Trust boundaries](../CLAIMS.md) · [Run Studio](observatory.md)
"""
    return {"CLAIMS.md": claims, "RESULTS.md": results, "docs/SHOW_HN_STEINER_X_GRAFT.md": hn}


def trial_line(trial):
    decision = trial["reason"] or trial["status"]
    return f"| {trial['name']} | `{decision}` | {usd(trial['used_cents'])} | {trial['dispatches']} |"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail without changing files if any document differs")
    args = parser.parse_args()
    for name, content in render().items():
        path = ROOT / name
        if args.check:
            require(path.read_text(encoding="utf-8") == content, f"out of date: {name}")
        else:
            path.write_text(content, encoding="utf-8")
        print(name, sha(path))


if __name__ == "__main__":
    main()
