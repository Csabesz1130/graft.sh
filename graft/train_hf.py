"""The built-in trainer: fit a LoRA adapter (or, for small models, all weights) to a graft dataset.

    python -m graft.train_hf --dataset dataset.jsonl --base <weights> --output <folder>

Each dataset line is {"messages": [..., assistant], "tools": [...], "weight": n}. Only the final assistant
message is learned; everything before it is context. Needs the `train` extra (graft.extras.install_hint).
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path
from typing import Any

from graft.extras import install_hint
from graft.genome import jsonl_lines
from graft.runners import dtype_argument, hf_messages


def encode(tokenizer: Any, row: dict[str, Any], max_length: int,
           template_args: dict[str, Any] | None = None, *, strict: bool = False) -> tuple[list[int], list[int]] | None:
    """Token ids and labels for one row; the labels cover the final assistant message only.

    template_args go to the chat template, as the hf runner passes them, so training and inference agree."""
    messages, tools, extra = hf_messages(row["messages"]), row.get("tools") or None, template_args or {}
    whole = tokenizer.apply_chat_template(messages, tools=tools, tokenize=False, **extra)
    before = tokenizer.apply_chat_template(messages[:-1], tools=tools, add_generation_prompt=True, tokenize=False,
                                           **extra)
    ids = tokenizer(whole, add_special_tokens=False)["input_ids"]
    if len(ids) > max_length:
        return None
    prompt = tokenizer(before, add_special_tokens=False)["input_ids"] if whole.startswith(before) else []
    context = len(prompt)
    if strict and (not context or context >= len(ids) or ids[:context] != prompt):
        raise ValueError("the chat template must give an exact token prefix and a non-empty assistant reply")
    return ids, [-100] * context + ids[context:]


def targets(value: str) -> str | list[str]:
    """--targets as peft takes it: the string all-linear, or a list of module names."""
    names = [name.strip() for name in value.split(",") if name.strip()]
    return "all-linear" if names in ([], ["all-linear"]) else names


def distillation_loss(torch: Any, model: Any, x: Any, y: Any, *, snapshot: dict[str, Any] | None = None) -> Any:
    """KL(teacher || student) on reply tokens only. With no snapshot, use the base as the teacher.

    A snapshot contains only detached, cloned adapter parameters. functional_call temporarily substitutes
    those values for one teacher forward pass, sharing the frozen base. Disable dropout on both sides when
    measuring drift from the previous adapter so identical parameters really do give zero divergence.
    """
    training = model.training
    mask = y[:, 1:] != -100
    model.eval()
    try:
        with torch.no_grad():
            if snapshot is None:
                with model.disable_adapter():
                    teacher = model(input_ids=x).logits[:, :-1][mask].float()
            else:
                teacher = torch.func.functional_call(model, snapshot, (), {"input_ids": x}).logits[:, :-1][mask].float()
            log_t = torch.log_softmax(teacher, -1)
        if snapshot is None:
            model.train(training)
        student = model(input_ids=x).logits[:, :-1][mask].float()
        log_s = torch.log_softmax(student, -1)
        return (log_t.exp() * (log_t - log_s)).sum() / mask.sum().clamp(min=1)
    finally:
        model.train(training)


def reply_logprob(torch: Any, logits: Any, x: Any, y: Any) -> Any:
    """The log-probability of the reply's tokens (the labelled positions), summed. Only those positions go through
    the softmax: over a whole conversation with tool schemas, the full table would not fit beside an 8B model."""
    mask = (y[0, 1:] != -100)
    logp = torch.log_softmax(logits[0, :-1][mask].float(), -1)
    return logp.gather(-1, x[0, 1:][mask].unsqueeze(-1)).sum()


def preference_loss(torch: Any, model: Any, chosen: tuple[Any, Any], rejected: tuple[Any, Any], beta: float) -> Any:
    """The usual loss on the chosen reply plus a DPO term: the adapter must raise the chosen reply's
    log-probability over the rejected one's, each measured against the base model (the adapter switched off),
    which keeps it from getting there by wrecking the base. Returns (loss on the chosen reply, DPO term); the chosen
    reply's forward pass serves both."""
    model.eval()
    with torch.no_grad(), model.disable_adapter():
        base = [reply_logprob(torch, model(input_ids=x).logits, x, y) for x, y in (chosen, rejected)]
    model.train()
    ours = [reply_logprob(torch, model(input_ids=x).logits, x, y) for x, y in (chosen, rejected)]
    tokens = (chosen[1][0, 1:] != -100).sum().clamp(min=1)
    margin = (ours[0] - base[0]) - (ours[1] - base[1])
    return -ours[0] / tokens, -torch.nn.functional.logsigmoid(beta * margin)


def copies(weight: float) -> list[float]:
    """How a row's weight is trained: one full copy per whole unit, and a fraction as one copy whose loss is
    scaled by it. 2.5 is two copies and a half; 0.5 is one copy at half strength; 0 or less counts once."""
    weight = float(weight)
    if weight <= 0:
        return [1.0]
    whole, part = int(weight), weight - int(weight)
    return [1.0] * whole + ([part] if part > 1e-9 else [])


