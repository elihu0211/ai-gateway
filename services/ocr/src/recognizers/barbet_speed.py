"""The full model's decoding made faster on the Apple GPU without changing what it computes.

The decoder's code is one of the model's files, which fetch.sh checks by hash, and the generation loop belongs to the
sikadeer_ocr package, so both are replaced here, on the loaded model. Each replacement does the same floating-point
operations on the same values; what differs is how many go to the GPU in one call, how often the same one is done and
when the CPU waits. Tokens and probabilities stay the same to the bit.
"""
from __future__ import annotations

import functools
import types
from typing import Any

import torch
import torch.nn.functional as F
from sikadeer_ocr.model import find_loop

SCAN_RUN = 64  # positions x batch whose states are kept at once: about 50 MB

# The recurrence of the selective scan, state = state * decay + input, one thread for each element of the state. In
# FP32 like the loop it replaces, and with no fused multiply-add, which would round once where the loop rounds twice.
RECURRENCE = """
#include <metal_stdlib>
using namespace metal;
#pragma METAL fp contract(off)
kernel void recur(device float* states, device const float* decay, device const float* inputs,
                  device const float* initial, constant uint& positions, constant uint& heads, constant uint& size,
                  uint3 at [[thread_position_in_grid]]) {  // element of a head, head, sample
    float state = initial[(at.z * heads + at.y) * size + at.x];
    for (uint position = 0; position < positions; position++) {
        uint head = (at.z * positions + position) * heads + at.y;
        float kept = state * decay[head];
        state = kept + inputs[head * size + at.x];
        states[head * size + at.x] = state;
    }
}
"""


def speed_up(model: Any) -> None:
    """For a model loaded on the Apple GPU. On the CPU these gain nothing, and its vector instructions would not give
    the same bits."""
    decoder = model.llm.model
    decode_ahead(model)
    scan_in_kernel(decoder)
    share_rotary(decoder)


def decode_ahead(model: Any) -> None:
    model.generate = types.MethodType(_generate, model)


def scan_in_kernel(decoder: Any) -> None:
    recurrence = torch.mps.compile_shader(RECURRENCE)
    for layer in decoder.layers:
        if layer.layer_type == "mamba":
            layer.mixer._selective_scan = types.MethodType(functools.partial(_selective_scan, recurrence), layer.mixer)


def share_rotary(decoder: Any) -> None:
    """Every attention layer computes the same cosines and sines for the same positions: once a pass is enough.
    With RoPE scaling the layers may differ, so then each keeps its own."""
    if decoder.config.rope_scaling:
        return
    rotaries = [layer.mixer.rotary_emb for layer in decoder.layers if layer.layer_type != "mamba"]
    last: list[Any] = [None, None, None]  # positions, dtype and what they gave

    def forward(position_ids: torch.Tensor, dtype: torch.dtype, *, scaling_branch: str | None = None) -> Any:
        if position_ids is not last[0] or dtype != last[1]:  # every pass makes its own positions
            result = type(rotaries[0]).forward(rotaries[0], position_ids, dtype, scaling_branch=scaling_branch)
            last[:] = position_ids, dtype, result
        return last[2]

    for rotary in rotaries:
        rotary.forward = forward


