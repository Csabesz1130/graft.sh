"""Local sequential LoRA. Replay earlier domains against the *preceding* adapter, never a remote teacher."""

from __future__ import annotations

import hashlib
import json
import math
import random
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from graft.extras import install_hint
from graft.genome import jsonl_lines
from graft.rebase import RebaseError
from graft.runners import dtype_argument
from graft.train_hf import distillation_loss, encode

Example = tuple[list[int], list[int], float]


def _unique(fields: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(fields)
    if len(obj) != len(fields):
        raise ValueError("duplicate key")
    return obj


def _dataset(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Hash the bytes actually parsed and reject ambiguous rows before importing the training stack."""
    if not path.is_file():
        raise RebaseError(f"expected a local JSONL file: {path}")
    raw = path.read_bytes()
    rows = []
    for line_no, line in enumerate(jsonl_lines(raw.decode("utf-8")), 1):
        if not line.strip():
            continue
        where = f"{path}:{line_no}"
        try:
            row = json.loads(line, object_pairs_hook=_unique)
        except ValueError as exc:
            raise RebaseError(f"{where}: invalid JSON") from exc
        if not isinstance(row, dict) or row.get("origin", "valid") not in ("valid", "counterfactual"):
            raise RebaseError(f"{where}: expected a valid or counterfactual training row")
        if row.get("split", "train") != "train" or "rejected" in row:
            raise RebaseError(f"{where}: expected a supervised training row")
        messages = row.get("messages")
        if (not isinstance(messages, list) or len(messages) < 2
                or not all(isinstance(m, dict) and m.get("role") in ("system", "user", "assistant")
                           and isinstance(m.get("content"), str) and m["content"].strip() for m in messages)
                or messages[-2]["role"] != "user" or messages[-1]["role"] != "assistant"
                or not isinstance(row.get("tools", []), list)):
            raise RebaseError(f"{where}: expected a user prompt and a final assistant reply")
        weight = row.get("weight", 1)
        if type(weight) not in (int, float) or not math.isfinite(weight) or weight <= 0:
            raise RebaseError(f"{where}: expected a positive finite weight")
        rows.append(row)
    if not rows:
        raise RebaseError(f"empty training domain: {path}")
    return {"name": path.name, "sha256": hashlib.sha256(raw).hexdigest(), "rows": len(rows)}, rows


def _inputs(torch: Any, example: Example) -> tuple[Any, Any]:
    ids, labels, _ = example
    return torch.tensor([ids]), torch.tensor([labels])


def _measure(torch: Any, model: Any, domains: list[list[Example]], snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Unweighted means over training examples, with dropout off. No holdout or policy validation is implied."""
    model.eval()
    metrics = []
    with torch.no_grad():
        for i, examples in enumerate(domains, 1):
            ce = kl = 0.0
            for example in examples:
                x, y = _inputs(torch, example)
                ce += float(model(input_ids=x, labels=y).loss)
                if i < len(domains):
                    kl += float(distillation_loss(torch, model, x, y, snapshot=snapshot))
            metrics.append({"domain": i, "ce": ce / len(examples),
                            "kl_to_previous": kl / len(examples) if i < len(domains) else None})
    return metrics


def _train(torch: Any, model: Any, domains: list[list[Example]], settings: dict[str, Any]) -> list[dict[str, Any]]:
    """Interleave a supervised update with a share of the replay pool, covering every old row each epoch."""
    params = {name: p for name, p in model.named_parameters() if p.requires_grad}
    if not params or any("lora_" not in name for name in params):
        raise RebaseError("expected only LoRA weights to be trainable")
    randomizer = random.Random(settings["seed"])
    stages = []
    replay: list[Example] = []
    for i, domain in enumerate(domains, 1):
        # A detached tensor alone still aliases optimizer storage. Keep an independent frozen copy.
        snapshot = {name: p.detach().clone() for name, p in params.items()} if replay else {}
        optimizer = torch.optim.AdamW(params.values(), lr=settings["lr"], weight_decay=0.0)
        model.train()
        current = list(domain)
        ce_steps = kl_steps = 0
        total_ce = total_kl = 0.0
        for _ in range(settings["epochs"]):
            randomizer.shuffle(current)
            randomizer.shuffle(replay)
            for index, row in enumerate(current):
                # Apply CE first so even a one-row, one-epoch stage distils a changed student.
                for j, example in enumerate([row, *replay[index::len(current)]]):
                    optimizer.zero_grad(set_to_none=True)
                    x, y = _inputs(torch, example)
                    if j == 0:
                        loss = model(input_ids=x, labels=y).loss
                        ce_steps += 1
                        total_ce += float(loss.detach())
                    else:
                        loss = distillation_loss(torch, model, x, y, snapshot=snapshot)
                        kl_steps += 1
                        total_kl += float(loss.detach())
                        loss = settings["kl_weight"] * loss
                    if not torch.isfinite(loss):
                        raise RebaseError(f"non-finite loss in domain {i}")
                    (loss * example[2]).backward()
                    torch.nn.utils.clip_grad_norm_(params.values(), 1.0, error_if_nonfinite=True)
                    optimizer.step()
        stages.append({"domain": i, "teacher_stage": i - 1 if replay else None, "steps": ce_steps + kl_steps,
                       "ce_steps": ce_steps, "kl_steps": kl_steps, "mean_ce": total_ce / ce_steps,
                       "mean_kl": total_kl / kl_steps if kl_steps else None,
                       "training_set_after": _measure(torch, model, domains[:i], snapshot)})
        replay.extend(domain)
    return stages


def train_sequential(domains: Sequence[Path | str], target: Path | str, adapter_out: Path | str, *,
                     epochs: int = 3, lr: float = 1e-4, rank: int = 16, max_length: int = 8192,
                     kl_weight: float = 1.0, seed: int = 0) -> dict[str, Any]:
    """Train one CPU adapter on ordered JSONL files. Publish only a complete adapter and its training manifest."""
    if isinstance(domains, (str, bytes)) or len(domains) < 2:
        raise RebaseError("sequential training requires at least two JSONL domains in order")
    base, output = Path(target).resolve(), Path(adapter_out)
    if not (base / "config.json").is_file() or (base / "adapter_config.json").exists():
        raise RebaseError("--target must be a local Hugging Face base model directory")
    if output.exists() or output.is_symlink():
        raise RebaseError(f"--adapter-out already exists: {output}")
    if (any(type(n) is not int or n < 1 for n in (epochs, rank, max_length)) or type(seed) is not int
            or any(type(n) not in (float, int) or not math.isfinite(n) or n <= 0 for n in (lr, kl_weight))):
        raise RebaseError("expected positive finite training parameters and an integer seed")
    try:
        datasets = [_dataset(Path(path)) for path in domains]
        import torch
        from peft import LoraConfig, get_peft_model
        from transformers import AutoModelForCausalLM, AutoTokenizer

        local = {"local_files_only": True, "trust_remote_code": False}
        tokenizer = AutoTokenizer.from_pretrained(str(base), **local)
        encoded: list[list[Example]] = []
        for info, rows in datasets:
            examples = []
            for row in rows:
                pair = encode(tokenizer, row, max_length, strict=True)
                if pair is None:
                    raise RebaseError(f"{info['name']}: row exceeds {max_length} tokens")
                examples.append((*pair, float(row.get("weight", 1))))
            encoded.append(examples)
        # Our seed belongs to this CPU run. Restore the caller's RNG even on failure.
        with torch.random.fork_rng(devices=[]):
            torch.default_generator.manual_seed(seed)
            model = AutoModelForCausalLM.from_pretrained(
                str(base), **local, use_safetensors=True, **{dtype_argument(): torch.float32}
            )
            model.config.use_cache = False
            config = LoraConfig(r=rank, lora_alpha=2 * rank, target_modules="all-linear", task_type="CAUSAL_LM")
            model = get_peft_model(model, config)
            settings = {"epochs": epochs, "lr": lr, "rank": rank, "alpha": 2 * rank, "max_length": max_length,
                        "kl_weight": kl_weight, "seed": seed, "device": "cpu", "targets": "all-linear"}
            stages = _train(torch, model, encoded, settings)
            manifest = {"format": "graft-sequential-lora/1", "target": str(base), "settings": settings,
                        "domains": [info for info, _ in datasets], "stages": stages,
                        "steps": sum(s["steps"] for s in stages), "kl_steps": sum(s["kl_steps"] for s in stages),
                        "evaluation": "training examples only"}
            output.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
                model.save_pretrained(tmp, safe_serialization=True, save_embedding_layers=False)
                tokenizer.save_pretrained(tmp)
                (Path(tmp) / "manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n",
                                                         encoding="utf-8")
                Path(tmp).rename(output)
        return manifest
    except ImportError as exc:
        raise RebaseError("sequential training needs the train extra. " + install_hint("train")) from exc
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, ArithmeticError, IndexError) as exc:
        raise RebaseError(f"sequential training failed: {exc}") from exc
