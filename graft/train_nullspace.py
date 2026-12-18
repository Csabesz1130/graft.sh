"""Fit the final MLP down projection on CPU from verified replies and separate protection prompts."""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

from graft.extras import install_hint
from graft.genome import jsonl_lines
from graft.runners import dtype_argument, hf_messages
from graft.train_hf import json_object

NO_EDIT = 4


def positions(tokenizer: Any, row: dict, template_args: dict, max_length: int) -> tuple[list[int], list[int]]:
    """Prompt-only replay, or teacher forcing with exact token-prefix alignment.

    A nonempty labels list pairs with the last len(labels) input positions, shifted
    by one token. A template that rewrites the prompt cannot supply these targets.
    """
    messages = hf_messages(row["messages"])
    protect = row.get("origin") == "protect"
    if not messages or (not protect and messages[-1].get("role") != "assistant"):
        raise ValueError("expected protection prompts or rows ending with an assistant reply")

    def tokens(chat: list[dict], generate: bool) -> list[int]:
        text = tokenizer.apply_chat_template(chat, tokenize=False, add_generation_prompt=generate,
                                             tools=row.get("tools") or None, **template_args)
        return tokenizer(text, add_special_tokens=False)["input_ids"]

    prompt = tokens(messages if protect else messages[:-1], True)
    if not prompt:
        raise ValueError("chat template returned an empty prompt")
    if len(prompt) > max_length:
        from graft.nullspace import NoEdit
        raise NoEdit("prompt exceeds max_length")
    if protect:
        return prompt, []
    full = tokens(messages, False)
    if full[:len(prompt)] != prompt or len(full) == len(prompt):
        raise ValueError("chat template must render a nonempty reply after the exact generation prompt")
    labels = full[len(prompt):]
    if tokenizer.eos_token_id in labels:
        labels = labels[:labels.index(tokenizer.eos_token_id) + 1]
    inputs = prompt + labels[:-1]
    if len(inputs) > max_length:
        from graft.nullspace import NoEdit
        raise NoEdit("training row exceeds max_length")
    return inputs, labels


def encode_rows(tokenizer: Any, rows: list[dict], args: argparse.Namespace) -> list:
    """Enforce input budgets before loading the model weights."""
    from graft.nullspace import NoEdit

    encoded = [(positions(tokenizer, row, args.template_args, args.max_length), row.get("weight", 1))
               for row in rows]
    edits = sum(len(labels) for (_, labels), _ in encoded)
    protected = sum(len(ids) for (ids, labels), _ in encoded if not labels)
    if not edits or not protected:
        raise ValueError("nullspace needs both assistant targets and protection prompts")
    if max(edits, protected) > args.max_columns:
        raise NoEdit(f"{edits} edit and {protected} protected positions exceed max_columns={args.max_columns}")
    return encoded


def capture(torch: Any, model: Any, encoded: list, margin: float) -> tuple:
    import numpy as np

    from graft.nullspace import token_shifts

    if model.config.model_type not in {"llama", "mistral", "qwen2", "qwen3"} or model.lm_head.bias is not None:
        raise ValueError("nullspace needs a dense Llama, Mistral, Qwen2 or Qwen3 with a bias-free lm_head")
    body = model.model
    layer = body.layers[-1].mlp.down_proj
    module = f"model.layers.{len(body.layers) - 1}.mlp.down_proj"

    current = {}

    def on_layer(_, inputs, output):
        current["keys"], current["values"] = inputs[0][0], output[0]

    def before_norm(_, inputs):
        current["hidden"] = inputs[0][0]

    keys, values, preserve, baseline, weights = [], [], [], [], []
    gain = body.norm.weight.detach().numpy()
    head = model.lm_head.weight.detach().numpy()
    handle = layer.register_forward_hook(on_layer)
    norm_handle = body.norm.register_forward_pre_hook(before_norm)
    try:
        for (ids, labels), weight in encoded:
            current.clear()
            body(input_ids=torch.tensor([ids], device="cpu"), use_cache=False)
            if not labels:
                preserve.append(current["keys"].numpy().copy())
                baseline.append(current["values"].numpy().copy())
                continue
            keys.append(current["keys"][-len(labels):].numpy().copy())
            weights.extend([weight] * len(labels))
            hidden = current["hidden"][-len(labels):].numpy()
            # Bound temporary vocabulary-sized scores even on long tool-call replies.
            for start in range(0, len(labels), 8):
                values.append(token_shifts(hidden[start:start+8], gain, head, np.array(labels[start:start+8]),
                                           margin, model.config.rms_norm_eps))
    finally:
        handle.remove()
        norm_handle.remove()
    return (module, np.vstack(preserve).T, np.vstack(baseline).T,
            np.vstack(keys).T, np.vstack(values).T, np.array(weights))


def fit(args: argparse.Namespace) -> dict:
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    from graft.nullspace import compile_adapter

    start = time.perf_counter()
    rows = [json.loads(line) for line in jsonl_lines(args.dataset.read_text(encoding="utf-8")) if line.strip()]
    tokenizer = AutoTokenizer.from_pretrained(args.base, trust_remote_code=False)
    encoded = encode_rows(tokenizer, rows, args)
    model = AutoModelForCausalLM.from_pretrained(
        args.base, trust_remote_code=False, use_safetensors=True, **{dtype_argument(): torch.float32}
    ).to("cpu").eval()
    loaded = time.perf_counter()
    with torch.inference_mode():
        module, k0, v0, k, y, weights = capture(torch, model, encoded, args.margin)
    del model
    captured = time.perf_counter()
    report = compile_adapter(args.output, args.base, module, k0=k0, v0=v0, k1=k, residuals=y,
                             rank=args.rank, ridge=args.ridge, weights=weights)
    report["margin"] = args.margin
    report["seconds"].update(load=loaded - start, capture=captured - loaded, total=time.perf_counter() - start)
    return report


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m graft.train_nullspace", description=__doc__)
    p.add_argument("--dataset", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--base", required=True)
    p.add_argument("--report", type=Path)
    p.add_argument("--template-args", type=json_object, default={})
    p.add_argument("--rank", type=int, default=16)
    p.add_argument("--ridge", type=float, default=1e-2)
    p.add_argument("--margin", type=float, default=1.0)
    p.add_argument("--max-length", type=int, default=2048)
    p.add_argument("--max-columns", type=int, default=512)
    args = p.parse_args(argv)
    if min(args.max_length, args.max_columns, args.rank) <= 0:
        p.error("length, column and rank limits must be positive")
    if not math.isfinite(args.ridge) or args.ridge < 0 or not math.isfinite(args.margin) or args.margin <= 0:
        p.error("ridge must be finite and nonnegative and margin must be finite and positive")
    if args.report and args.report.resolve() == args.output.resolve():
        p.error("--output and --report need distinct paths")
    for path in (args.output, args.report):
        if path is not None and (path.exists() or path.is_symlink()):
            p.error(f"{path} already exists")
    try:
        from graft.nullspace import NoEdit
    except ImportError:
        p.error("nullspace needs the train extra. " + install_hint("train"))
    try:
        report = fit(args)
        result = json.dumps(report, allow_nan=False)
        if args.report:
            with args.report.open("x", encoding="utf-8") as file:
                file.write(result + "\n")
    except NoEdit as exc:
        print(str(exc), file=sys.stderr)
        return NO_EDIT
    except ImportError as exc:
        p.error(f"{exc}. " + install_hint("train"))
    except (ValueError, OSError) as exc:
        p.error(str(exc))
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
