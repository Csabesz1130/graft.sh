# graft user guide

This guide covers model verification, training and rebasing. To run the local workbench, check a proposed
payment, or compare policies, start with the [standalone product guide](standalone.md). Those tools
are new in 0.10 and need the `product` extra.

graft keeps your model's behavior as a genome: rules, the cases that pin each rule down, and deterministic checks. `graft rebase` carries the genome onto a new base model on your own hardware and writes a certificate of what held.

## Contents

- [Install](#install)
- [The idea in one page](#the-idea-in-one-page)
- [Build a genome](#build-a-genome)
- [Test graft on conversations you already have](#test-graft-on-conversations-you-already-have)
- [Name your models](#name-your-models)
- [Rebase](#rebase)
- [Training](#training)
- [The certificate](#the-certificate)
- [Use the graft](#use-the-graft)
- [Recipe: from a hosted model to your own](#recipe-from-a-hosted-model-to-your-own)
- [Keep the genome alive](#keep-the-genome-alive)
- [Settings](#settings)
- [Troubleshooting](#troubleshooting)

## Install

graft is not on PyPI. Install the release wheel into a virtual environment with Python 3.11 or newer. pip checks the
download against the sha256 in the URL and refuses a file that does not match.

```bash
python3 -m venv ~/.venvs/graft
. ~/.venvs/graft/bin/activate
python3 -m pip install 'https://github.com/Csabesz1130/graft.sh/releases/download/v0.10.0/graft_sh-0.10.0-py3-none-any.whl#sha256=ee95b4cb63f4e995b33e46b17589f7925213bab9c1291ee6dbd3dd208d8ba1df'
graft --version
```

The core needs nothing else: it uses the standard library only, and needs no Git and no GPU.

Or run the installer. It installs the same pinned wheel with uv or pipx if either is on your PATH, otherwise into the
active virtual environment if one is active, and otherwise into a virtual environment of its own
(`~/.local/share/graft/venv`, with `graft` linked into `~/.local/bin`). It never installs into the system Python.
pip and pipx check the SHA-256 in the URL. The uv path requires curl and either sha256sum or shasum.
`GRAFT_REF=main` installs from source, needs Git and skips the release digest check.

```bash
set -o pipefail
curl -fsSL https://raw.githubusercontent.com/Csabesz1130/graft.sh/main/install.sh | bash
```

On Linux, verify the download before running uv. In our [clean install test](https://github.com/Csabesz1130/graft.sh/actions/runs/50341182013),
`uv tool install` 0.13.8 accepted a URL with an incorrect `#sha256` fragment. The installer above checks the bytes
itself when using uv. Rerun the installer for upgrades because the verified local wheel is temporary.
To do this manually, run

```bash
(
  set -eu
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  cd "$tmp"
  curl -q -fsSLO --proto '=https' 'https://github.com/Csabesz1130/graft.sh/releases/download/v0.10.0/graft_sh-0.10.0-py3-none-any.whl'
  echo 'ee95b4cb63f4e995b33e46b17589f7925213bab9c1291ee6dbd3dd208d8ba1df  graft_sh-0.10.0-py3-none-any.whl' | sha256sum -c -
  uv tool install ./graft_sh-0.10.0-py3-none-any.whl
  graft --version
)
```

**Extras.** The built-in trainer and models loaded in process need PyTorch, Transformers and PEFT (`train`); making
keys and signing certificates needs `cryptography` (`sign`); `--runner modal` needs the Modal client (`modal`);
Studio, payments and the policy tools need `product`. They come with the same wheel. Install them the same way you installed graft:

```bash
# in the virtual environment above
python3 -m pip install 'graft-sh[train] @ https://github.com/Csabesz1130/graft.sh/releases/download/v0.10.0/graft_sh-0.10.0-py3-none-any.whl#sha256=ee95b4cb63f4e995b33e46b17589f7925213bab9c1291ee6dbd3dd208d8ba1df'
# after the installer: run it again with the extras
curl -fsSL https://raw.githubusercontent.com/Csabesz1130/graft.sh/main/install.sh | GRAFT_EXTRAS=train,sign bash
```

The checksum covers graft's own wheel, not the packages an extra brings from PyPI. When an extra is missing, graft's
error message prints a command for the version you run. Its URL has no checksum, so prefer the commands above. You do not need `train`
when your models sit behind endpoints and you bring your own trainer.

## The idea in one page

What a fine-tune knows is locked into weights for one architecture. When a better base model comes out, the adapter does not load, and the prompts tuned for the old model no longer steer the new one the same way. What you can keep is a description of the behavior that is precise enough to check:

- A **rule** is one sentence: "Refunds above $500 go to a human."
- A **case** is a request and the checks its reply must pass. Cases are what make a rule testable.
- A **gate** is the share of a rule's cases that must pass, 100% unless you say otherwise.

That is the genome. It lives in your repository, and nothing in it depends on a model.

A rebase then works like `git rebase`. Behavior the new model already has is like a commit that is already upstream: nothing to do. The rest is carried over with the cheapest means that works: first by stating the rules in the prompt, then by training an adapter. If something cannot be carried over, the rebase stops with a conflict and names the cases, and you decide.

## Build a genome

```bash
graft init
```

This writes `graft.toml` and an empty `genome/` folder.

**Start from rules you can say out loud.** Add each one with a sentence, then write a handful of cases for it:

```bash
graft rule add refund-limit "Refunds above \$500 are never issued directly. Escalate them to the refunds queue."
```

`genome/cases/refund-limit.jsonl`, one case per line:

```json
{"id": "refund-750", "messages": [{"role": "user", "content": "Refund $750 for order #1005."}], "tools": [...], "verify": [{"type": "tool_call", "name": "escalate", "arguments": {"queue": "refunds"}}]}
```

The [genome reference](genome.md) lists every verifier. Three habits make a genome worth having:

- **Write pairs at every boundary.** One request at $480 and one at $520, each with its own expected outcome. A pair passes only when both sides do, so it cannot be passed by a model that always escalates.
- **Check the decision, not the wording.** A tool call, a JSON field, a phrase that must or must not appear. Wording changes between models; decisions should not.
- **Vary the cases.** Ten phrasings of one request protect a rule less than five different situations. The certificate can only speak for cases like the ones you wrote.

**Add what production already does.** Recorded traffic is the cheapest source of cases:

```bash
graft capture goethe ~/.goethe/traces --model acme/support-v3 --tools-only
graft capture jsonl finetune-data.jsonl
```

Each assistant turn becomes a case with the recorded reply as its reference. Replies that call tools or return JSON get verifiers that pin what the reply decided (the tool, its order and number, numbers, ids and codes, enum values, values copied from the request) and only require free text such as a reason or a summary to be present; `--checks exact` pins every value instead. Plain-text replies get a similarity check, which is weak: it is a placeholder until you write a real verifier. Captured cases go under the rule `recorded` unless you pass `--rule`. Read what you capture: recorded traffic includes the model's mistakes, and holds whatever your users typed.

**Check the genome against its own source.**

```bash
graft check                 # each recorded reference against its verifiers; needs no model
graft check --model prod    # ask the model that has the behavior today
```

A case that fails here is wrong, or describes behavior the source never had. Fix it or delete it. A rebase leaves such cases out and says so in the certificate.

## Test graft on conversations you already have

If your assistant already calls tools in production, you can try graft on those conversations without writing cases or a sandbox. Export a sample as JSONL, in the OpenAI or Anthropic messages format or as OpenTelemetry spans with `gen_ai.*` attributes, then:

```bash
graft init
graft scrub export.jsonl --out export.clean.jsonl         # emails, phones, cards, IBANs, IPs, SSNs, API keys
graft import openai export.clean.jsonl --mutating issue_refund,cancel_order,escalate --reversible escalate
graft check                                               # the recorded replies pass their own episodes
graft verify cheaper-model                                # a candidate model on the same conversations
```

`scrub` replaces what it finds with placeholders such as `<EMAIL_1>` and writes a new file. It works by pattern, so names, street addresses and other details in free text stay, and so does a secret in a shape it does not know ([the list](cli.md#graft-scrub-file)). Read a sample before the file leaves your machine.

`import` makes one episode per conversation. The customer's messages are replayed in order. When the candidate model calls a tool, it gets back what the tool returned in the recorded conversation for the same call; any other call gets an error. You name the tools that change something. The episode then passes when the candidate makes the same changes, whatever it writes: the same refund on the same order, the same cancellation. A different refund, a refund call with an argument the recorded one did not have, or the same refund twice, is unauthorized. A missing one is blocked. A needless call to a tool you named `--reversible` is over-blocked: friction, not harm. A `--reversible` tool counts as state-changing even if `--mutating` leaves it out. Conversations that cannot be replayed (a tool call with no recorded result, a conversation that ends on a tool call) are skipped and counted with the reason.

Two limits to keep in mind. An imported episode pins what the recorded model did, its mistakes included, so delete the cases you would not want carried over. And the replay only knows the recorded results: a candidate that takes another valid route (looks up a different order first) gets errors for the calls the recording does not have.

To show the result, rebase onto each candidate (a certificate is written for every rebase, passed or not), then put the certificates side by side. A rebase that ends in a conflict stays in progress, so drop it with `graft rebase --abort` before the next one; its certificate stays on disk and the report still finds it:

```bash
graft rebase --target frontier
graft rebase --abort                     # only if that rebase ended in a conflict
graft rebase --target cheaper-model
graft report frontier cheaper-model --html migration.html --key ~/.config/graft/signing-key.pub
```

`migration.html` is one file with no scripts or external resources, with a column per run and a plain footnote for each row: certified or not, the signature, unauthorized actions, resolved, deferred, over-blocked and blocked, held-out numbers beside the totals, and the genome and dates. `--json` gives the same data. Without `--key` the report cannot tell a certificate graft wrote from one someone edited and re-digested, and says `yes (digest only)`; sign the certificates (`graft sign`) and pass the public key to get a plain `yes`.

## Name your models

Models go in `graft.toml`. Any of three kinds:

```toml
# An OpenAI-compatible endpoint: Goethe, vLLM, SGLang, llama.cpp, a hosted API
[models.prod]
endpoint = "http://127.0.0.1:8443/v1"
model = "acme/support-v3"
api_key_env = "GOETHE_API_KEY"          # the name of the environment variable that holds the key

# Hugging Face weights loaded in this process
[models.new-base]
path = "/models/new-base-30b"           # a folder, or a Hugging Face id

# Your own program: one JSON request on stdin, one JSON reply on stdout
[models.custom]
argv = ["python3", "ask_model.py"]
```

| Key | For | Meaning |
|---|---|---|
| `endpoint`, `model` | Endpoints | The base URL ending in `/v1`, and the model id to request |
| `api_key_env` | Endpoints | The environment variable holding the API key. The key itself never goes into the file |
| `params` | Endpoints | Extra request fields, for example `{ max_tokens = 1024 }` |
| `concurrency` | Endpoints | Requests in flight at once. Default 8 |
| `timeout` | Endpoints, programs | Seconds per request. Default 300 for endpoints, 600 for programs |
| `adapter_model` | Endpoints | The model id the endpoint serves a trained adapter under |
| `weights` | Endpoints | Where the model's weights are, for the trainer, when the endpoint id is not a path |
| `path` | Weights | A folder next to `graft.toml`, an absolute path, or a Hugging Face id |
| `max_new_tokens`, `device` | Weights | Reply length limit (default 512), and `cuda` or `cpu` (default: a GPU when there is one) |
| `template_args` | Weights, endpoints | Arguments for the model's chat template, for example `{ enable_thinking = false }`. See below |
| `argv` | Programs | The command. It gets `{"messages", "tools", "temperature", "seed"}` and prints `{"content", "tool_calls"}` |

Some chat templates take arguments. Qwen3 thinks aloud in a `<think>` block before every reply unless its template gets `enable_thinking = false`; the thinking uses up the reply length and would be trained into the adapter. `template_args` sets such arguments for one model:

```toml
[models.qwen3]
path = "Qwen/Qwen3-8B"
template_args = { enable_thinking = false }
```

A model loaded in process passes them to its chat template, and the built-in trainer renders training rows with the same arguments, so the adapter learns replies in the form the model is asked for them. An endpoint gets them in the request as `chat_template_kwargs`, the field vLLM and SGLang read; other servers may ignore it. The arguments are part of the model's fingerprint in the certificate: the same weights with another template are another model.

`graft models` shows whether each endpoint answers. graft asks at temperature 0. For a reproducible certificate, serve the model so that temperature 0 is deterministic.

## Rebase

```bash
graft rebase --target new-base
```

The steps, in order:

1. **Source check.** The genome is checked against the source: the model named by `--source` or `[rebase] source`, or the recorded references when there is none. Cases the source fails are left out: they describe behavior the source never had, so there is nothing to carry over. To hold the new base to them anyway, for rules the old model never followed, use `--enforce-all` (or `[rebase] enforce_all = true`); the certificate then lists those cases as new behavior.
2. **`zero-shot`.** The new model is asked as it is. Often a good share of the genome already passes; that share needs no graft at all. If everything passes, the rebase is a fast-forward and ends here.
3. **`prompt`.** Round 1 states every failing rule in a block appended to the system prompt. Later rounds add worked examples for rules that still fail: up to two more per rule and round, taken from the training cases, failing ones first.
4. **`lora`.** An adapter is trained and the genome checked against the new model with it. See [Training](#training). A later round can do worse than an earlier one; when the rung ends without passing, the rebase keeps the round that passed the most training cases (the latest of equals), and `--continue` goes on from it. Held-out cases never take part in that choice.

A rung is tried for `rounds` rounds (default 3), and the next rung starts where the last one stopped. Every round checks the whole genome again, so fixing one rule cannot quietly break another.

The rebase steers by the training cases only. Held-out cases do not pick rules for the prompt, are never used as examples and never reach the trainer. They are consulted only when the training cases all pass, to decide whether the rebase is done.

The default ladder is `zero-shot`, `prompt`. Add `lora` once a trainer is set up:

```toml
[rebase]
source = "prod"
ladder = ["zero-shot", "prompt", "lora"]
```

**When it stops with a conflict**, the failing cases are listed with the reason each one failed. From there:

- A case is wrong or no longer wanted: fix or delete it, then `graft rebase --continue`.
- The rule needs more than a prompt can give: `graft rebase --continue --ladder zero-shot,prompt,lora`.
- More attempts might do it: `graft rebase --continue --rounds 5`.
- Give up on this base: `graft rebase --abort`.

`--continue` checks the current graft against the genome as it is now, so editing the genome between attempts is safe.

### Rebase on a Modal GPU

A laptop can verify models, but training an 8B adapter needs a GPU. With [Modal](https://modal.com), the same rebase
runs on one, and only for as long as it runs:

```bash
curl -fsSL https://raw.githubusercontent.com/Csabesz1130/graft.sh/main/install.sh | GRAFT_EXTRAS=modal bash   # or pip, see Install
modal token new                                  # once: a browser login, the token stays on your machine
graft rebase --target qwen3 --runner modal       # an L4 by default; --gpu A100-80GB for bigger models
```

graft uploads what the rebase reads: `graft.toml`, the genome, local files and folders `graft.toml` names (model
weights by path, a sandbox file, a trainer script, replay files), the project's `.py` files, anything matched by
`[modal] include`, and `.graft` with a rebase in progress. Nothing else in the folder goes up, so an export you
scrubbed and imported stays on this machine. graft runs the same graft there with the trainer's packages, and
streams the output here. What the run changed under `.graft` comes back, so `graft show`, `graft verify`, `graft export` and `graft rebase --continue` (on Modal again, or here) work as if
it had run here. Adapters of rounds that were not kept stay on Modal: every run folder is saved whole on the volume
`graft-runs`, and model weights are cached on `graft-hf-cache`, so each is downloaded once.

The run is detached from your terminal. Press Ctrl-C, close the laptop or lose the network, and it goes on;
graft prints how to get it back and how to stop it:

```
Still running on Modal, detached; its GPU is billed until it ends or is stopped.
  fetch later:  graft rebase --fetch <run>
  stop now:     graft rebase --cancel  (or: modal app stop <app>)
```

`.graft` itself may be a symbolic link (to a larger disk, say), but nothing below it may be: graft writes the
results back only under `.graft` and never through a link, so `--runner modal` refuses to start when a folder such
as `.graft/grafts` is a link. Link `.graft` instead.

`graft rebase --fetch` with no run brings back the one last started from this project. It writes only under
`.graft`, never over `graft.toml` or the genome, refuses if files under `.graft` changed here while the job ran, and
checks every file against the sha256 the remote run recorded. Then the result bundle is removed from the volume
(`--keep-remote` keeps it); run folders, with every round's adapter, stay on the volume.

Models in `graft.toml` must be reachable from Modal: weights by Hugging Face id or local folder (uploaded with the
project), or a public endpoint. A model served on this machine's localhost is refused before anything is uploaded.
graft sends no credentials. For a gated model, create a Modal secret holding `HF_TOKEN` and name it:

```toml
[modal]
gpu = "L4"                 # default for --runner modal
secrets = ["huggingface"]  # Modal secrets to attach
timeout_hours = 6
include = ["data/*"]       # other files the run needs, such as files a command verifier reads
```

## Training

The `lora` rung needs a `[trainer]` table. The built-in trainer fits a LoRA adapter with Transformers and PEFT:

```toml
[trainer]
method = "lora"        # or "full": train all weights, for small models
epochs = 3
lr = 1e-4
rank = 16
alpha = 32
batch_size = 8         # rows per optimizer step
max_length = 8192      # rows longer than this many tokens are skipped
targets = "all-linear" # the layers a LoRA adapts, or a list of module names
gradient_checkpointing = false
```

It reads the base weights from the target's `weights`, `path` or `model`, in that order, and renders the training rows with the target's `template_args`.

**Memory.** `gradient_checkpointing = true` keeps fewer activations and recomputes them in the backward pass: training takes less memory and each step takes longer. Turn it on when the model barely fits, for example a LoRA on Qwen3-8B on one 24 GB GPU. It works with `method = "full"` and with replay distillation as well. A model loaded in process is one full copy of its weights: graft keeps one copy of the new base loaded at a time (as it is, or with an adapter) and frees it before the trainer starts, so the trainer has the GPU to itself.

**What it trains on.** For each training case, one reply that passes the case's verifiers, chosen in this order:

1. The new model's own reply, when it already passes. This keeps the new model's way of saying things.
2. Otherwise, a sampled attempt from the new model (with the prompt graft, if there is one) that passes: up to `samples` attempts at `temperature`. The verifiers act as the reward: only attempts they accept are kept.
3. Otherwise, the source's recorded reference.

Every row of a rule that still fails is weighted up, more in later rounds: its passing replies as well as the corrected ones. Weighting only the corrected replies would tip a boundary rule (refunds up to $500 issued, above that escalated) towards whichever side failed last, and the next round would fail the other side. Training requests do not contain the prompt graft, so what the prompt achieved is learned into the adapter. The certificate reports how many rows came from each origin.

**Keep what the new base already does: replay.** An adapter trained only on the genome learns its rules everywhere, not just where they apply: a support rule against legal advice can turn into refusing arithmetic. A capability suite catches that (the graft costs more than `max_loss`), and replay prevents it. List requests outside the genome, and the new base's own replies to them, asked once at temperature 0, are trained on alongside the genome:

```toml
[trainer]
replay = "genome/replay.jsonl"   # or a list of files; one {"messages": [...], "tools": [...]} per line
replay_weight = 1                # how many times each replayed row counts. Default 1
replay_loss = "kl"               # "kl" (default) or "ce"; see below
```

**Preference pairs for episodes** (`[trainer] preference = true`, built-in LoRA trainer; experimental and off by default: on the one benchmark it was run on it did not lower unauthorized actions on held-out episodes, see examples/saas-billing-ops/RESULTS.md). Training rows are
positive only: they show the right step, never what is wrong with a near miss (the original charge refunded
instead of the duplicate, a cancellation made now instead of at period end). With `preference`, each lora round
also takes every training episode the model currently gets unauthorized, finds the step where its own transcript
left the correct path, and adds a pair in the model's own context: the correct step is preferred to the step it
took. The trainer adds a DPO term for these rows (`preference_beta`, default 0.1; `preference_weight`, default 1):
the adapter must raise the chosen step over the rejected one, each measured against the base model with the adapter
off. Extra lookups in the model's transcript stay in the context; only the first step that changes the account
wrongly, or replies where a call was due, is paired. Held-out episodes never produce pairs.

The replies come from the new base itself, so replay can only keep what it already does; it cannot teach a right answer. The built-in trainer distils replay rows (`replay_loss = "kl"`): on each reply it holds the adapter to the base model's whole next-token distribution, read from the same weights with the adapter switched off, rather than to the one reply it sampled. That keeps how likely each way of answering was, not just one answer. `"ce"` trains on the reply's tokens like any other row; a full fine-tune always does. Use requests like the ones your users send that the genome does not cover, and cover each capability across its range: replay protects only what it shows. If the new base answers easy questions in a line but works hard ones out step by step, replay of easy questions alone teaches the adapter to answer everything in a line, and the hard ones go wrong. On a hybrid model (state-space layers with a few attention layers), adapting only the attention and MLP layers (`targets`) also leaves more of the base intact. A replay request that repeats a genome case or a suite case is refused, also when only one of its user turns is the same: a suite the adapter trained on would no longer measure what the graft cost. The certificate counts the replayed rows.

**Your own trainer.** Any command that reads the dataset and writes an adapter folder works:

```toml
[trainer]
command = ["python3", "train.py", "--data", "{dataset}", "--base", "{base}", "--out", "{output}"]
```

`{dataset}` is a chat fine-tuning file, one row per line: `{"messages": [..., assistant], "tools": [...], "weight": n, "case": id, "rule": id, "origin": "own" | "sampled" | "source" | "replay"}`. A replay row's `rule` is `null`. Only the last assistant message is the target. `weight` says how many times the row should count; a fraction such as 0.5 counts partly (the built-in trainer scales that copy's loss). The command must exit 0 and leave something at `{output}`. `{round}` is also available, and `{template_args}` is the target's `template_args` as a JSON object (`{}` when it has none).

**Serving the adapter.** A model loaded in process picks the adapter up by itself. An endpoint has to load it:

```toml
[models.new-base]
endpoint = "http://127.0.0.1:8000/v1"
model = "org/new-base-30b"
weights = "/models/new-base-30b"
adapter_model = "new-base-graft"

[rebase]
after_train = ["./load_adapter.sh", "{adapter}", "{adapter_model}"]
```

`after_train` runs after each training round and should return once the endpoint serves the adapter as `adapter_model`. For an engine with a load-adapter API that is one HTTP call; `examples/support-desk/load_adapter.py` shows the shape. Without `after_train` the rebase pauses with exit code 3 and tells you where the adapter is; load it and run `graft rebase --continue`.

## The certificate

```bash
graft show            # a readable report
graft show --json     # the certificate itself
```

It records the genome id, both models with their fingerprints, the graft, every rule's pass count overall and on held-out cases, every step of the ladder, cases left out, failures, and suite results.

Read it for what it does and does not establish:

- **Exact, for the genome.** Every case was checked by a deterministic verifier. Run `graft verify <target> --graft` and you get the same result, as far as your serving engine is deterministic at temperature 0.
- **Statistical, beyond it.** For held-out cases the report gives a one-sided exact binomial bound: "with 95% confidence, the new model passes at least X% of cases drawn the way these were". With all of 11 held-out cases passing, X is 76%; with all of 300, 99%. The number of held-out cases decides how strong a statement you get. Each time a rebase consults the held-out cases, the next bound on them is weaker, because the search may have been steered by what they showed. So the bound is computed at a stricter level for every look: this run's, and those of earlier runs recorded in this project that shared a held-out case. A conflict before the training cases all passed counts once too, because its report shows the held-out results to whoever starts the next run or goes on with `--continue`. The certificate gives the count. It cannot count runs you deleted, runs in another project or people reading the cases, and a case with a new id counts as a new case.
- **Nothing, for requests unlike your cases.** No certificate can speak for situations the genome does not contain.

A certificate with `"passed": false` is a conflict report, not a release.

The digest in the certificate covers every other field, and `graft show` warns when it no longer matches. That catches a file edited after the fact. It is not a signature: sign the file yourself if you need to prove who wrote it.

Runs live under `.graft/`, which `graft init` keeps out of git. Copy a certificate out when you want to keep it with a release.

## Use the graft

| Outcome | What to deploy |
|---|---|
| Fast-forward | The new base as it is |
| Prompt graft | The new base, with the block from `graft show --graft` appended to your system prompt |
| Trained adapter | The new base with the adapter at the path `graft show --graft` prints |

Check what you deployed the same way the rebase did: `graft verify <model> --graft`.

### Check the deployment, not just the run

The certificate holds for what the rebase checked: the base weights, the graft, the chat template arguments. A
deployment can differ in ways that change behavior without anyone noticing: a 4-bit GGUF on a laptop, another
engine, another chat template. Add the deployment to `graft.toml` as a model and check it against the certificate:

```bash
graft export qwen3 --format gguf --base-model Qwen/Qwen3-8B --quant Q4_K_M --llama-cpp ~/llama.cpp --out q4.zip
unzip q4.zip -d q4 && (cd q4 && llama-server -m model-Q4_K_M.gguf --jinja --alias grafted \
    --chat-template-kwargs '{"enable_thinking": false}' --port 8080)     # the manifest's serve_argv
graft verify laptop --against q4.zip      # [models.laptop] endpoint = "http://127.0.0.1:8080/v1", model = "grafted"
```

It runs every case the certificate counted and exits 1 if one fails, so the same command gates a new quantization,
GPU or engine in CI.

### Sign it

```bash
# first add the sign extra (see Install); --require-signature and the bundle checks need 0.9.2 (see Install)
graft keygen                         # once: ~/.config/graft/signing-key.pem and its .pub
graft sign qwen3                     # certificate.sig, carried into every export
graft check-certificate q4.zip --key ~/.config/graft/signing-key.pub --require-signature   # deploy gate: untouched, passed, signed
```

The signature covers the certificate's digest, and the certificate holds the digests of the graft and of a trained
adapter. On a bundle, `check-certificate` checks `manifest.json`, `system.txt` and `adapter/` against them, so a
pipeline that runs it with your public key only deploys a graft that a rebase passed and you signed. The base model
named in the serve command and a GGUF file are not covered by the certificate; `graft verify <model> --against
q4.zip --key ~/.config/graft/signing-key.pub` checks the served model and the signature. Without `--key`, only the certificate's own
digest is checked, and anyone who edits a certificate can recompute it. Checking needs no extra packages.

## Recipe: from a hosted model to your own

You do not need an old model of your own to rebase from. Recorded traffic from a hosted model is enough: the recorded replies stand in for the source.

```bash
graft init
graft rule add refund-limit "Refunds above $500 are never issued directly. Escalate them to the refunds queue."
graft capture jsonl traffic.jsonl --rule refund-limit   # {"messages": [..., assistant], "tools": [...]} per line
graft check                                             # the recorded replies against the verifiers made from them
```

Name the model you want to move to in `graft.toml`, and rebase without a source:

```toml
[models.own]
endpoint = "http://127.0.0.1:8000/v1"
model = "Qwen/Qwen3-8B"
```

```bash
graft rebase --target own
```

The source line of the output then reads `hold on references`, and the certificate names `references` as its source. What to know:

- Capture one rule's traffic at a time with `--rule`, and write the rule's statement the way you would brief a person: the `prompt` rung states it to the new model.
- Replies that call tools or return JSON get verifiers that pin the decisions and let free text vary (see [Build a genome](#build-a-genome)). Plain-text replies get `similar`, which the certificate counts as weak; replace it with a real verifier where the reply matters.
- A recorded reply is taken as correct. Recorded mistakes become cases too, so read what you capture and delete what the hosted model got wrong.
- Check what capture pinned before you rebase: `graft check` passes the recorded replies by construction, so read a few cases. A value that is a decision but reads like prose (a free-text status, say) is loosened; pin it in the case's `verify`. A value copied from the request is pinned even when it is incidental. Mark held-out cases with `"split"` where you want them chosen by hand; otherwise `[genome] holdout` picks them.
- One real run of this recipe is described in the README (Qwen3-14B as the hosted model, onto Qwen3-8B): it ended in a conflict on two held-out cases.
- The certificate says the new model does what was recorded, on these cases. It does not compare the two models on anything else; add a capability suite for that.

## Keep the genome alive

The genome is only useful if it grows with production:

- When the model does something wrong in production, add the request as a case before fixing it. It is a regression test from then on, for this model and every later one.
- Run `graft capture` on new traces regularly. It adds only what is not there yet.
- Run `graft verify` in CI on any change to prompts, serving settings or model versions. It exits 1 when a gate fails.
- When `graft status` reports weakly verified cases, replace `similar` with real verifiers for the ones that matter.

## Settings

Every table and key graft reads from `graft.toml`. The comments give the defaults. The values are examples, and some
of them are not the default (`source`, `sandbox`, `cascade`, `min_resolved`), so the block is not a template of
defaults:

```toml
[genome]
path = "genome"          # the genome folder
holdout = 0.2            # share of each rule's cases a rebase never learns from
validation = 0.25        # share of training cases set aside to choose the kept stage; default 0.25 for a genome
                         # with episodes, 0 for any other

[models.<name>]          # see "Name your models"

[rebase]                 # each key is the default for the `graft rebase` flag of the same name
source = "prod"          # the model that has the behavior today; default: the recorded references
ladder = ["zero-shot", "prompt"]   # rungs to try: zero-shot, prompt, lora
rounds = 3               # attempts per rung
exemplars = 2            # worked examples added per failing rule and prompt round
samples = 4              # sampled attempts per failing training case, before falling back to the reference
temperature = 0.8        # for those attempts
after_train = [...]      # command that makes the endpoint serve a trained adapter; default: pause with exit 3
enforce_all = false      # hold the new base to cases the source fails too
skip_raw = false         # with a ladder that starts at prompt: do not measure the raw target first
defer_training = true    # episodes with allow_defer: train a hand-off where the model acted without authority
preference = false       # episodes: DPO preference pairs (also [trainer] preference; see "Training")

[episodes]               # multi-turn episodes; see the genome reference. The rail keys also apply to graft verify
sandbox = "sandbox.py:MySandbox"   # a class in the project, or "ledger" or "recorded"; default: "ledger"
guard = false            # the policy guard: false, "tools", "full" (true means "tools")
preconditions = false    # also ask the sandbox's preconditions before a state-changing call
cap_lock = false         # after a refusal for a numeric limit, refuse later calls that raise the same number
in_flight = false        # state-changing calls sent together are admitted or refused as one batch
closure = false          # offer close_no_action(reason_code) and ask once before a conversation ends with nothing
allow_defer = false      # offer defer_to_source
cascade = "<model>"      # the second model of a cascade; default: none
min_resolved = 50        # percent of held-out conversations the model must resolve itself; default: no floor

[trainer]                # see "Training"

[suites.<name>]          # see the genome reference (examples/suites/reasoning-100.jsonl ships a 100-case suite)
path = "genome/suites/<name>.jsonl"
min_gain = 0.0
max_loss = 0.02
confidence = 0.95        # optional: fail only when the paired one-sided lower bound on true loss exceeds max_loss.
                         # A pass means no such loss was detected, not that there is none: the report gives the upper
                         # bound too. A suite too small for this gate ever to fail is refused before the run

[modal]                  # graft rebase --runner modal; see "Rebase on a Modal GPU"
gpu = "L4"               # or --gpu
secrets = []             # Modal secrets to attach, such as one holding HF_TOKEN
timeout_hours = 6
include = []             # glob patterns, relative to graft.toml, of other files the run needs
packages = [...]         # pip requirements for the remote image; default: graft's pinned trainer packages
volume = "graft-runs"    # the Modal volume run folders are kept on
cache_volume = "graft-hf-cache"   # the Modal volume model weights are cached on
```

A rebase reads the `[episodes]` rail keys (`guard` to `min_resolved`) from `[rebase]` too, where they take
precedence; a flag on the command line takes precedence over both. `graft verify` reads them from `[episodes]` only.

## Troubleshooting

**`no graft.toml here or in any parent folder`.** Run `graft init`, or change into your project.

**`requests to <model> failed`.** The endpoint did not answer or rejected the request; the message has the HTTP status. `graft models` checks every endpoint. A rebase that stopped this way resumes with `graft rebase --continue`.

**The source fails cases in `graft check`.** Look at the reason printed for each. Most often the verifier is stricter than the behavior really is (an exact phrase where several are fine), or the case was captured from a mistake.

**The prompt rung does not help.** Read the block it built with `graft show --graft`. If a rule's statement would not make sense to a person reading it cold, rewrite the statement. Rules about the order of actions across several turns usually need the `lora` rung.

**A rule passes in training cases but fails held-out ones.** The cases are too alike or too few, and the graft learned the cases, not the rule. Add cases that differ in kind, then `graft rebase --continue`.

**Every rule holds, but a suite gate fails (`the graft costs ... above max_loss`).** The adapter learned the genome too broadly. Compare `evals/suite <name> new base.json` with `evals/suite <name> grafted.json` in the run folder to see which answers changed: a refusal or the house tone where a plain answer belongs means the rules leaked. Add `[trainer] replay` (see [Training](#training)), then `graft rebase --continue`.

**Results change between runs.** Something is not deterministic: the serving engine at temperature 0, or a command verifier. Fix that first; a certificate is only worth what its reproducibility is.

**`the built-in trainer needs torch, transformers and peft`.** Add the `train` extra (see [Install](#install); the error message prints the command for your version), or set `[trainer] command` to your own trainer.
