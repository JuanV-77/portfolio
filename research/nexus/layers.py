"""Building blocks. Each piece is taken from a published design:
- RMSNorm / RoPE / SwiGLU: standard Transformer++ components.
- GatedAttention: sigmoid output gate after SDPA (Qwen, arXiv 2505.06708), optional sliding window, GQA.
- GatedDeltaNet: delta-rule linear recurrence with decay gate (Gated DeltaNet, ICLR'25). Naive
  per-step reference implementation; correct but slow. Needs a chunked kernel for real scale.
- HybridMixer: attention heads and linear heads in PARALLEL inside one layer (Hymba, ICLR'25).
"""
import math
import torch
import torch.nn as nn
import torch.nn.functional as F


class RMSNorm(nn.Module):
    def __init__(self, d, eps=1e-6):
        super().__init__()
        self.w = nn.Parameter(torch.ones(d))
        self.eps = eps

    def forward(self, x):
        return x * torch.rsqrt(x.pow(2).mean(-1, keepdim=True) + self.eps) * self.w


def rope_cache(T, dim, device, base=10000.0):
    inv = 1.0 / (base ** (torch.arange(0, dim, 2, device=device).float() / dim))
    f = torch.outer(torch.arange(T, device=device).float(), inv)
    return f.cos(), f.sin()


def apply_rope(x, cos, sin):  # x: (B,T,H,D)
    x1, x2 = x[..., 0::2], x[..., 1::2]
    c, s = cos[None, :, None, :], sin[None, :, None, :]
    return torch.stack([x1 * c - x2 * s, x1 * s + x2 * c], -1).flatten(-2)


class SwiGLU(nn.Module):
    def __init__(self, d, mult=8 / 3):
        super().__init__()
        h = int(d * mult)
        h = (h + 7) // 8 * 8
        self.w1, self.w2, self.w3 = nn.Linear(d, h, bias=False), nn.Linear(h, d, bias=False), nn.Linear(d, h, bias=False)

    def forward(self, x):
        return self.w2(F.silu(self.w1(x)) * self.w3(x))


def causal_mask(T, window, device):
    i = torch.arange(T, device=device)[:, None]
    j = torch.arange(T, device=device)[None, :]
    m = j <= i
    if window:
        m = m & (i - j < window)
    return m


class GatedAttention(nn.Module):
    """Multi-head causal attention (optionally GQA / sliding window) with sigmoid output gate."""

    def __init__(self, d_in, n_heads, head_dim, n_kv_heads=None, window=0, gate=True):
        super().__init__()
        self.h, self.hd, self.kv = n_heads, head_dim, n_kv_heads or n_heads
        self.window, self.use_gate = window, gate
        self.q = nn.Linear(d_in, n_heads * head_dim, bias=False)
        self.k = nn.Linear(d_in, self.kv * head_dim, bias=False)
        self.v = nn.Linear(d_in, self.kv * head_dim, bias=False)
        self.g = nn.Linear(d_in, n_heads * head_dim, bias=False) if gate else None

    def forward(self, x):
        B, T, _ = x.shape
        q = self.q(x).view(B, T, self.h, self.hd)
        k = self.k(x).view(B, T, self.kv, self.hd)
        v = self.v(x).view(B, T, self.kv, self.hd)
        cos, sin = rope_cache(T, self.hd, x.device)
        q, k = apply_rope(q, cos, sin), apply_rope(k, cos, sin)
        if self.kv != self.h:
            rep = self.h // self.kv
            k, v = k.repeat_interleave(rep, 2), v.repeat_interleave(rep, 2)
        q, k, v = (t.transpose(1, 2) for t in (q, k, v))
        mask = causal_mask(T, self.window, x.device)
        o = F.scaled_dot_product_attention(q, k, v, attn_mask=mask)
        o = o.transpose(1, 2)  # B,T,H,D
        if self.use_gate:
            o = o * torch.sigmoid(self.g(x).view(B, T, self.h, self.hd))
        return o  # (B,T,H,D), caller projects


class GatedDeltaNet(nn.Module):
    """S_t = a_t * S_{t-1} (I - b_t k k^T) + b_t v k^T ;  o_t = S_t q_t   (per head)."""

    def __init__(self, d_in, n_heads, head_dim):
        super().__init__()
        self.h, self.hd = n_heads, head_dim
        self.q = nn.Linear(d_in, n_heads * head_dim, bias=False)
        self.k = nn.Linear(d_in, n_heads * head_dim, bias=False)
        self.v = nn.Linear(d_in, n_heads * head_dim, bias=False)
        self.a = nn.Linear(d_in, n_heads, bias=True)   # decay gate
        self.b = nn.Linear(d_in, n_heads, bias=True)   # write strength
        self.g = nn.Linear(d_in, n_heads * head_dim, bias=False)  # output gate
        self.norm = RMSNorm(head_dim)
        nn.init.constant_(self.a.bias, 2.0)  # start with slow decay (long memory)

    def forward(self, x, state=None):
        B, T, _ = x.shape
        H, D = self.h, self.hd
        q = F.normalize(self.q(x).view(B, T, H, D), dim=-1)
        k = F.normalize(self.k(x).view(B, T, H, D), dim=-1)
        v = self.v(x).view(B, T, H, D)
        alpha = torch.sigmoid(self.a(x))
        beta = torch.sigmoid(self.b(x))
        S = x.new_zeros(B, H, D, D) if state is None else state
        outs = []
        for t in range(T):
            kt, vt, qt = k[:, t], v[:, t], q[:, t]
            at, bt = alpha[:, t, :, None, None], beta[:, t, :, None, None]
            Sk = torch.einsum("bhvk,bhk->bhv", S, kt)
            S = at * (S - bt * Sk[..., None] * kt[..., None, :]) + bt * vt[..., None] * kt[..., None, :]
            outs.append(torch.einsum("bhvk,bhk->bhv", S, qt))
        o = torch.stack(outs, 1)  # B,T,H,D
        o = self.norm(o) * F.silu(self.g(x).view(B, T, H, D))
        return o, S


class HybridMixer(nn.Module):
    """Parallel attention + linear heads in one layer (Hymba-style)."""

    def __init__(self, d, n_attn, n_lin, head_dim, window, n_kv=None):
        super().__init__()
        self.attn = GatedAttention(d, n_attn, head_dim, n_kv, window) if n_attn else None
        self.lin = GatedDeltaNet(d, n_lin, head_dim) if n_lin else None
        self.na = RMSNorm(head_dim) if n_attn else None
        self.out = nn.Linear((n_attn + n_lin) * head_dim, d, bias=False)

    def forward(self, x, state=None):
        parts, new_state = [], None
        if self.attn is not None:
            parts.append(self.na(self.attn(x)))
        if self.lin is not None:
            o, new_state = self.lin(x, state)
            parts.append(o)
        o = torch.cat(parts, 2)
        return self.out(o.flatten(2)), new_state


def init_weights(model, std=0.02):
    """GPT-style init so tied-embedding logits start small (loss ~ ln(vocab))."""
    for m in model.modules():
        if isinstance(m, nn.Linear):
            nn.init.normal_(m.weight, std=std)
            if m.bias is not None and not getattr(m, "keep_bias", False):
                pass
        elif isinstance(m, nn.Embedding):
            nn.init.normal_(m.weight, std=std)
