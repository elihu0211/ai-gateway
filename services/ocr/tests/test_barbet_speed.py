"""The faster decoding of the full model gives what the unchanged code gives, to the bit.

The generation loop runs against a made-up decoder. The changes to the decoder itself need its code, which comes
with the model's files, and the Apple GPU: those tests are skipped without either.

    uv run --project services/ocr python -m unittest discover -s services/ocr/tests
"""
import pathlib
import sys
import types
import unittest
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

import torch  # noqa: E402
from sikadeer_ocr.model import SikaDeerOCR  # noqa: E402

from config import load_config  # noqa: E402
from recognizers import barbet_speed  # noqa: E402

VOCAB, EOS = 32, 1
DECODER = load_config().models.sikadeer_full / "barbet"


class ScriptedModel:
    """Stands in for SikaDeerOCR: sample k says scripts[k] whatever it sees. An image is the number of its sample."""

    generate: Any  # the loop under test

    def __init__(self, scripts: list[list[int]]):
        self.scripts = scripts
        self.ids = {"eos": EOS}
        self.tok = types.SimpleNamespace(decode=lambda seq, skip_special_tokens: " ".join(map(str, seq)))
        self.llm = types.SimpleNamespace(model=self.decoder, lm_head=lambda hidden: hidden * 8.0)
        self.samples: list[int] = []
        self.said: list[list[int]] = []
        self.fed: list[list[int]] = []

    def prompt_ids(self, task: str) -> list[int]:
        return [0] * len(task)

    def image_tokens(self, images: torch.Tensor, sizes: torch.Tensor):
        self.samples = images[:, 0].tolist()
        return None, [torch.zeros(3, 4)] * len(self.samples)

    def build_inputs(self, vis: list, tasks: list[str]):
        return torch.zeros(len(vis), 5, 4), None

    def decoder(self, inputs_embeds=None, input_ids=None, past_key_values=None, **_):
        at = 0 if past_key_values is None else past_key_values + 1
        if input_ids is None:
            self.said, self.fed = [], []
        else:
            self.fed.append(input_ids[:, 0].tolist())
        said = [self.scripts[k][at] if at < len(self.scripts[k]) else 2 for k in self.samples]
        self.said.append(said)
        hidden = torch.nn.functional.one_hot(torch.tensor(said), VOCAB).float()[:, None, :]
        return types.SimpleNamespace(last_hidden_state=hidden, past_key_values=at)


def read(generate, scripts, tasks, **options):
    model = ScriptedModel(scripts)
    model.generate = types.MethodType(generate, model)
    images = torch.arange(len(scripts))[:, None]
    texts, info = model.generate(images, images, tasks, return_info=True, **options)
    return texts, info, model


class Loop(unittest.TestCase):
    scripts = [[5, 6, 7, EOS],  # ends early
               [10 + n % 17 for n in range(20)] + [EOS],  # ends late
               [3, 4] + [8, 9] * 40,  # repeats itself
               [11 + n % 13 for n in range(60)]]  # never ends: the limit does

    def same(self, scripts, tasks, **options):
        texts, info, model = read(barbet_speed._generate, scripts, tasks, **options)
        expected_texts, expected_info, _ = read(SikaDeerOCR.generate, scripts, tasks, **options)
        self.assertEqual(texts, expected_texts)
        self.assertEqual(info, expected_info)
        self.assertEqual(model.fed, model.said[:len(model.fed)], "a step did not get the token before it")
        return info

    def test_every_way_of_stopping(self):
        info = self.same(self.scripts, ["text"] * 4, max_new_tokens=100, caps=[50, 50, 70, 30])
        self.assertEqual([i["stop"] for i in info], ["eos", "eos", "loop", "cap"])

    def test_without_the_loop_guard_and_without_limits_of_their_own(self):
        info = self.same(self.scripts, ["text"] * 4, max_new_tokens=40, guard=False)
        self.assertEqual([i["stop"] for i in info], ["eos", "eos", "cap", "cap"])

    def test_instructions_of_different_lengths(self):
        self.same(self.scripts, ["kv", "text", "kv", "text"], max_new_tokens=30)


@unittest.skipUnless((DECODER / "modeling_barbet.py").is_file() and torch.backends.mps.is_available(),
                     "needs the full model's decoder code and the Apple GPU")
class Decoder(unittest.TestCase):
    """A small decoder of the same code with random weights: a prompt, more of a prompt, then single steps."""

    def passes(self, model) -> list[torch.Tensor]:
        inputs = torch.randn(2, 77 + 40, 64, generator=torch.Generator().manual_seed(1)).to("mps", torch.bfloat16)
        seen = []
        with torch.no_grad(), torch.autocast("mps", dtype=torch.bfloat16):
            cache = None
            for part in (inputs[:, :77], inputs[:, 77:117]):
                out = model(inputs_embeds=part, past_key_values=cache, use_cache=True, return_dict=True)
                cache = out.past_key_values
                seen += [out.last_hidden_state] + [s.clone() for s in cache.ssm_cache if s is not None]
            for token in (3, 14, 15):
                out = model(input_ids=torch.tensor([[token], [token + 1]], device="mps"), past_key_values=cache,
                            use_cache=True, return_dict=True)
                seen.append(out.last_hidden_state)
        return [value.cpu() for value in seen]

    def test_the_changed_decoder_gives_the_same_bits(self):
        from transformers import AutoConfig, AutoModelForCausalLM

        torch.manual_seed(0)
        shape = AutoConfig.from_pretrained(
            str(DECODER), trust_remote_code=True, local_files_only=True, vocab_size=97, hidden_size=64,
            intermediate_size=96, num_hidden_layers=4, num_attention_heads=4, num_key_value_heads=2, head_dim=16,
            global_attention_layers=[0, 2], mamba_layers=[1, 3], mamba_d_state=8)
        llm = AutoModelForCausalLM.from_config(shape, trust_remote_code=True)
        for parameter in llm.parameters():  # a new decoder's scales and biases are 0 or 1, which would hide rounding
            if parameter.dim() == 1:
                torch.nn.init.uniform_(parameter, 0.5, 1.5)
        llm.to(torch.bfloat16).to("mps").eval()
        expected = self.passes(llm.model)
        barbet_speed.scan_in_kernel(llm.model)
        barbet_speed.share_rotary(llm.model)
        for at, (value, other) in enumerate(zip(self.passes(llm.model), expected, strict=True)):
            self.assertTrue(torch.equal(value, other), f"output {at} differs by {(value - other).abs().max()}")


if __name__ == "__main__":
    unittest.main()
