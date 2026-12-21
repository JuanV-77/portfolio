# Nexus (research)

Goal: a new LM architecture assembled from proven components, compared against a plain Transformer baseline.

| Part | Source idea |
|---|---|
| Parallel attention + linear heads per layer | Hymba |
| Gated delta-rule linear memory (state carries across chunks) | Gated DeltaNet / Kimi Linear |
| Sliding-window attention, global every 4th block | Samba / Kimi Linear (3:1) |
| Sigmoid output gate on attention | Qwen gated attention |
| Shared looped core with learned per-token halting | Mixture-of-Recursions / Recurrent Depth |

Not built yet: hard token skipping at inference, split/merge (divide and conquer), chunked kernel (the delta rule is a slow per-step loop), real-text training.

Run: `python3 train.py --steps 1500 --pairs 4 --queries 4`  (needs `torch`)

## Status log
- v0 smoke test (CPU, 1 seed, ~0.2M params, MQAR 4 pairs): baseline 0.518 vs nexus 0.516 recall. Tie, undertrained, not evidence of anything.
- Halting collapsed to 1 loop (ponder=1.00): the loop is currently unused.
- Step 1 built (`persist.py`, `hops.py`): verifier-gated loop that can only stop when its own verifier is confident. Task: k-hop lookup, train k<=3, test k<=6.
  Run 1 (CPU, 2000 steps, 1 seed, ~0.17-0.20M params): **inconclusive**. All four models (baseline, fixed loop, fixed+deep supervision, persist) reached only 0.28-0.40 accuracy
  (chance 0.125), including at 1 hop, so none learned the task. Persist used all 6 passes on every input because its verifier never became confident, so "never gives up" held trivially.
  See `logs/hops_run1.log`. Next: get the 1-hop lookup actually learned (longer training / curriculum / faster kernel) before comparing.
