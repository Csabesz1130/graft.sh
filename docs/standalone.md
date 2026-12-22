# Graft on your machine

Graft lets you try an agent action against a policy, verify the record of a transaction and
rerun behavioral tests when you switch models. The Python package contains the CLI, the library,
the Studio interface and offline examples. An application can use the library directly without a UI.

## Choose your installation

Install the release with Python 3.11 or newer.

```sh
python3 -m venv ~/.venvs/graft
. ~/.venvs/graft/bin/activate
python3 -m pip install 'graft-sh[product] @ https://github.com/Csabesz1130/graft.sh/releases/download/v0.10.0/graft_sh-0.10.0-py3-none-any.whl#sha256=ee95b4cb63f4e995b33e46b17589f7925213bab9c1291ee6dbd3dd208d8ba1df'
python3 -m pip check
graft --version
graft doctor
```

To work on graft itself, run `python3 -m pip install '.[product]'` from the root of a checkout instead.

The [standalone workflow](https://github.com/Csabesz1130/graft.sh/actions/workflows/product.yml)
also builds a wheel from a source distribution. To install a downloaded workflow artifact without a
checkout, unpack it into an empty directory and activate a fresh virtual environment. From that directory
run the following commands on Linux.

```sh
sha256sum -c SHA256SUMS
wheel=$(find "$PWD" -maxdepth 1 -name 'graft_sh-*.whl' -print)
python3 -m pip install "graft-sh[product] @ file://$wheel"
python3 -m pip check
graft --version
```

Use the workflow run and commit to identify a trusted build. The checksums supplied in the archive
detect corruption. They cannot establish its origin on their own. Development snapshots can share
a version, so use a fresh environment when comparing branches.

| Extra | What it provides |
|---|---|
| none | Core CLI, policy evaluation on JSON, model verification and rebase against compatible endpoints |
| `product` | Studio, signatures, IFC, PayGuard, SymGrad, Z3, YAML, HTTP, PostgreSQL and CPU matrix export |
| `all` | Product plus local training and the optional Modal client |

Use `graft doctor` to inspect available modules and disk space. Check the installed dependency versions
with `python3 -m pip check`. The operating system, database and any model weights or credentials you choose
to use remain under your control. No payment account, model provider or cloud project is required for the
examples below.

## Follow a refund through Studio

Run `graft studio` and open the printed loopback address. Start with **Clean read**. Select **IFC
decision** to inspect the approved inputs. The simulated provider receives one request.

![A signed input and approval lead to a single confirmed synthetic refund in Graft Studio](assets/graft-studio.png)

Select **Inject email**. The session now includes an untrusted external input. The refund is denied
before a reservation. The provider counter reads zero. Select **Step-up** to try a fresh approval bound
to the changed context. Choose **Timeout** for a separate exercise in payment recovery.

[See the mobile view of the denial](assets/graft-mobile.png) · [Read the full walkthrough](observatory.md)

## Reproduce the decision from a terminal

Stop Studio with Ctrl+C. Work outside the checkout so the sample data comes from the installed package.
The destination of `graft samples` must be new. A second call cannot overwrite your edits.

```sh
work=$(mktemp -d)
cd "$work"
graft samples examples
approved=baa16f94b67a6b7a6153b8f46ff6abf069b27582d080e083cc6c9c1cafa85488
graft check-rails examples/rails/compiled.json --approved-sha256 "$approved" examples/rails/cash.json
graft check-rails examples/rails/compiled.json --approved-sha256 "$approved" examples/rails/credit.json
```

The first request passes. The second exits 1 with `cash-first` because the invoice is inside the
cash-refund window. The [approved rails](rails.md) example checks a request without issuing a refund.
For your own data, provision the expected digest through a separate approval channel.

| Next exercise | What to inspect |
|---|---|
| `graft studio --view refunds` | Review two refunds whose combined amount exceeds the original cap by one cent |
| `graft simulate billing --experiment race` | Check how concurrent requests share a reservation limit |
| `graft audit-policy examples/billing-policy --count 100` | Compare a trusted Python sandbox with a deterministic test oracle |
| `graft simulate billing --experiment lost-reply --export proof` | Follow a provider timeout through reconciliation, then [verify the chain](observatory.md) |
| `python3 examples/protect-your-tool/app.py` | Lose a provider's reply, repeat the refund, restart and reconcile. Then [use your own function](../examples/protect-your-tool/README.md) |
| `graft studio --view store` | Let a visiting agent [shop within a customer's limit](observatory.md) |
| `graft policy validate examples/refund-policy.yaml` | Check a policy, [try it on one request](../POLICY_SPEC.md#try-a-policy-on-one-request), then [propose a tighter one](symgrad.md) |
| `python3 -m graft.nullspace --export ./toy-adapter` | Export a [synthetic adapter](nullspace.md) with the CPU matrix solver |

## Connect your application

**[Protect your own tool](../examples/protect-your-tool/README.md)** first. It puts one Python function behind a policy,
a ledger and a business key in one process, and shows a lost reply, a repeat, a restart and a reconcile offline.
The steps below cover larger setups, where the policy owner, the callers and the provider are separate services.

1. Rehearse with [offline replay](guard.md). Use data-only policies for external inputs. A sandbox is
   executable Python and requires trusted, reviewed code. Live shadow mode forwards calls.
2. Set up [service identity](../THREAT_MODEL.md), the [gateway](interception.md) and a durable
   [reservation ledger](../TRANSACTION_SEMANTICS.md). Restrict direct access to downstream providers.
3. Configure the [read policy](ifc.md) and [payment limits](payguard.md) appropriate to the application.
   The caller supplies the real provider integration. Keep signing keys outside model-controlled inputs.
4. Compare proposed changes with [reviewed decisions](policy-audit.md). Treat a generated policy overlay
   as a candidate for review. Bounded solver results apply to the modelled rules and bound.
5. To switch models, record your expected behavior, [rebase](user-guide.md) and check the new
   deployment against a certificate signed by a trusted key.

The examples are simulations. The [historical billing measurements](../examples/saas-billing-ops-blind60/RESULTS.md)
describe specific earlier configurations. They do not measure this build or predict the error rate of your service.
