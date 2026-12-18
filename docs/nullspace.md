# NullSpace-LoRA on CPU

The experimental `nullspace` rung fits a LoRA adapter on the last MLP down projection with forward passes and linear algebra. It uses no gradients or optimizer steps. Try it on short replies with deterministic checks, such as a support queue code.

## Export from local layer captures

The matrix-only path needs Python 3.11+, NumPy and safetensors. Install the `nullspace` extra from a checkout or wheel. The export command runs from any directory and never loads a language model. To try the synthetic example from a checkout, run

```bash
python -m pip install '.[nullspace]'
python -m graft.nullspace --export ./toy-adapter
```

The example has four inputs and two outputs. The two protected keys are e₁ and e₂. On e₁ + e₃ and e₂ + e₄ the desired changes are (1, 0) and (0, 4). With zero ridge, one exact solution is

```text
A = [[0, 0, 1, 0],     B = [[1, 0],
     [0, 0, 0, 2]]          [0, 2]]
```

The solver can return equivalent factors. The product B A is what matters. Both protected keys have zero change. The unseen input e₄ changes by (0, 4). This checkpoint uses a synthetic base name and exists solely to exercise the format and the math.

For your own layer, save a trusted local NPZ archive with one example per **column**. Capture both sets on the same base model revision. Use the actual layer outputs for `v0`, including bias if present. Constructing the desired residuals is a separate step. The trainer below derives them from verified replies for supported architectures.

| NPZ field | Shape | Meaning |
|---|---|---|
| `k0` | input width × n | Protected layer inputs |
| `v0` | output width × n | Base layer outputs on those inputs |
| `k1` | input width × m | Inputs to change |
| `residuals` | output width × m | Desired outputs minus base outputs on `k1` |
| `weights` (optional) | m | Positive example weights |

```bash
python -m graft.nullspace --captures ./captures.npz \
  --base ./local-model --module model.layers.23.mlp.down_proj \
  --rank 32 --ridge 0.001 --max-error 0.01 --export ./layer-adapter
```

Specify the exact model and full module path. The matrix tool writes those identifiers as metadata and cannot verify that they match your model. It rejects pickled arrays. It reads back both `adapter_config.json` and `adapter_model.safetensors` and checks the FP32 factors before moving the checkpoint to a new directory. A successful export still needs a model reload and independent behavioral evaluation.

The JSON report gives actual rank, captured drift, relative residual error and separate stage times. Timing excludes interpreter startup, NPZ reading, capture and inference. For NPZ files the default rank limit is 16 and ridge is 0.01. With sufficient rank, `--ridge 0` gives the minimum-norm least-squares solution on the retained singular directions. Small singular values can amplify noise. For 32 independent, equally strong orthogonal target changes, rank 16 leaves at least √(16/32) ≈ 70.7% relative error, even with no ridge. Overlapping inputs can also make edits impossible.

The matrix path declines with exit code 4 when no usable edit remains or the numerical checks fail. The default `--max-error 0.01` permits 1% unweighted relative Frobenius error on the requested shifts. A failed check leaves no new checkpoint. The rebase trainer uses behavioral checks for acceptance.

## Prepare the protected basis once

When several edits use the same protected positions, run the protected SVD offline. The preparation step accepts a local NPZ containing just `k0` and `v0`. It can also read those two arrays from a complete capture archive.

```bash
python -m graft.nullspace --captures ./protected.npz \
  --base ./model-revision-42 --module model.layers.23.mlp.down_proj \
  --prepare-shield ./protected.safetensors

python -m graft.nullspace --captures ./next-edit.npz \
  --base ./model-revision-42 --module model.layers.23.mlp.down_proj \
  --shield ./protected.safetensors --rank 32 --export ./next-adapter
```

In `next-edit.npz`, keep `k0` and `v0` identical and supply the new `k1`, `residuals` and optional `weights`. The loader checks the exact model and module strings, capture shapes, dtypes and contents, file format, basis checksum, orthonormality and coverage of the protected inputs. A mismatch stops the export. Use a fresh cache path after changing protected data or model revisions. The tool cannot detect changes behind a mutable model name when you reuse old captures.

The file contains the thin FP64 basis, model and module names, and SHA-256 fingerprints of the original captures and basis. Keep it private alongside the captures. The fingerprints detect accidental changes. They cannot authenticate a file from an untrusted source.

The report sets `shield_reused` to true on a cache hit. The shield time includes validation. The edit still needs its own small solve and every protected column still undergoes the FP32 drift check. The Python equivalents are `Shield.prepare(path, base, module, k0=k0, v0=v0)`, `Shield.load(...)` and `compile_adapter(..., shield_path=path)`. This option applies to the matrix path. The rebase trainer collects fresh activations each time.

## Run a small pilot

In a Python 3.11+ environment with CPU PyTorch, install this checkout with the `train` extra. The [routing example](../examples/nullspace-routing/graft.toml) uses Qwen2.5-0.5B-Instruct. The first rebase can download the weights. Set `path` to a local model directory for offline use.

```bash
python -m pip install '.[train]'
cd examples/nullspace-routing
graft check
graft rebase --target small
graft show
```

`graft check` checks the recorded answers. The rebase checks the model. The example stops early if the base or prompt succeeds. To isolate the edit on a fresh run, use `graft rebase --target small --ladder zero-shot,nullspace`. Use `graft rebase --abort` to close an open conflict before starting a separate comparison. Reserve fresh cases for final acceptance if you use these results to tune settings.

There are six training tickets and three held-out tickets. Six other prompts supply protected activations and six independent requests check general behavior. These counts are small enough to debug the flow. A base that gets none of a suite right can lose nothing on it. Check the baseline and individual regressions before interpreting a pass.

