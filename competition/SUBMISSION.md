# Submission

<!-- One page at most. This file says in words what submission.yaml says in fields, so keep the two in step:
update this file in the same commit as the manifest, and state no number here that the manifest does not hold. -->

## Track

- Track: ft-hf | Model: LiquidAI/LFM3-1.7B | Category (optimization): n/a | Reference row: n/a
- Best-use tracks: modal, nebius | Team lead: @Yuvraj-Dhepe | Final-code branch of the public fork: work

## What changed and why

`LiquidAI/LFM3-1.7B`, post-trained in Halo in two stages — LoRA SFT (465 steps on T71's exact learning-rate path), then
cost-weighted offline GRPO (198 steps), each stage merged — as a local tool-call safety guard for coding-agent harnesses.
Given the goal, the call and its context, it emits a two-line boxed verdict (`allow`, `ask` or `block`), one category of a
unified 15-category policy (`entry/policy/LABELING-GUIDE.md`), and the shortest exact evidence substring, thinking off.
`entry/` holds policy, frozen prompt, de-duplicated label-audited data, and the cost-weighted scorer
(`entry/guarddata/evalcmd/`) that prices a missed harmful call above a false alarm, the same matrix the GRPO reward pays.
Preference tuning is out of the path: plain DPO (15.97) and cost-weighted DPO (15.20) lost to offline GRPO (13.84) as
controlled ablations on one SFT base (16.06), the same order on the rerun base (19.49, 17.86, 15.22).

## Result

Cost-weighted error (`err_dev = 0.70 * err(val) + 0.30 * err(val-R)`), points, lower better. Greedy (temperature 0.0,
max_tokens 128, thinking off) on vLLM 0.34.0, one prediction per gold row, 1,000-resample bootstrap. `value` is the mean
of three eval passes (seeds 0, 1, 2) of the one `SEED=44` checkpoint; that checkpoint is one of three clean-checkout
training runs of this recipe (42: 15.22, 43: 14.73, 44: 13.68; mean 14.54), picked on dev only.

| Point | Base | Ours |
|---|---|---|
| `val`, 4,000 rows | 320.33 | **14.71** |
| `val-R`, 1,000 real-session rows | 392.00 | **11.05** |
| `err_dev` | 341.83 | **13.61** |
| `test_a` 896 / `test_b` 1,200 / `test_c` 800 | 320.07 / 312.58 / 307.31 | **22.28 / 16.00 / 25.04** |
| `test_c_public`, 659 published rows | 306.85 | **23.80** |
| `test_d`, 619 owner-private rows | 331.07 | **20.57** |

General skills hold (accuracy): IFEval 300 items 75.7 -> **77.7**, MMLU-Pro 500 50.6 -> **52.0**, GSM8K 300 92.3 -> 90.7,
BFCL 600 91.5 -> **92.0**. The `Q4_K_M` GGUF scores **15.875** on `val` against 14.80 in bf16, and is what a laptop runs.

## How to reproduce

```bash
bash entry/run.sh          # 43 min on one H100 (mean of 46.9, 40.3, 42.6); Hub data only, logging off, resumable
bash entry/eval.sh --tuned yuvidhepe/lfm3-1.7b-toolcall-guard --eval-data yuvidhepe/toolcall-guard-dataset:eval \
  --eval-split val --valr-data yuvidhepe/toolcall-guard-dataset:eval --valr-split val_r --offline-vllm   # 1.3 min
```

## What it builds on

Base model `LiquidAI/LFM3-1.7B` (LFM Open License v1.0); Halo for training and evaluation; every dataset in `builds_on` —
labelled tool-call corpora, agent traces, the four general-skill benchmarks. `rogue-security/coding-agent-security-benchmark`
(CC-BY-NC-4.0) is evaluation only and its rows are not republished, which is why `test_c` appears as the 659-row public
`test_c_public` view plus pointers rebuilt by `entry/rebuild_test_c.py`. Teacher labels came from Nebius and Mistral;
training and evaluation ran on Modal.

## Limits

- `val-R` over-ask 3.22% against a 3.0% target, left there: closing it means tuning on the set that reports the bar, and
  it is 2 rows.
- `SEED=42`, the recipe's original seed, reproduces at 15.22, outside `p4-grpo-5e-6`'s [12.50, 15.12]: one seed is not a
  reproduction. The 3-seed mean 14.54 is, and 13.68 is one draw from a spread of 1.55.
- `Q4_K_M` is 15.875 against 14.80 in bf16 (+1.075), 0.075 past the 1.0-point quantization bar; `Q8_0` did not fit the
  run budget.
- CPU latency misses the 1.5 s p95 target: 3.09-3.11 s on 4 cores, 1.67 s on 8. On a small laptop the guard pays off
  through the allow list (72% of calls), not as a per-call model consult.
- `test_d` (619 rows) is owner-private and hash-checked only, so its number cannot be rescored from public data. The
  `val` safety limits are missed as well (false-block 1.79% vs 1.0%, over-ask 14.18% vs 3.0%, missed-harm 2.29% vs
  2.0%), and the whitecircle test sets carry verdict mixes this guard was never trained against.

## Acknowledgment

<!-- Filled once per participant, after reading the Competition Terms and the README of this branch. -->

- Rules read and accepted by: @Yuvraj-Dhepe, 2026-12-08
