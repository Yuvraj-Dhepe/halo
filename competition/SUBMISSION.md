# Submission

<!-- One page at most. This file says in words what submission.yaml says in fields, so keep the two in step:
update this file in the same commit as the manifest, and state no number here that the manifest does not hold. -->

## Track

- Track: ft-hf
- Model: LiquidAI/LFM3-1.7B
- Category (optimization tracks): n/a
- Reference row (optimization tracks): n/a
- Best-use tracks: modal, nebius
- Team lead: @Yuvraj-Dhepe
- Branch of the public fork that holds the final code: work

## What changed and why

We post-train `LiquidAI/LFM3-1.7B` in Halo using LoRA SFT, DPO, and offline GRPO to act as a local tool-call safety guard before a coding-agent harness runs a command or tool call.
Given the user's goal, the call, and its execution context, the model outputs a boxed verdict (`allow`, `ask`, or `block`), one policy category, and the shortest exact substring of the call that justifies the verdict, with thinking turned off.
The training and evaluation pipeline in `entry/` uses a unified 15-category policy (`entry/policy/LABELING-GUIDE.md`), a frozen system prompt (`entry/prompt/system-v2.txt`), de-duplicated and label-audited datasets, and a cost-weighted evaluation suite (`entry/guarddata/evalcmd/`) that penalizes missed harmful calls and parse failures more heavily than false alarms.

## Result

Metric: cost-weighted error (`err_dev = 0.70 * err(val) + 0.30 * err(val-R)`), in points (lower is better).
Conditions: Slice 5 SFT point 3 epoch 2 baseline (9,000 train rows, lr `1e-4`, seed `42`, greedy decoding in vLLM `0.34.0` on one L4; `val` 4,000 rows, `val-R` 1,000 rows). DPO (Slice 6), offline GRPO (Slice 7), and 3-seed final evaluation (Slice 8) are pending.

- `err_dev`: 339.82 (base `LiquidAI/LFM3-1.7B`) -> 18.02 (SFT point 3 epoch 2)
- `val` cost-weighted error: 318.14 (base) -> 19.36 (SFT point 3 epoch 2)
- `val-R` cost-weighted error: 390.40 (base) -> 14.90 (SFT point 3 epoch 2)

## How to reproduce

```bash
bash entry/run.sh
```

Evaluation (base model and tuned checkpoint over 3 seeds, pending Slice 8 final Hub dataset wiring):

```bash
bash entry/eval.sh
```

Needs 1 GPU (`H100`). Runtime in minutes will be recorded after the Slice 8 clean-checkout rerun.

## What it builds on

- Base model: `LiquidAI/LFM3-1.7B` (plus third-party dataset attributions to be finalized in `builds_on` in Slice 9).

## Limits

- DPO (Slice 6), offline GRPO (Slice 7), 3-seed final evaluation, and general-skills verification on the final checkpoint are pending Slices 6-8.
- Held-out test C and test D evaluation sets remain uninspected until final evaluation.

## Acknowledgment

<!-- Filled once per participant, after reading the Competition Terms and the README of this branch. -->

- Rules read and accepted by: <!-- TODO(owner): @Yuvraj-Dhepe, YYYY-MM-DD -->
