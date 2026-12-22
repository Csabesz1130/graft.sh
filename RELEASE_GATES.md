# Release gates

**Hold v1.0-rc1.** The branch builds 1.0.0.dev1. Publication and production enforcement remain on hold.

| Gate | Decision | Evidence |
|---|---|---|
| A Deterministic engineering | Public checks passed | [Final job](https://github.com/Csabesz1130/graft.sh/actions/runs/51056100856/job/157640217038) on `3f915c0` passed the clean wheel install, browser checks, both SQL contracts, type and lint checks and both public acceptance commands. [First run](docs/acceptance-de66747.json) found 34 mypy errors in nine files. |
| B Supervised shadow | Disconnected only | Two of three historical shadow calls violated policy. Attempted exposure was $175. No loss or saving was measured ([limits](CLAIMS.md)). |
| C Distributed enforcement | Partial | Tested races serialized and a crashed reservation persisted. Stateful check was SQLite only. No external exactly-once, distributed failover, identity federation or operator-write proof ([limits](CLAIMS.md)). |
| D Cryptographic evidence | Partial | [Steiner and Graft](docs/steiner-chain.json) verified the chain. One signature bit was flipped per receipt. All three changes were rejected. Trust keys were local to this exercise. |
| E Independent science | Hold | The historical 24-case paired comparison gave p = 0.34375. There is no new independent estimate ([limits](CLAIMS.md)). |
| F Production | Hold | The live binary ran on synthetic data without a production adapter. Local synthetic evidence does not establish settlement or production guarantees ([limits](CLAIMS.md)). |

Both public acceptance commands `scripts/server-test.sh` and `scripts/server-test.sh --train` omit two sealed billing checks. See [the explicit exclusions](scripts/server_checks.py). The missing checks have no result. Default acceptance still requires both.

### Installed wheel and acceptance

[Machine record](docs/acceptance-3f915c0.json) · [Initial job](https://github.com/Csabesz1130/graft.sh/actions/runs/51054491403/job/157634706196)

| Check | Passed | Skipped | Test seconds |
|---|---:|---:|---:|
| postgres_contract | 17 | 0 | 1.849 |
| postgres_v2 | 33 | 0 | 3.693 |
| portfolio | 7 | 0 | 0.442 |
| baseline | 674 | 19 | 95.109 |
| train | 693 | 0 | 158.823 |

The checks overlap. Mypy found no issues in 70 source files with `--ignore-missing-imports`. Chromium exercised 56 layouts across 7 widths with 0 external requests and 0 page errors. The isolated portfolio tests used synthetic providers and two SQLite workers. The PostgreSQL contracts are separate.

### Warm component latency

Both Linux runs used 50 warmup calls followed by 500 measured calls per operation. All values are microseconds. The authorization measurement covers compiled rule evaluation only. The receipt measurement covers one authorization signature. No end-to-end service latency or SLA is established.

| Source | Component | p50 | p95 | p99 | Maximum |
|---|---|---:|---:|---:|---:|
| [de66747](docs/latency.json) | ledger_reserve | 1655.708 | 2744.042 | 7870.437 | 23885.264 |
| [de66747](docs/latency.json) | rule_evaluate_allow | 1.242 | 1.342 | 1.553 | 14.412 |
| [de66747](docs/latency.json) | signer_issue | 59.569 | 66.924 | 68.754 | 73.120 |
| [3f915c0](docs/latency-3f915c0.json) | ledger_reserve | 1909.054 | 2260.491 | 2590.104 | 3644.063 |
| [3f915c0](docs/latency-3f915c0.json) | rule_evaluate_allow | 1.583 | 1.683 | 1.997 | 18.123 |
| [3f915c0](docs/latency-3f915c0.json) | signer_issue | 79.719 | 93.305 | 97.694 | 107.862 |

## 10-minute operator checklist

- [ ] Open both job links and confirm the tested revision, mypy results and trainer counts.
- [ ] Keep release tags on hold until the outstanding gates have independent evidence.
- [ ] Confirm both acceptance commands still omit the two sealed billing checks.
- [ ] Check latency units, 500 samples and the scope of each component before quoting any number.
- [ ] Confirm Steiner scope is synthetic and local with no payment.
- [ ] Keep B shadow disconnected and C, D partial, with E and F on hold.
- [ ] Record unresolved blockers for the next engineering review.
