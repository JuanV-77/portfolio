"""Step 1: persistence + verifier-gated loop.

The shared core is applied up to R times. After every pass the model (a) reads out an answer and
(b) emits a verifier score: "I believe this answer is correct". It may stop ONLY when the verifier
is confident (> theta). There is no learned "give up / save compute" signal, so the default is to keep
trying until verified or out of budget. The verifier is trained on whether each pass's answer was
actually right, so confidence is earned, not assumed.

mode="fixed"       : always R passes, loss on the last pass only                (control)
mode="fixed_deep"  : always R passes, loss on every pass (deep supervision)     (control for TRM-style confound)
mode="persist"     : verifier-gated halting + deep supervision + verifier loss  (the idea)
"""
import math
import torch
import torch.nn as nn
import torch.nn.functional as F
from layers import RMSNorm, init_weights
from nexus import NexusBlock


class PersistentNexus(nn.Module):
    def __init__(self, vocab, d=64, head_dim=16, n_attn=2, n_lin=2, window=32, n_prelude=1, n_core=2,
                 max_loops=6, mode="persist", theta=0.9, sharp=4.0):
        super().__init__()
        self.mode, self.R, self.theta, self.sharp = mode, max_loops, theta, sharp
        self.emb = nn.Embedding(vocab, d)
        self.prelude = nn.ModuleList(NexusBlock(d, n_attn, n_lin, head_dim, window) for _ in range(n_prelude))
        self.core = nn.ModuleList(NexusBlock(d, n_attn, n_lin, head_dim, window) for _ in range(n_core))
        self.loop_emb = nn.Parameter(torch.zeros(max_loops, d))
        self.norm = RMSNorm(d)
        self.head = nn.Linear(d, vocab, bias=False)
        self.verif = nn.Linear(d, 1)
        init_weights(self)
        self.head.weight = self.emb.weight
        for blk in list(self.prelude) + list(self.core):
            nn.init.constant_(blk.mix.lin.a.bias, 2.0); nn.init.zeros_(blk.mix.lin.b.bias)
        nn.init.constant_(self.verif.bias, -2.0)  # start unconvinced: default is to keep going

    def passes(self, idx):
        """Return per-pass answer logits (B,R,V) and verifier logits (B,R), read at the last position."""
        x = self.emb(idx)
        for b in self.prelude:
            x, _ = b(x)
        h, L, C = x, [], []
        for r in range(self.R):
            h = h + self.loop_emb[r]
            for b in self.core:
                h, _ = b(h)
            last = h[:, -1]
            L.append(self.head(self.norm(last))); C.append(self.verif(last).squeeze(-1))
        return torch.stack(L, 1), torch.stack(C, 1)

    def halt_weights(self, C):
        """w_r = p_r * prod_{j<r}(1-p_j); p_r from detached verifier confidence; last pass absorbs the rest."""
        tau = math.log(self.theta / (1 - self.theta))
        p = torch.sigmoid(self.sharp * (C.detach() - tau))
        p = torch.cat([p[:, :-1], torch.ones_like(p[:, -1:])], 1)
        keep = torch.cumprod(torch.cat([torch.ones_like(p[:, :1]), 1 - p[:, :-1]], 1), 1)
        return p * keep  # (B,R), sums to 1

    def loss(self, idx, y, deep=0.5):
        L, C = self.passes(idx)
        B, R, V = L.shape
        ce = lambda lg: F.cross_entropy(lg, y)
        stats = {}
        if self.mode == "fixed":
            return ce(L[:, -1]), stats
        deep_term = sum(ce(L[:, r]) for r in range(R)) / R
        if self.mode == "fixed_deep":
            return deep * deep_term + ce(L[:, -1]), stats
        w = self.halt_weights(C)
        mix = (w[..., None] * F.softmax(L, -1)).sum(1)
        nll = -torch.log(mix.gather(1, y[:, None]).squeeze(1) + 1e-9).mean()
        correct = (L.argmax(-1) == y[:, None]).float().detach()
        ver = F.binary_cross_entropy_with_logits(C, correct)
        return nll + deep * deep_term + 0.5 * ver, stats

    @torch.no_grad()
    def predict(self, idx):
        """Hard halting: first pass whose verifier clears theta, else the last pass. Returns pred, depth, conf."""
        L, C = self.passes(idx)
        if self.mode != "persist":
            B = idx.shape[0]
            return L[:, -1].argmax(-1), torch.full((B,), float(self.R)), torch.zeros(B)
        tau = math.log(self.theta / (1 - self.theta))
        ok = C > tau
        ok[:, -1] = True
        depth = ok.float().argmax(1)  # first True
        pred = L.argmax(-1).gather(1, depth[:, None]).squeeze(1)
        conf = torch.sigmoid(C).gather(1, depth[:, None]).squeeze(1)
        return pred, depth.float() + 1, conf
