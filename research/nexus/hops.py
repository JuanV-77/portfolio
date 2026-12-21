"""k-hop lookup: N node pairs (a -> f(a)) in random order, then SEP, start s, hop-count token K_k.
Answer = f^k(s). Needs k sequential lookups, so harder k genuinely needs more passes of the core.
Train on k<=3, test on k up to 6 (unseen difficulty = 'try something beyond what you've done')."""
import torch, time, argparse
import torch.nn.functional as F
from baseline import TransformerLM
from persist import PersistentNexus

N, SEP = 8, 8
KTOK = lambda k: N + 1 + k
VOCAB = N + 1 + 10


def batch(B, ks, gen):
    f = torch.randint(0, N, (B, N), generator=gen)
    order = torch.stack([torch.randperm(N, generator=gen) for _ in range(B)])
    a = order; b = torch.gather(f, 1, a)
    ctx = torch.stack([a, b], 2).flatten(1)
    s = torch.randint(0, N, (B,), generator=gen)
    k = ks[torch.randint(0, len(ks), (B,), generator=gen)]
    cur = s.clone()
    for step in range(int(k.max())):
        nxt = torch.gather(f, 1, cur[:, None]).squeeze(1)
        cur = torch.where(step < k, nxt, cur)
    x = torch.cat([ctx, torch.full((B, 1), SEP), s[:, None], (N + 1 + k)[:, None]], 1)
    return x, cur, k


def train_eval(name, model, args):
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)
    gen = torch.Generator().manual_seed(args.seed); t0 = time.time()
    tr_ks = torch.tensor([1, 2, 3])
    for s in range(args.steps):
        x, y, _ = batch(args.bs, tr_ks, gen)
        if isinstance(model, TransformerLM):
            loss = F.cross_entropy(model(x)[0][:, -1], y)
        else:
            loss, _ = model.loss(x, y)
        opt.zero_grad(); loss.backward(); torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0); opt.step()
        if s % args.log == 0: print(f"[{name}] step {s} loss {loss.item():.3f}", flush=True)
    model.eval(); g2 = torch.Generator().manual_seed(12345); row = []
    for k in range(1, 7):
        accs, deps, ow = [], [], []
        for _ in range(6):
            x, y, _ = batch(256, torch.tensor([k]), g2)
            if isinstance(model, TransformerLM):
                with torch.no_grad(): pred = model(x)[0][:, -1].argmax(-1)
                dep = torch.zeros(len(y)); conf = torch.zeros(len(y))
            else:
                pred, dep, conf = model.predict(x)
            ok = pred == y; accs.append(ok.float().mean().item()); deps.append(dep.mean().item())
            ow.append(((conf > 0.9) & ~ok).float().mean().item())
        row.append((k, sum(accs) / 6, sum(deps) / 6, sum(ow) / 6))
    ps = sum(p.numel() for p in model.parameters())
    print(f"\n[{name}] params={ps:,} train_time={time.time()-t0:.0f}s")
    print("  hops:      " + " ".join(f"{k:>6}{'*' if k>3 else ' '}" for k, *_ in row))
    print("  accuracy:  " + " ".join(f"{a:>7.3f}" for _, a, _, _ in row))
    print("  passes:    " + " ".join(f"{d:>7.2f}" for _, _, d, _ in row))
    print("  sure&wrong:" + " ".join(f"{o:>7.3f}" for _, _, _, o in row), "   (* = harder than any training example)\n")
    return row


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", type=int, default=2000); ap.add_argument("--bs", type=int, default=64)
    ap.add_argument("--lr", type=float, default=3e-3); ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--log", type=int, default=500); ap.add_argument("--which", default="base,fixed,fixed_deep,persist")
    args = ap.parse_args()
    for w in args.which.split(","):
        torch.manual_seed(args.seed)
        if w == "base": m = TransformerLM(VOCAB, d=64, n_layers=4, n_heads=4)
        else: m = PersistentNexus(VOCAB, mode=w)
        train_eval(w, m, args)
