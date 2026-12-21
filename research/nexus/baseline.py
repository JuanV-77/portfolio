"""Reference: a plain decoder-only Transformer in the spirit of 'Attention Is All You Need',
with the standard modern defaults (pre-norm RMSNorm, RoPE, SwiGLU). No tricks."""
import torch.nn as nn
import torch.nn.functional as F
from layers import RMSNorm, SwiGLU, GatedAttention, init_weights


class Block(nn.Module):
    def __init__(self, d, n_heads):
        super().__init__()
        self.n1, self.n2 = RMSNorm(d), RMSNorm(d)
        self.attn = GatedAttention(d, n_heads, d // n_heads, gate=False)  # vanilla MHA, global causal
        self.proj = nn.Linear(d, d, bias=False)
        self.mlp = SwiGLU(d)

    def forward(self, x):
        x = x + self.proj(self.attn(self.n1(x)).flatten(2))
        return x + self.mlp(self.n2(x))


class TransformerLM(nn.Module):
    def __init__(self, vocab, d=128, n_layers=4, n_heads=4):
        super().__init__()
        self.emb = nn.Embedding(vocab, d)
        self.blocks = nn.ModuleList(Block(d, n_heads) for _ in range(n_layers))
        self.norm = RMSNorm(d)
        self.head = nn.Linear(d, vocab, bias=False)
        init_weights(self)
        self.head.weight = self.emb.weight

    def forward(self, idx):
        x = self.emb(idx)
        for b in self.blocks:
            x = b(x)
        return self.head(self.norm(x)), {}
