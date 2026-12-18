"""Public, in-sample CPU integration. Make a tiny local model with a vocabulary covering the actual responses."""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

from graft import cli
from graft.train_hf import encode

SAMPLES = Path(__file__).resolve().parents[1] / "examples" / "symgrad"
TEMPLATE = ("{% for m in messages %}<|im_start|>{{ m['role'] }}\n{{ m['content'] }}<|im_end|>\n{% endfor %}"
            "{% if add_generation_prompt %}<|im_start|>assistant\n{% endif %}")


def _run(*args):
    with redirect_stdout(io.StringIO()) as output:
        status = cli.main(list(map(str, args)))
    if status:
        raise RuntimeError(f"{args[0]} returned {status}")
    return json.loads(output.getvalue())


def _local_model(folder, rows):
    import torch
    from tokenizers import Tokenizer, models, pre_tokenizers
    from transformers import GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast

    splitter = pre_tokenizers.Whitespace()
    words = sorted({"user", "assistant"} | {
        token for row in rows for msg in row["messages"] for token, _ in splitter.pre_tokenize_str(msg["content"])
    })
    special = ["<|pad|>", "<|unk|>", "<|im_start|>", "<|im_end|>"]
    vocab = {token: i for i, token in enumerate(special + words)}
    tokenizer = Tokenizer(models.WordLevel(vocab, unk_token=special[1]))
    tokenizer.pre_tokenizer = splitter
    fast = PreTrainedTokenizerFast(tokenizer_object=tokenizer, pad_token=special[0], unk_token=special[1],
                                   eos_token=special[3], additional_special_tokens=special[2:])
    fast.chat_template = TEMPLATE
    fast.save_pretrained(folder)
    config = GPT2Config(vocab_size=len(vocab), n_positions=512, n_embd=48, n_layer=2, n_head=2,
                        eos_token_id=vocab[special[3]], bos_token_id=vocab[special[2]])
    with torch.random.fork_rng(devices=[]):
        torch.default_generator.manual_seed(17)
        base = GPT2LMHeadModel(config).eval()
    base.save_pretrained(folder)
    return base, fast


def _loss(model, tokenizer, rows):
    import torch

    total = 0.0
    with torch.no_grad():
        for row in rows:
            x, y = encode(tokenizer, row, 512, strict=True)
            if tokenizer.unk_token_id in x:
                raise RuntimeError("an example collapsed to an unknown token")
            total += float(model(input_ids=torch.tensor([x]), labels=torch.tensor([y])).loss)
    return total / len(rows)


def run():
    from peft import PeftModel

    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        paths, hashes = [], []
        for name, prefix in (("refund", ""), ("procurement", "procurement-")):
            folder = root / name
            result = _run("harden", "--failures", SAMPLES / (prefix + "failures.jsonl"),
                          "--historical-valid", SAMPLES / (prefix + "valid.jsonl"), "--out", folder)
            paths.append(folder / "counterfactual.jsonl")
            hashes.append(result["patch_sha256"])
        rows = [json.loads(line) for path in paths for line in path.read_bytes().splitlines()]
        base, tokenizer = _local_model(root / "model", rows)
        before = _loss(base, tokenizer, rows)
        report = _run("rebase", "--sequential-domains", *paths, "--target", root / "model",
                      "--adapter-out", root / "adapter", "--epochs", "5", "--lr", "0.003",
                      "--rank", "8", "--max-length", "512", "--kl-weight", "1")
        if report != json.loads((root / "adapter" / "manifest.json").read_bytes()):
            raise RuntimeError("saved training manifest differs from CLI")
        dataset_hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in paths]
        if dataset_hashes != [d["sha256"] for d in report["domains"]]:
            raise RuntimeError("training output is not bound to the exact hardening trajectories")
        loaded = PeftModel.from_pretrained(base, root / "adapter", local_files_only=True).eval()
        after = _loss(loaded, tokenizer, rows)
        return {
            "format": "graft-public-training/1", "model": "randomly initialized GPT-2, two layers, width 48",
            "model_seed": 17, "examples": len(rows), "patch_sha256": hashes, "ce_before": before, "ce_after": after,
            "adapter_reloaded": True, **{k: report[k] for k in ("settings", "steps", "kl_steps", "domains", "stages")},
            "scope": "In-sample assistant-token loss averaged over public training rows. No generation or holdout.",
        }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, allow_nan=False))
