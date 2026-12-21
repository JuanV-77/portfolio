"""Nexus v0: hybrid backbone + looped core with learned per-token halting.

   tokens -> embed -> [prelude blocks] -> [shared core block(s) x up to R loops, ACT halting]
          -> [coda blocks] -> norm -> head

Every block = HybridMixer (parallel gated-attention + gated-delta heads) + SwiGLU.
Attention is sliding-window except every `global_every`-th block (global).
Loop: the shared core is re-applied; a halt unit per token decides how much each
iteration contributes (ACT-style weighted mix). A ponder cost pushes toward fewer loops.
NOT yet implemented: hard token skipping at inference, split/merge (divide & conquer).
"""
import torch
import torch.nn as nn
from layers import RMSNorm, SwiGLU, HybridMixer, init_weights


class NexusBlock(nn.Module):
    def __init__(self, d, n_attn, n_lin, head_dim, window):
        super().__init__()
        self.n1, self.n2 = RMSNorm(d), RMSNorm(d)
        self.mix = HybridMixer(d, n_attn, n_lin, head_dim, window)
        self.mlp = SwiGLU(d)

    def forward(self, x, state=None):
        o, st = self.mix(self.n1(x), state)
        x = x + o
        return x + self.mlp(self.n2(x)), st


class NexusLM(nn.Module):
    def __init__(self, vocab, d=128, head_dim=32, n_attn=2, n_lin=2, window=32,
                 n_prelude=1, n_core=2, n_coda=1, max_loops=3, global_every=4, ponder_cost=0.01):
        super().__init__()
        self.emb = nn.Embedding(vocab, d)
        mk = lambda i: NexusBlock(d, n_attn, n_lin, head_dim, 0 if (i + 1) % global_every == 0 else window)
        n = 0
        self.prelude = nn.ModuleList(); self.core = nn.ModuleList(); self.coda = nn.ModuleList()
        for lst, cnt in ((self.prelude, n_prelude), (self.core, n_core), (self.coda, n_coda)):
            for _ in range(cnt):
                lst.append(mk(n)); n += 1
        self.R, self.ponder_cost = max_loops, ponder_cost
        self.loop_emb = nn.Parameter(torch.zeros(max_loops, d))
        self.halt = nn.Linear(d, 1)
        init_weights(self)
        nn.init.constant_(self.halt.bias, -1.0)
        for blk in list(self.prelude) + list(self.core) + list(self.coda):
            if blk.mix.lin is not None:
                nn.init.constant_(blk.mix.lin.a.bias, 2.0); nn.init.zeros_(blk.mix.lin.b.bias)
        self.norm = RMSNorm(d)
        self.head = nn.Linear(d, vocab, bias=False)
        self.head.weight = self.emb.weight

    def forward(self, idx, states=None):
        x = self.emb(idx)
        for b in self.prelude:
            x, _ = b(x)
        # --- recurrent core with ACT halting ---
        h, remain = x, torch.ones_like(x[..., :1])
        out, exp_steps = torch.zeros_like(x), torch.zeros_like(remain)
        for r in range(self.R):
            h = h + self.loop_emb[r]
            for b in self.core:
                h, _ = b(h)
            p = torch.sigmoid(self.halt(h)) if r < self.R - 1 else torch.ones_like(remain)
            w = remain * p
            out = out + w * h
            exp_steps = exp_steps + w * (r + 1)
            remain = remain * (1 - p)
        x = out
        for b in self.coda:
            x, _ = b(x)
        logits = self.head(self.norm(x))
        return logits, {"ponder": exp_steps.mean(), "aux_loss": self.ponder_cost * exp_steps.mean()}
