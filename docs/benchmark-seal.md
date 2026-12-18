# Frozen benchmark files

The reference commit is [v0.9.2](https://github.com/Csabesz1130/graft.sh/tree/ff4b28ba0b206a0cf4027c358175521fb56f131f).
The [SHA-256 manifest](../BENCHMARK_SEAL.sha256) covers 60 files.

* All 25 files in `examples/saas-billing-ops-blind60/` are frozen, including the sandbox, scoring script,
  certificates and results.
* The original billing and support-ledger inputs, compiled cases, rules, formats, project settings
  and builders are frozen along with the development billing sandbox and ledger predictions.
* The original `tests/test_saas_billing.py` checks sandbox equality and replays all 124 billing references.
  Keep that file intact. Put new tests in a separate module.

To verify a clean checkout from the repository root, run

```sh
sha256sum --strict -c BENCHMARK_SEAL.sha256
python3 -I scripts/check_benchmark_seal.py HEAD
```

The first command checks the listed files on disk. The second reads committed Git objects directly,
checks the manifest against its pinned digest and rejects missing, extra, renamed, symlinked and executable
files under the frozen paths. It ignores uncommitted changes. To check a candidate without running its code,
use the verifier on a trusted branch and replace `HEAD` with the candidate commit ID.

The **Frozen benchmarks** workflow job checks branch pushes and pull request merges. Where GitHub permits
`pull_request_target`, **Frozen benchmarks (trusted)** also checks the proposed head with the default branch's
workflow and verifier. It never checks out the proposed head. Repository administrators must require status
checks and [code owner](../.github/CODEOWNERS) review on the protected branch for these checks to block merges.
A workflow committed on a branch cannot stop someone with permission to bypass those rules.

Use a new directory for changed policies, examples or fresh holdouts. Keep preregistrations and later evidence
outside frozen paths. These hashes establish file identity. They cannot establish that an author never saw the
cases, that an evaluation ran once, or that a model received no additional hints from the surrounding harness.