def _selective_scan(recurrence: Any, self: Any, x: torch.Tensor, b_proj: torch.Tensor, c_proj: torch.Tensor,
                    dt: torch.Tensor, z: torch.Tensor,
                    initial_state: torch.Tensor | None = None) -> tuple[torch.Tensor, torch.Tensor]:
    """BarbetMambaMixer._selective_scan, which sends the GPU about a dozen small operations for every position of a
    prompt, each waiting for the one before. Here the recurrence is one kernel for a run of positions, and the rest,
    which does not depend on the order, is computed for the whole run at once."""
    original = type(self)._selective_scan
    batch, length, _ = x.shape
    if length == 1:  # a decoding step: nothing to gain
        return original(self, x, b_proj, c_proj, dt, z, initial_state)
    dtype = x.dtype
    xs = x.view(batch, length, self.num_heads, self.head_dim)
    bs = b_proj.view(batch, length, self.num_groups, self.d_state)
    cs = c_proj.view(batch, length, self.num_groups, self.d_state)
    state = (xs.new_zeros(batch, self.num_heads, self.head_dim, self.d_state) if initial_state is None
             else initial_state.to(dtype=dtype))
    group_for_head = torch.arange(self.num_heads, device=x.device) // (self.num_heads // self.num_groups)
    a = -torch.exp(self.A_log.float()).to(dtype=dtype)
    d = self.D.to(dtype=dtype)
    dt_bias = self.dt_bias.to(dtype=dtype)
    run = max(1, SCAN_RUN // batch)
    outputs = []
    for start in range(0, length, run):
        part = slice(start, start + run)
        step = F.softplus(dt[:, part] + dt_bias)  # (batch, run, heads)
        decay = torch.exp(step * a)
        values = xs[:, part]
        inputs = (step[:, :, :, None, None] * bs[:, part].index_select(2, group_for_head)[:, :, :, None, :]
                  * values[:, :, :, :, None])
        if not (decay.dtype == inputs.dtype == torch.float32):  # autocast runs softplus in FP32; without it, BF16
            return original(self, x, b_proj, c_proj, dt, z, initial_state)
        states = torch.empty_like(inputs)
        size = self.head_dim * self.d_state
        recurrence.recur(states, decay.contiguous(), inputs.contiguous(), state.float().contiguous(), values.shape[1],
                         self.num_heads, size, threads=(size, self.num_heads, batch))
        state = states[:, -1].clone()
        y = (states * cs[:, part].index_select(2, group_for_head)[:, :, :, None, :]).sum(dim=-1)
        outputs.append((y + d[None, None, :, None] * values).reshape(batch, values.shape[1], self.inner_size))
    y = torch.cat(outputs, dim=1)
    return self._rmsnorm_gated(y, z.reshape(batch, length, self.inner_size)), state


class _Sent:
    """The tokens of a step on their way to the CPU, so that the next step can be encoded in the meantime."""

    def __init__(self, probs: torch.Tensor, tokens: torch.Tensor):
        self.next = tokens
        # non_blocking: the GPU writes straight into these, so they are not to be read before the event is done
        self.probs = probs.to("cpu", non_blocking=True)
        self.tokens = tokens.to("cpu", non_blocking=True)
        self.event = None
        if tokens.device.type == "mps":
            self.event = torch.mps.Event()
            self.event.record()  # commits: the GPU starts on everything encoded so far

    def read(self) -> tuple[list[int], list[float]]:
        if self.event is not None:
            self.event.synchronize()
        return self.tokens.tolist(), self.probs.tolist()


@torch.no_grad()
def _generate(self: Any, images: torch.Tensor, sizes: torch.Tensor, tasks: list[str], max_new_tokens: int = 1024,
              caps: list[int] | None = None, guard: bool = True, return_info: bool = False) -> Any:
    """SikaDeerOCR.generate, except that the GPU gets the next step before the CPU reads this one's tokens, and that
    one read serves the whole batch instead of two for every sample. The step encoded after the last token is thrown
    away."""
    plen = [len(self.prompt_ids(t)) for t in tasks]
    if len(set(plen)) > 1:  # instructions of different lengths: decode per length
        texts, infos = [None] * len(tasks), [None] * len(tasks)
        for n in sorted(set(plen)):
            ks = [k for k, m in enumerate(plen) if m == n]
            t, f = self.generate(images[ks], sizes[ks], [tasks[k] for k in ks], max_new_tokens,
                                 [caps[k] for k in ks] if caps is not None else None, guard, True)
            for k, a, c in zip(ks, t, f):
                texts[k], infos[k] = a, c
        return (texts, infos) if return_info else texts
    _, vis = self.image_tokens(images, sizes)
    x, _ = self.build_inputs(vis, tasks)
    assert len({v.shape[0] for v in vis}) == 1, "group by grid shape"
    b = x.shape[0]
    limits: list[int] = [min(max_new_tokens, c) for c in caps] if caps is not None else [max_new_tokens] * b
    stop: list[str | None] = [None] * b
    outs: list[list[int]] = [[] for _ in range(b)]
    probs: list[list[float]] = [[] for _ in range(b)]

    def send(output: Any) -> _Sent:
        p, nxt = self.llm.lm_head(output.last_hidden_state[:, -1]).float().softmax(-1).max(-1)
        return _Sent(p, nxt)

    o = self.llm.model(inputs_embeds=x, use_cache=True, return_dict=True)
    sent = send(o)
    for _ in range(max(limits)):
        o = self.llm.model(input_ids=sent.next[:, None], past_key_values=o.past_key_values, use_cache=True,
                           return_dict=True)
        following = send(o)
        tokens, values = sent.read()
        sent = following
        for i in range(b):
            if stop[i] is not None:
                continue
            t = tokens[i]
            if t == self.ids["eos"]:
                stop[i] = "eos"
                continue
            outs[i].append(t)
            probs[i].append(values[i])
            cut = find_loop(outs[i]) if guard and len(outs[i]) % 8 == 0 else 0
            if cut:
                del outs[i][-cut:], probs[i][-cut:]
                stop[i] = "loop"
            elif len(outs[i]) >= limits[i]:
                stop[i] = "cap"
        if all(st is not None for st in stop):
            break
    texts = [self.tok.decode(seq, skip_special_tokens=True) for seq in outs]
    if return_info:
        return texts, [dict(stop=st or "cap", tokens=seq, probs=pr) for st, seq, pr in zip(stop, outs, probs)]
    return texts
