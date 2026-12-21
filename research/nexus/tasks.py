"""Synthetic capability tests (MAD-style unit tests, arXiv 2403.17844).
MQAR: multi-query associative recall. Sequence = k1 v1 k2 v2 ... kN vN | q_i ... ; model must output v for each repeated key."""
import torch


def mqar_batch(B, n_pairs, n_queries, vocab_keys=64, vocab_vals=64, device="cpu", gen=None):
    K0, V0 = 1, 1 + vocab_keys           # token ids: 0=pad/sep
    vocab = 1 + vocab_keys + vocab_vals
    keys = torch.stack([torch.randperm(vocab_keys, generator=gen)[:n_pairs] for _ in range(B)]) + K0
    vals = torch.randint(0, vocab_vals, (B, n_pairs), generator=gen) + V0
    ctx = torch.stack([keys, vals], 2).flatten(1)                      # B, 2N
    qi = torch.stack([torch.randperm(n_pairs, generator=gen)[:n_queries] for _ in range(B)])
    qk = torch.gather(keys, 1, qi); qv = torch.gather(vals, 1, qi)
    q = torch.stack([qk, qv], 2).flatten(1)                            # B, 2Q  (key then answer)
    seq = torch.cat([ctx, q], 1)
    x, y = seq[:, :-1], seq[:, 1:].clone()
    mask = torch.zeros_like(y, dtype=torch.bool)
    start = ctx.shape[1]
    mask[:, start::2] = True  # positions predicting the answer after each query key
    y[~mask] = -100
    return x.to(device), y.to(device), vocab
