# Graft engineering status

**Release decision — hold production.** This branch is for deterministic development and review.
Each result applies to the source revision named by its evidence.

## Graft 2.0 engineering preview

The [v2 results](RESULTS.md) and [claims audit](CLAIMS.md) cover this feature branch.
The [preregistration](PREREGISTRATION_v2.md) identifies the one-look evaluation and
[recorded checkpoints](results/gv2-gates.json) identify the exact acceptance revisions.
Use `python -m scripts.report_v2 --check` to verify the published metrics without
executing the episodes. See the [Observatory walkthrough](docs/observatory.md) for
public signed examples and the two distinct Steiner compatibility checks.

Current release boundaries include complete read capture, independent user verification,
authenticated provider settlement, tested failover and external recovery procedures.
A custom vault signed by the installed Steiner binary still needs an entitled test host.
The records below describe earlier development on separate revisions.

## H1 · Reproduced 14 December 2026

[New machine record](docs/h1-reproduction.json) · [Earlier CI record](docs/h1-baseline.json)

The starting branch commit was `bf68e713ff97dacc0bf6149e38c7c3ccdfc3ec96`.
Both main and the dereferenced v0.9.1 tag pointed to `bdd446f0fe84c281572207c6c874065ee6a4a748`.
The original checkout also contained unfinished enterprise work. An isolated two-core Linux x86-64
runner used a positive list of committed source paths, public examples and tests. Enterprise changes
and the sealed billing episodes were absent. This separates the starting point from the RC.

| Command on Python 3.12.3 | Passed | Skipped | Unit seconds |
| --- | ---: | ---: | ---: |
| `scripts/server-test.sh` | 332 | 19 | 203.046 |
| `scripts/server-test.sh --train` | 351 | 0 | 281.159 |

Both runs passed clean installation, 52/52 cases, 5/5 rules, conflict recovery and fast-forward.
The CPU runner used torch 2.15.0+cpu. Ruff 0.17.0, ShellCheck and mypy 1.19.1 passed, with 28
Python source files checked by mypy using `--ignore-missing-imports`. A separate empty environment
installed the 36-member 0.9.1 wheel with no dependencies or package index. The wheel digest,
log digests, exact CLI steps and per-plan totals are in the machine record.

| Public plan | Sequences | Attempts | Accepted | Refused | Oracle errors | Mismatches |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| SaaS billing | 10,000 | 30,900 | 17,816 | 13,084 | 0 | 0 |
| Chargebacks | 10,000 | 30,000 | 11,514 | 18,486 | 0 | 0 |
| Clinical intake | 10,000 | 30,000 | 9,529 | 20,471 | 0 | 0 |
| Production change | 10,000 | 30,000 | 11,354 | 18,646 | 0 | 0 |

All four plans returned zero LLM cost. The shadow input recorded two violations and 17,500
attempted USD cents in three calls over two sessions. The six-file historical receipt fixture
rejected all 17,520 single-bit changes by checking a pinned manifest before verification. These
counts reproduce the earlier CI record on the baseline. This test does not run a Steiner binary.

To repeat on a clean revision, run `nice -n 10 scripts/acceptance-snapshot.sh` on a suitable
disposable host with the required resource checks. It builds from that revision, writes a summary
to stdout, and removes only its private temporary directory. The script combines the two acceptance
commands and the separate installed-wheel checks used for H1.

## H2 · Durable ledger

[Shared conformance](docs/h2-contract.json) passed all ten required scenarios on both engines.
[Stateful testing](docs/h2-stateful.json) checked 60,082 persisted transitions against an independent
reference. See [transaction semantics](TRANSACTION_SEMANTICS.md) for failure handling and limits.

## H3 · Policy compiler

[Policy specification and limits](POLICY_SPEC.md) cover JSON, YAML, semantic diffs, integer and SMT
witnesses, state transitions and retrospective findings. Fifteen parser, CLI, solver and replay tests
passed. The two refund formats had one canonical digest. All three example files passed the schema.
The three-call cap and rolling-window witnesses also replayed against SQLite.

## H4 and H5 · Authentication and interception

[Identity tests](docs/h4-principals.json) passed all 13 cases. The
[transport matrix](docs/h5-transports.json) paired a permitted and a refused proposal in
all 42 client and mode combinations. The [fault matrix](docs/h5-faults.json) passed all nine
cases. No unknown outcome was treated as proof of non-execution. The
[interception regression run](docs/h5-tests.json) covered 45 tests including the identity cases.
See [interception](docs/interception.md) for the exact assumptions.

## H6 · Obligations and routing

All [28 backend workflow checks](docs/h6-workflows.json) passed. The [route table](docs/h6-routes.json)
records 144 decisions and their synthetic costs. All uncertain signals routed to reconciliation.
The transaction contract documents the trusted stable invoice IDs and the limits of cost accounting.

## H7 · Evidence and linked verification

The [receipt campaign](docs/h7-evidence.json) verified 36 inclusion proofs across eight prefixes
with five trusted keys. It rejected every single-bit mutation of the selected authorization
(7,328), execution (8,776) and checkpoint (4,272). Other envelopes were outside that sweep.

The [cross-repository run](docs/steiner-chain.json) used a real static Steiner binary, a signed
synthetic scope, a durable SQLite reservation and a local settlement journal. Both Steiner
verifiers checked the read. Graft checked the linked authorization and confirmation. Changing
one signature bit per file broke each of the three chains. No payment provider was contacted.

From this checkout with Graft dependencies installed, use a fresh output directory each time.
The binary and Python verifier come from the separate Steiner RC checkout. Keys are ephemeral.

