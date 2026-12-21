import argparse, time, torch, torch.nn.functional as F
from baseline import TransformerLM
from nexus import NexusLM
from tasks import mqar_batch


def count(m): return sum(p.numel() for p in m.parameters())


def run(name, model, steps, args, vocab, dev):
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)
    gen = torch.Generator().manual_seed(args.seed)
    t0 = time.time()
    for s in range(steps):
        x, y, _ = mqar_batch(args.bs, args.pairs, args.queries, device=dev, gen=gen)
        logits, aux = model(x)
        loss = F.cross_entropy(logits.flatten(0, 1), y.flatten(), ignore_index=-100) + aux.get("aux_loss", 0.0)
        opt.zero_grad(); loss.backward(); torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0); opt.step()
        if s % args.log == 0:
            print(f"[{name}] step {s} loss {loss.item():.3f}", flush=True)
    model.eval(); correct = total = 0
    g2 = torch.Generator().manual_seed(999)
    with torch.no_grad():
        for _ in range(8):
            x, y, _ = mqar_batch(args.bs, args.pairs, args.queries, device=dev, gen=g2)
            logits, aux = model(x)
            m = y != -100
            correct += (logits.argmax(-1)[m] == y[m]).sum().item(); total += m.sum().item()
    print(f"[{name}] params={count(model):,} recall_acc={correct/total:.3f} time={time.time()-t0:.0f}s ponder={float(aux.get('ponder', 0)):.2f}")
    return correct / total


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", type=int, default=300); ap.add_argument("--bs", type=int, default=32)
    ap.add_argument("--pairs", type=int, default=8); ap.add_argument("--queries", type=int, default=4)
    ap.add_argument("--lr", type=float, default=3e-3); ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--log", type=int, default=100); ap.add_argument("--which", default="both")
    ap.add_argument("--d", type=int, default=64)
    args = ap.parse_args()
    dev = "cuda" if torch.cuda.is_available() else ("mps" if torch.backends.mps.is_available() else "cpu")
    vocab = 129
    torch.manual_seed(args.seed)
    if args.which in ("both", "base"):
        run("baseline", TransformerLM(vocab, d=args.d, n_layers=4, n_heads=4).to(dev), args.steps, args, vocab, dev)
    if args.which in ("both", "nexus"):
        run("nexus", NexusLM(vocab, d=args.d, head_dim=16, window=8).to(dev), args.steps, args, vocab, dev)
