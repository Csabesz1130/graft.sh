"""One real CPU forward edit and PEFT reload on a tiny local Llama. No downloads."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from tests.support import graft

HAVE = all(importlib.util.find_spec(name) for name in ("torch", "transformers", "peft", "tokenizers"))


@unittest.skipUnless(HAVE, "needs graft-sh[train]")
class TinyLlama(unittest.TestCase):
    def test_rebase_loads_single_layer_and_preserves_calibration_logits(self):
        import torch
        from peft import PeftModel
        from tokenizers import Tokenizer, models, pre_tokenizers
        from transformers import LlamaConfig, LlamaForCausalLM, PreTrainedTokenizerFast

        with tempfile.TemporaryDirectory() as tmp, torch.random.fork_rng(devices=[]):
            root = Path(tmp)
            torch.default_generator.manual_seed(42)
            vocab = {token: i for i, token in enumerate(("<pad>", "<unk>", "<eos>", "edit", "keep", "yes", "no"))}
            tokenizer = Tokenizer(models.WordLevel(vocab, unk_token="<unk>"))
            tokenizer.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
            fast = PreTrainedTokenizerFast(tokenizer_object=tokenizer, pad_token="<pad>", unk_token="<unk>",
                                           eos_token="<eos>", model_input_names=["input_ids", "attention_mask"])
            fast.chat_template = ("{% for m in messages %}{{ m['content'] }} "
                                  "{% if m['role'] == 'assistant' %}<eos>{% endif %}{% endfor %}")
            fast.save_pretrained(root / "model")
            cfg = LlamaConfig(vocab_size=len(vocab), hidden_size=32, intermediate_size=64, num_hidden_layers=2,
                              num_attention_heads=2, num_key_value_heads=2, max_position_embeddings=32,
                              pad_token_id=0, eos_token_id=2, bos_token_id=1, tie_word_embeddings=False)
            model = LlamaForCausalLM(cfg).eval()
            with torch.no_grad():
                model.lm_head.weight.copy_(torch.eye(len(vocab), 32))
                # Ensure that the raw model emits an ordinary wrong word before editing.
                winner = int(model(input_ids=torch.tensor([[3]])).logits[0, 0].argmax())
                weight = model.lm_head.weight
                weight[[winner, 6]] = weight[[6, winner]]
            model.save_pretrained(root / "model")
            with torch.inference_mode():
                before = model(input_ids=torch.tensor([[3], [4]])).logits
            answer = "yes"
            for name in ("cases", "rules"):
                (root / "genome" / name).mkdir(parents=True)
            (root / "genome/rules/word.toml").write_text('statement = "Return the required word."')
            (root / "genome/cases/word.jsonl").write_text(json.dumps({
                "id": "word", "split": "train", "messages": [{"role": "user", "content": "edit"}],
                "reference": answer, "verify": [{"type": "equals", "value": answer}]}))
            (root / "protect.jsonl").write_text(json.dumps({"messages": [{"role": "user", "content": "keep"}]}))
            (root / "graft.toml").write_text("""
[models.tiny]
path = "model"
device = "cpu"
max_new_tokens = 2
[rebase]
ladder = ["zero-shot", "nullspace"]
samples = 0
[trainer]
replay = "protect.jsonl"
[trainer.nullspace]
ridge = 1e-10
rank = 2
""")
            code, out, err = graft("rebase", "--target", "tiny", cwd=root)
            self.assertEqual(code, 0, out + err)
            cert = json.loads(next(root.rglob("certificate.json")).read_text())
            stage = cert["ladder"][-1]
            self.assertEqual(stage["stage"], "nullspace 1")
            self.assertEqual(stage["nullspace"]["edit_positions"], 2)
            self.assertEqual(stage["nullspace"]["protected_positions"], 1)
            adapted = PeftModel.from_pretrained(model, str(root / cert["graft"]["adapter"])).eval()
            layers = [name for name, _ in adapted.named_modules() if name.endswith(".lora_A")]
            self.assertEqual(layers, ["base_model.model.model.layers.1.mlp.down_proj.lora_A"])
            with torch.inference_mode():
                after = adapted(input_ids=torch.tensor([[3], [4]])).logits
            self.assertEqual(after[0, 0].argmax().item(), vocab[answer])
            torch.testing.assert_close(after[1], before[1], atol=1e-5, rtol=1e-5)