For another project, merge these settings into its existing tables. Leave `lora` out of the ladder to stop after the CPU attempt. Set the local target's `device` to `"cpu"` to run evaluation there too.

```toml
[rebase]
ladder = ["zero-shot", "prompt", "nullspace", "lora"]

[trainer]
replay = "genome/protect.jsonl"

[trainer.nullspace]
rank = 16
ridge = 0.01
margin = 1.0
max_length = 2048
max_columns = 512
```

* Use a dense Llama, Mistral, Qwen2 or Qwen3 with a bias-free language head. The trainer needs matching Hugging Face weights in safetensors format. FP32 weights alone for eight billion parameters take about 30 GiB of RAM.
* Supply replay prompts as [JSONL](../examples/nullspace-routing/genome/protect.jsonl). Keep them separate from training, validation, holdout and suites. Graft rejects identical message lists and any user turn copied from a genome case or suite, even inside a longer chat. Review paraphrases and shared templates yourself. Only the supplied prompt positions are protected. Later generated tokens have new inputs.
* Each token of the final training reply through EOS supplies one target, paired with the preceding activation. The chat template must preserve the exact token prefix used at inference. Preference pairs stay with the ordinary trainer. Positive row weights carry over to the solve.
* One CPU attempt runs per visit to the rung. The example uses zero sampling attempts. The settings above are independent of any fallback trainer command. `max_length` limits a single input. `max_columns` bounds the edit and protection matrices separately. Over-budget data, infeasible target directions, an exhausted null space or unstable FP32 drift cause a decline. Graft keeps the reason in `train.log` and can proceed to the next configured rung. Configuration errors stop the run.
* Candidates undergo the same genome, holdout and configured capability checks as other adapters. A suite conflict stops the run for review. Read `REPORT.md` and `lora/nullspace-1/nullspace.json` in the run folder. Times in this JSON exclude interpreter startup, imports, sampling, verification and serving. Measure the complete rebase separately.

After a pass, `graft export --format vllm --base-model Qwen/Qwen2.5-0.5B-Instruct --out verified.zip` packages the example. The adapter follows the [PEFT checkpoint format](https://huggingface.co/docs/peft/developer_guides/checkpoint) with `lora_alpha = r`. Confirm [LoRA support](https://docs.vllm.ai/en/stable/features/lora/) for the actual serving engine, rank and model. Verify the served model against the bundle before relying on it. A change of precision can change answers.

## What the solve guarantees

[AlphaEdit](https://arxiv.org/abs/2410.02355) motivates the projection. Graft takes a thin SVD of captured layer inputs K₀ and retains a basis U for their numerical column space. A reusable `Shield(K0)` applies P = I − UUᵀ without forming a square projector. A dense FP32 projector would occupy 64 MiB at width 4,096 and 784 MiB at width 14,336. The Python API can reuse a shield across solves for the same layer and captures. The rebase trainer rebuilds it each time.

In exact arithmetic an update with A K₀ = 0 leaves this layer's outputs unchanged on the captured span. Both export paths report ‖B(A K₀)‖ / ‖W₀ K₀ + bias‖ on the FP32 factors. This is a relative Frobenius norm. They also check each protected column and decline if any relative change exceeds 10⁻⁵. A zero baseline requires zero change. Low variance alone does not imply zero response. Unseen prompts, later decoding positions and task accuracy have no such guarantee.

To obtain target shifts, the trainer captures the final pre-RMSNorm state. It moves along the desired token's readout direction far enough to beat each competing token in the linear scores, using the original RMS scale for the margin. Regularization, overlapping keys and rank limits can prevent fitting that shift.

For weighted projected keys X = P K₁ diag(√w) and weighted residuals Y = R diag(√w), the objective is

```text
minimize  ||D X - Y||²_F + ridge ||D||²_F
subject to rank(D) <= r and D = D P.
```

For X = Uₓ diag(s) Vᵀ and t = √(s² + ridge), truncate the SVD of Y V diag(s/t), then multiply by diag(1/t) Uₓᵀ. This optimizes the rank-constrained ridge objective directly. Truncating the unconstrained weight matrix minimizes a different error. Neither solve needs the full output-by-input update in the small-edit regime.

## Reproduce the synthetic comparison

From the checkout root with NumPy installed, run the following commands on a machine with enough capacity.

```bash
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
python -m scripts.nullspace_lora_cpu --small
python -m scripts.nullspace_lora_cpu --wide
python -m unittest -v tests.test_nullspace_hf
```

The first command uses the regression fixture below. The second runs the proposed 2,048 × 2,048 example and a separate 14,336-input, 4,096-output solve with 128 protected directions. The wide run allocates synthetic keys and residuals only. The last test creates a tiny random Llama locally and checks a PEFT reload. Use the training extra for this test.

The small fixture uses seed 42, 128 input and output dimensions, 32 random shifts and ridge 0.001. It draws 62 protected vectors and 64 unseen vectors from a 76-dimensional subspace. Compare both sets of drift measurements alongside fit error. The results describe these matrices only. Evaluate model accuracy and latency separately.

## Evaluate a routing pilot

Start with one customer queue where labels change regularly. Freeze the model revision, chat template, policy revision, acceptance criteria and an independent test set before comparing prompt only, prompt plus the CPU rung, and the existing LoRA workflow. Include a deterministic routing baseline if the labels can be expressed in code.

For each policy update record correct routes on fresh tickets, serious misroutes, previously correct answers lost, prompt tokens, p50 and p95 serving latency, wall time to acceptance, peak RAM, operator time and fallback use. Include failed attempts and verification in total cost. Divide by the number of accepted updates. Report zero accepted updates as a failed pilot.