def json_object(value: str) -> dict[str, Any]:
    """--template-args: a JSON object."""
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as err:
        raise argparse.ArgumentTypeError(f"not JSON: {err}") from None
    if not isinstance(parsed, dict):
        raise argparse.ArgumentTypeError("must be a JSON object, for example '{\"enable_thinking\": false}'")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m graft.train_hf", description=__doc__.splitlines()[0])
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--base", required=True, help="local folder or Hugging Face id of the new base model")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--method", choices=("lora", "full"), default="lora")
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--rank", type=int, default=16)
    parser.add_argument("--alpha", type=int, default=32)
    parser.add_argument("--batch-size", type=int, default=8, help="rows per optimizer step (gradients are accumulated)")
    parser.add_argument("--max-length", type=int, default=8192, help="rows longer than this many tokens are skipped")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--replay-loss", choices=("kl", "ce"), default="kl",
                        help="for replay rows: kl matches the base model's whole next-token distribution (the "
                             "adapter switched off) on the reply; ce trains on the reply's tokens only. "
                             "A full fine-tune has no base to compare with and uses ce")
    parser.add_argument("--targets", default="all-linear",
                        help="the layers a LoRA adapts: all-linear, or module names separated by commas "
                             "(on a hybrid model, attention and MLP layers only keeps the state-space layers intact)")
    parser.add_argument("--template-args", type=json_object, default=None,
                        help="a JSON object of keyword arguments for the chat template, for example "
                             "'{\"enable_thinking\": false}'")
    parser.add_argument("--preference-beta", type=float, default=0.1,
                        help="for rows with a \"rejected\" reply: the DPO temperature")
    parser.add_argument("--preference-weight", type=float, default=1.0,
                        help="for rows with a \"rejected\" reply: the weight of the preference term next to the "
                             "usual loss on the chosen reply")
    parser.add_argument("--gradient-checkpointing", action="store_true",
                        help="recompute activations in the backward pass: less memory, slower steps")
    args = parser.parse_args(argv)

    try:
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
    except ImportError:
        print("the built-in trainer needs torch, transformers and peft: " + install_hint("train"), file=sys.stderr)
        return 1

    random.seed(args.seed)
    torch.manual_seed(args.seed)
    tokenizer = AutoTokenizer.from_pretrained(args.base)
    cuda = torch.cuda.is_available()
    kwargs: dict[str, Any] = {dtype_argument(): torch.bfloat16 if cuda else torch.float32}
    if cuda:
        try:
            import accelerate  # noqa: F401
            kwargs["device_map"] = "auto"
        except ImportError:
            pass
    model = AutoModelForCausalLM.from_pretrained(args.base, **kwargs)
    if cuda and "device_map" not in kwargs:
        model = model.to("cuda")
    if args.gradient_checkpointing:
        model.config.use_cache = False   # a cache is useless while training and conflicts with checkpointing
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        if args.method == "lora":
            model.enable_input_require_grads()   # frozen embeddings: without this the adapter gets no gradient
    if args.method == "lora":
        from peft import LoraConfig, get_peft_model
        model = get_peft_model(model, LoraConfig(r=args.rank, lora_alpha=args.alpha, lora_dropout=0.0,
                                                 target_modules=targets(args.targets), task_type="CAUSAL_LM"))
    device = next(model.parameters()).device

    rows = [json.loads(line) for line in jsonl_lines(args.dataset.read_text(encoding="utf-8")) if line.strip()]
    examples, skipped, pairs = [], 0, 0
    for row in rows:
        encoded = encode(tokenizer, row, args.max_length, args.template_args)
        if encoded is None:
            skipped += 1
            continue
        replay = row.get("origin") == "replay"
        other = None
        if row.get("rejected"):
            other = encode(tokenizer, {**row, "messages": [*row["messages"][:-1], row["rejected"]]},
                           args.max_length, args.template_args)
            pairs += other is not None
        examples += [(*encoded, scale, replay, other) for scale in copies(row.get("weight", 1))]
    if not examples:
        print(f"no row fits in {args.max_length} tokens", file=sys.stderr)
        return 1
    print(f"{len(rows)} rows, {len(examples)} after weights, {skipped} skipped as too long; "
          f"method {args.method}, {args.epochs} epochs, lr {args.lr}, device {device}"
          f"{', gradient checkpointing' if args.gradient_checkpointing else ''}", flush=True)

    distill = args.replay_loss == "kl" and args.method == "lora"
    if pairs:
        print(f"{pairs} preference pairs (chosen over rejected), beta {args.preference_beta}"
              + ("" if args.method == "lora" else "; a full fine-tune has no base to compare with: pairs train "
                                                  "on the chosen reply only"), flush=True)
    if args.replay_loss == "kl" and args.method != "lora" and any(e[3] for e in examples):
        print("a full fine-tune has no base model to distil from: replay rows use --replay-loss ce", flush=True)
    optimizer = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=args.lr, weight_decay=0.0)
    model.train()
    step = 0
    for epoch in range(1, args.epochs + 1):
        random.shuffle(examples)
        total = 0.0
        for index, (ids, labels, scale, replay, other) in enumerate(examples, 1):
            x, y = torch.tensor([ids], device=device), torch.tensor([labels], device=device)
            if other is not None and args.method == "lora":
                rejected = (torch.tensor([other[0]], device=device), torch.tensor([other[1]], device=device))
                loss, term = preference_loss(torch, model, (x, y), rejected, args.preference_beta)
                loss = loss + args.preference_weight * term
            elif replay and distill:
                loss = distillation_loss(torch, model, x, y)
            else:
                loss = model(input_ids=x, labels=y).loss
            (loss * scale / args.batch_size).backward()
            total += float(loss)
            if index % args.batch_size == 0 or index == len(examples):
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
                optimizer.zero_grad()
                step += 1
        print(f"epoch {epoch}/{args.epochs}  loss {total / len(examples):.4f}  steps {step}", flush=True)

    if args.gradient_checkpointing:
        model.config.use_cache = True   # the saved model generates with a cache again
    args.output.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(args.output)
    tokenizer.save_pretrained(args.output)
    print(f"saved {args.method} weights to {args.output}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
