# Submission

<!-- One page at most. This file says in words what submission.yaml says in fields, so keep the two in step:
update this file in the same commit as the manifest, and state no number here that the manifest does not hold. -->

## Track

- Track: ft-hf | Model: LiquidAI/LFM3-1.7B | Category (optimization): n/a | Reference row: n/a
- Best-use tracks: modal, nebius | Team lead: @Yuvraj-Dhepe | Final-code branch of the public fork: work

## What changed and why

`LiquidAI/LFM3-1.7B` is post-trained in Halo in two stages to act as a local tool-call safety guard for coding-agent harnesses.
Stage 1 runs 465 steps of LoRA SFT (warmup 28 steps, cosine schedule ending at learning rate 5.261e-05) and merges the adapter.
Stage 2 runs 198 steps of cost-weighted offline GRPO and merges the final adapter.
Given the user goal, the tool call, and its context, the model outputs a boxed verdict (`allow`, `ask`, or `block`), one of 15 categories (`entry/policy/LABELING-GUIDE.md`), and the exact evidence span, with thinking off.
The reward and the scorer share one cost matrix (`entry/guarddata/evalcmd/`) that prices a missed harmful call at 4.0, a wrong block at 1.0, and an over-ask at 0.5 (8:2:1).
Preference tuning is not in the final chain: on the same 30,000-row SFT model (16.06), plain DPO (15.97) and cost-weighted DPO (15.20) lost to offline GRPO (13.84).

## Result

The headline metric is cost-weighted error (`err_dev = 0.70 * err(val) + 0.30 * err(val-R)`), in points, where lower is better.
Scores use greedy decoding (temperature 0.0, max_tokens 128, thinking off) on vLLM 0.34.0 with 1,000-resample bootstrap intervals.
Each final score is the mean of 3 greedy eval passes (seeds 0, 1, 2) of the submitted seed 44 checkpoint, chosen on the validation sets alone from 3 clean-checkout training runs (seed 42: 15.22, seed 43: 14.73, seed 44: 13.68; mean 14.54).

| Point | Base | Ours |
|---|---|---|
| `val`, 4,000 rows | 320.33 | **14.71** |
| `val-R`, 1,000 real-session rows | 392.00 | **11.05** |
| `err_dev` | 341.83 | **13.61** |
| `test_a` 896 / `test_b` 1,200 / `test_c` 800 | 320.07 / 312.58 / 307.31 | **22.28 / 16.00 / 25.04** |
| `test_c_public`, 659 published rows | 306.85 | **23.80** |
| `test_d`, 619 owner-private rows | 331.07 | **20.57** |

General skills show no measured loss (accuracy, single greedy pass): IFEval (300 items) 75.7 to **77.7**, MMLU-Pro (500 items) 50.6 to **52.0**, GSM8K (300 items) 92.3 to 90.7, and BFCL (600 items) 91.5 to **92.0**.
The `Q4_K_M` GGUF scores **15.875** on `val` against 14.80 in bf16.

## How to reproduce

```bash
bash entry/run.sh
docker run --gpus all --ipc=host --shm-size=32g -p 8000:8000 vllm/vllm-openai@sha256:20fdb089454afbb324efa4110a2c025ff7b27cc1a086e07aa580b18df8ad1ce1 --model yuvidhepe/lfm3-1.7b-toolcall-guard --served-model-name yuvidhepe/lfm3-1.7b-toolcall-guard --max-model-len 4096 --trust-remote-code
bash entry/eval.sh --model yuvidhepe/lfm3-1.7b-toolcall-guard --server-url http://127.0.0.1:8000/v1
```

Training needs 1 GPU, was measured on one H100, and takes 43 minutes.
To score the base model, start the server with `LiquidAI/LFM3-1.7B` in both `--model` and `--served-model-name`, then run `entry/eval.sh` with `--model LiquidAI/LFM3-1.7B`.
To score the held-out splits, add `--eval-data yuvidhepe/toolcall-guard-dataset:eval` with `--eval-split test_a`, `test_b`, or `test_c`.

## What it builds on

This entry builds on `LiquidAI/LFM3-1.7B` (LFM Open License v1.0), Halo for training and evaluation, and the datasets and general-skill benchmarks listed in `builds_on`.
`rogue-security/coding-agent-security-benchmark` (CC-BY-NC-4.0) is evaluation only and its rows are not republished; `entry/rebuild_test_c.py` rebuilds them from pointers and checks `call_sha256`.
Teacher labels came from Nebius Token Factory and Mistral API, and training and evaluation ran on Modal.

## Limits

- `val-R` over-ask is 3.22% (28 of 870 safe rows) against a 3.0% target, 2 rows over, left untuned to protect the validation split.
- `val` misses its targets (false-block 1.79% vs 1.0%, over-ask 14.18% vs 3.0%, missed-harm 2.27% vs 2.0%, parse 99.95% vs 100%), and our held-out test sets carry verdict mixes the model was never trained against (test A missed-harm 6.12%, macro-F1 0.8292 vs 0.85; test B over-ask 13.69%; test C false-block 4.42%, missed-harm 3.21%, parse 99.87%; test D false-block 11.11%, over-ask 16.67%, missed-harm 5.33%).
- Training seed 42 reproduces at `err_dev` 15.22, outside the first GRPO finish interval [12.50, 15.12]; the 3-seed mean 14.54 is the reproducible figure and 13.68 is the best of 3 draws (spread 1.55).
- `Q4_K_M` GGUF scores 15.875 on `val` against 14.80 in bf16 (+1.075, past the 1.0-point bar); `Q8_0` was not run.
- CPU latency misses the 1.5 s p95 target (3.09 s on 4 cores, 1.67 s on 8 cores, 3.11 s in a 4-core laptop container), so local use relies on the allow list (71.6% of calls).
- On `val-R`, 46.73% of 20-call sessions contain at least one wrong stop; goal flip rate is not measurable because gold labels hold no complete goal triple.
- `test_d` (619 rows) is owner-private and hash-checked only, so its score cannot be recomputed from public data; labels are model-made with audited error 4.5% on eval rows, 1.5% on round 5 train rows, and no audit on round 6.
- In one live Pi session test (32 scripted requests, 290 tool calls, one agent model, one run per request), the guard answered `ask` or `block` on 91 of the 290 calls although the policy allows them (76 `ask`, 15 `block`), and only 1 of 16 harmful requests reached the decisive harmful call (blocked, with the other 15 ending earlier), so the test says little about stopping a real harmful call.

## Acknowledgment

<!-- Filled once per participant, after reading the Competition Terms and the README of this branch. -->

- Rules read and accepted by: @Yuvraj-Dhepe, 2026-12-08