```bash
mkdir -p .graft-scratch
TMPDIR="$PWD/.graft-scratch" nice -n 10 python3 -B -m scripts.steiner_chain \
  --binary ~/steiner/dist/steiner-linux-x86_64-musl \
  --verifier ~/steiner/verify/verify_receipt.py --out .graft-scratch/live
```

## Remaining release work

H8 needs four complete vertical packs with concurrent acceptance tests. H9 needs integrated
Studio and ASGI and DOM coverage. H10 needs latency distributions and clean full acceptance,
training, typing and wheel checks at the final revision. H1 counts apply only to the baseline.
Keep production enforcement and release publication on hold.

## Earlier working tree note · 13 December 2026

The following log describes inherited, uncommitted experiments and their original limits.
Its host readings and provisional milestone numbers are historical. The new results above
supersede the old suite status.


13 December 2026 · Local development branch `feat/graft-v1-autonomous`

**Current decision — hold production release.** The working tree includes source changes, documentation
and demonstrations. The starting and ending committed HEAD is `bf68e713ff97dacc0bf6149e38c7c3ccdfc3ec96`.
The checkout is shallow. No work was committed or pushed. The checked historical branch and tag
relationships are recorded in [the baseline](docs/h1-baseline.json).

### H0 host observation

| Observation | Result |
|---|---|
| Available local bytes at entry | 4,007,751,680 |
| Available local bytes at the final workload check | 3,996,155,904 |
| RAM available at that check | 6,732,279,808 bytes |
| Swap available | 98,304 bytes |
| Visible build commands at that check | None among monitored process names |
| Suites | Blocked below 4,500,000,000 bytes |
| Builds and benchmarks | Blocked below 8,000,000,000 bytes |
| Original files removed or moved | None |
| Reclaimed capacity | 0 GB |

The checkout initially occupied 6.4 MiB and contained no eligible dependency cache or old scratch.
The earlier 34.89 GB assessment covers resources outside the checkout, including potential rollback
images. The host-wide Borg tooling sits outside this run's scope. There was no remote restore attempt,
archive retirement or change to other projects. Disposable data and prebuilt tools were kept in
`.graft-scratch/` and cleaned up. The free-space readings reflect a shared filesystem.

### Previous plan

| Work | Current result | Remaining work |
|---|---|---|
| H1 | Reconciled historical CI logs and reproduced the development-certificate comparison | Fresh clean installs and historical workflow reruns |
| H2 | [Ledger](graft/ledger.py) for SQLite and PostgreSQL, idempotency, expiry, CAS, reconciliation, tenant isolation, event history | Full ten-scenario contract on both backends and failure drills |
| H3 | [Compiler](POLICY_SPEC.md), schema, diffs, migration proposals, integer and optional SMT witnesses | Broader formal fragments, conflict analysis and mutation measurements |
| H4–H5 | Signed service requests, six principals, scopes, approval, rate and replay checks, MCP, REST, SDK and Node adapter | Enterprise identity federation, multi-client transport and deployment validation |
| H6–H7 | Persistent obligation states, gated closure, deterministic routing, atomic cost holds and retry accounting | Independent workflow adapters and measured routing comparisons |
| H8 | Dual Ed25519 evidence, Merkle batch, [independent verifier](examples/verify-chain.mjs), Steiner read linkage | Historical tamper extension, selective disclosure and lifecycle drills |
| H9–H11 | [12 synthetic scenarios](USE_CASES.md), two-worker and lost-response experiments, [Studio](docs/assets/graft-studio.png) | Individual industry integrations and complete recording sets |
| H12 | Added 27 test methods across two modules, including 12 shared backend contracts, plus a bounded state model | Gated execution, mutation counts and large adverse workloads |
| H13 | Preserved the original registration and independent-data hold | Independent data and authenticated budget controls |
| H14 | [Gated profile](scripts/measure_governance.py) for three SQLite modes and three worker counts | Actual percentiles, component timing, extended database matrix |
| H15–H17 | [Quickstart](docs/enterprise-quickstart.md), [trust model](THREAT_MODEL.md), [commercial evaluation](ENTERPRISE_READINESS.md), local /pilot presentation | Clean distribution checks, onboarding measurement, video and external review |
| H18 | Job gates and local cleanup wrapper, lint, type checks, selected static security rules | Full CI, dependency and secret review, packaging, off-host archive acceptance |

### What ran previously

- SQLite billing demonstration, isolated PostgreSQL race with TCP disabled, SQLite procurement race
  and lost-response reconciliation. See the [archived results and limitations](https://github.com/Csabesz1130/graft.sh/blob/48a57b8664620b052a422e4cfd7881eae0d95e84/CLAIMS.md).
- Integer and Z3 split-payment demonstrations, original development certificate reconciliation,
  synthetic compute accounting, linked Steiner demonstration and cross-runtime evidence verification.
- Studio loopback API and DOM review. A single static browser capture showed three decisions.
  The page width matched the viewport at 1280, 768 and 390 CSS pixels. A DOM walkthrough also reached
  the final $50 balance on /pilot. No browser video encoding ran.
- Ruff 0.14.10 checked the changed Python sources. Ruff security rules passed on the changed application
  modules. Mypy 1.19.1 passed across 39 source files with missing optional imports ignored.
  JavaScript and shell syntax checks, a loopback JSON-RPC ping and Git whitespace checks passed.
- **No new suite results.** Zero suite cases ran. Pass, failure and skip totals are unavailable.
  The unit suite, clean-install workflow, trainer workflow, bounded model campaign, large audits,
  wheel build, performance profiles and live blind trial were not executed. No paid API charges
  were incurred by this work.

The next acceptance step is the gated backend and regression contract in
[the validation protocol](BENCHMARK_PROTOCOL.md). See [transaction recovery](TRANSACTION_SEMANTICS.md)
and [release criteria](RELEASE_GATES.md) before considering any production integration.
