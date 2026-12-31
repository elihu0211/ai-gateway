"""讓完整模型在 Apple GPU 上解碼更快且不改變其計算。

decoder 的程式碼是模型檔之一（fetch.sh 以雜湊檢查），生成迴圈屬於 sikadeer_ocr 套件，因此兩者都在這裡、在已載入模型上替
換。每個替換對相同值做相同浮點運算；不同的是一次呼叫送多少到 GPU、相同運算做幾次以及 CPU 何時等待。token 與機率逐位元相
同。
"""
from __future__ import annotations

import functools
import types
from typing import Any

import torch
import torch.nn.functional as F
from sikadeer_ocr.model import find_loop

SCAN_RUN = 64  # 同時保留狀態的 positions x batch：約 50 MB

# selective scan 的遞迴 state = state * decay + input，每個 state 元素一個執行緒。如所取代的迴圈用 FP32，且不用 fused
# multiply-add（它只捨入一次，迴圈捨入兩次）。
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
    """用於載入在 Apple GPU 的模型。在 CPU 上這些沒有收益，且其向量指令不會給出相同位元。"""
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
    """每個 attention 層對相同位置計算相同的 cos 與 sin：每次 pass 一次就夠。有 RoPE scaling 時各層可能不同，屆時各自
    保留。"""
    if decoder.config.rope_scaling:
        return
    rotaries = [layer.mixer.rotary_emb for layer in decoder.layers if layer.layer_type != "mamba"]
    last: list[Any] = [None, None, None]  # positions、dtype 與其結果

    def forward(position_ids: torch.Tensor, dtype: torch.dtype, *, scaling_branch: str | None = None) -> Any:
        if position_ids is not last[0] or dtype != last[1]:  # 每次 pass 自建 positions
            result = type(rotaries[0]).forward(rotaries[0], position_ids, dtype, scaling_branch=scaling_branch)
            last[:] = position_ids, dtype, result
        return last[2]

    for rotary in rotaries:
        rotary.forward = forward


def _selective_scan(recurrence: Any, self: Any, x: torch.Tensor, b_proj: torch.Tensor, c_proj: torch.Tensor,
                    dt: torch.Tensor, z: torch.Tensor,
                    initial_state: torch.Tensor | None = None) -> tuple[torch.Tensor, torch.Tensor]:
    """BarbetMambaMixer._selective_scan：對 prompt 每個位置送約十多個小運算到 GPU，各自等前一個。這裡遞迴是對一段位置的單一
    kernel，其餘與順序無關者整段一次算完。"""
    original = type(self)._selective_scan
    batch, length, _ = x.shape
    if length == 1:  # 解碼步驟：沒有可得的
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
        if not (decay.dtype == inputs.dtype == torch.float32):  # autocast 以 FP32 執行 softplus；沒有它則 BF16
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
    """某步的 token 正傳往 CPU，使下一步可同時編碼。"""

    def __init__(self, probs: torch.Tensor, tokens: torch.Tensor):
        self.next = tokens
        # non_blocking：GPU 直接寫入，事件完成前不得讀取
        self.probs = probs.to("cpu", non_blocking=True)
        self.tokens = tokens.to("cpu", non_blocking=True)
        self.event = None
        if tokens.device.type == "mps":
            self.event = torch.mps.Event()
            self.event.record()  # commit：GPU 開始執行目前已編碼的全部

    def read(self) -> tuple[list[int], list[float]]:
        if self.event is not None:
            self.event.synchronize()
        return self.tokens.tolist(), self.probs.tolist()


@torch.no_grad()
def _generate(self: Any, images: torch.Tensor, sizes: torch.Tensor, tasks: list[str], max_new_tokens: int = 1024,
              caps: list[int] | None = None, guard: bool = True, return_info: bool = False) -> Any:
    """SikaDeerOCR.generate，但 GPU 在 CPU 讀此步 token 前就拿到下一步，且整批讀一次，而非每個樣本兩次。最後 token 之後編碼
    的步驟丟棄。"""
    plen = [len(self.prompt_ids(t)) for t in tasks]
    if len(set(plen)) > 1:  # 指令長度不同：依長度分別解碼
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
