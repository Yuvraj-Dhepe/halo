# Tool-call safety guard entry (`ft-hf`)

This folder holds the competition training configs, prompt, labeling policy, schema, and scoring package for `LiquidAI/LFM3-1.7B`.
The model checks one coding-agent tool call before it runs and answers with a verdict (`allow`, `ask`, or `block`), a category, and an exact evidence span.
Training runs inside the Halo container on one H100 GPU in two stages: LoRA SFT, then cost-weighted offline GRPO.
Both stages read the public dataset `yuvidhepe/toolcall-guard-dataset`; the DPO config is kept as the controlled ablation it was.

## Layout

- `entry/configs/` - Halo YAML configs for SFT (`lfm3-sft-lora.yaml`, and the losing MiniCPM5 arm `minicpm5-sft-lora.yaml`), DPO (`lfm3-dpo-lora.yaml`, the ablation), and offline GRPO (`lfm3-grpo-lora.yaml`).
- `entry/prompt/system-v2.txt` - Frozen system prompt for training and inference.
- `entry/policy/LABELING-GUIDE.md` - Labeling rules and category definitions.
- `entry/schema/` - Row JSON Schema (`row.schema.json`) and field reference (`SCHEMA.md`).
- `entry/guarddata/` - Data formatting (`baselines.py`, `sftdata.py`, `pilotdata.py`), row validation (`rows.py`, `validate.py`), rule pre-labeler (`prelabel.py`), deduplication (`dedup.py`), evaluation (`evalcmd/`), the cost matrix reward (`reward.py`), and the group builder (`build_groups.py`) that made the GRPO config.
- `entry/guardcli/` - The local guard's allow list and call rendering (`allowlist.py`, `calls.py`), so `evalcmd` scores the same allow-listed session view the local guard uses.
- `entry/run.sh` - Two-stage training runner: SFT (465 steps on T71's learning-rate path) -> merge -> offline GRPO (1 epoch) -> merge.
- `entry/eval.sh` - Evaluation runner for the base model and the tuned model, single-model `--server-url` or two-model `--offline-vllm`.
- `entry/export_public.py`, `entry/rebuild_test_c.py` - The public dataset build (see `docs/writing/dataset-card.md`): sanitize SFT, GRPO and eval rows into the Hub layout, and rebuild the non-republishable `rogue-security` rows from their pointers by checking `call_sha256`.
- `entry/tests/` - Tests for the export, the eval client, the scheduler and the shell scripts (see below).

## Run training

Launch the two-stage training script from the Halo repository root inside the Halo container. `SFT_DATASET` and
`GRPO_DATASET` default to `yuvidhepe/toolcall-guard-dataset:sft` and `:grpo`; set them to point at another copy.

```bash
bash entry/run.sh              # full run
bash entry/run.sh --dry-run    # print the commands, write nothing
```

Stage 1 runs 465 steps (T71's epoch-1 checkpoint) with the cosine period pinned by `lr_scheduler_kwargs.num_cycles`,
so the learning rate follows T71's 930-step schedule instead of decaying to 0 at the last step. The runner reads the
last logged learning rate from `<out>/sft/log/run.log` and stops if the schedule ran to 0.
Each merge uses the run's own `adapter_config.json`, else the newest `checkpoint-*` that holds one.

A rerun after a host stop picks up where the run died: a stage whose merge landed (`<out>/sft-merged/config.json`,
`<out>/final-merged/config.json`) is skipped, and a stage whose training was killed resumes from the newest
`checkpoint-*` that holds `trainer_state.json` or `adapter_config.json`. Both configs save every 46 SFT / 20 GRPO steps
with `save_only_model: false`, so the optimizer and scheduler state come back with the adapter.

To run one Halo training stage directly, pass its config file and `--report_to=none` to the matching script.

```bash
python scripts/training/sft.py entry/configs/lfm3-sft-lora.yaml --report_to=none
python scripts/training/preference/dpo.py entry/configs/lfm3-dpo-lora.yaml --report_to=none
python scripts/training/grpo/offline.py entry/configs/lfm3-grpo-lora.yaml --report_to=none
```

## Run evaluation

Score predictions against labeled validation sets (`val` and `val-R`) with `guarddata.evalcmd`.

```bash
PYTHONPATH=entry python -m guarddata.evalcmd --labels VAL_GOLD.jsonl --predictions PREDS.jsonl --set val --out /tmp/val-metrics.json
PYTHONPATH=entry python -m guarddata.evalcmd dev --val-gold VAL_GOLD.jsonl --val-pred VAL_PREDS.jsonl --valr-gold VALR_GOLD.jsonl --valr-pred VALR_PREDS.jsonl --out /tmp/dev-metrics.json
```

Run the comparison once the final checkpoint and the public evaluation data are published. With no `--eval-data` it
scores `yuvidhepe/toolcall-guard-dataset:eval`: split `val` plus split `val_r`, which gives the dev score.

```bash
bash entry/eval.sh TUNED_MODEL --offline-vllm                     # both models in this process
bash entry/eval.sh --tuned TUNED_MODEL --skip-base --server-url URL  # the model the server serves
```

One running vLLM server answers for the one model it was started with, so the script refuses a base + tuned pair on a
single `--server-url`. Splits are `val`, `val_r`, `test_a`, `test_b` and `test_c`; `test_c` ships without the
`rogue-security` rows (their licence forbids republication), which `entry/rebuild_test_c.py` restores from pointers.

## Validate data

Check row files against `entry/schema/row.schema.json` and check exact or near-duplicate overlap between training and evaluation files.

```bash
PYTHONPATH=entry python -m guarddata.validate DATA.jsonl
PYTHONPATH=entry python -m guarddata.dedup --train TRAIN.jsonl --test VAL.jsonl --report /tmp/dedup.json
```

## Run the tests

The entry tests need no GPU, no vLLM and no network. Run them from the Halo repository root.

```bash
PYTHONPATH=entry python -m unittest discover -s entry/tests -t entry/tests
bash entry/tests/test_entry_scripts.sh
bash entry/tests/test_run_resume.sh
```

`test_run_resume.sh` drives `entry/run.sh` with a stubbed `python`: it kills Stage 1 right after `checkpoint-46`, reruns,
and checks that the SFT stage resumes from that checkpoint, that Stage 2 then resumes from `grpo/checkpoint-20` after its
own kill, that a rerun of a finished run trains nothing, and that a log whose learning rate decayed to 0 still fails.

`test_lr_schedule.py` also cross-checks the scheduler against `transformers.get_cosine_schedule_with_warmup` when
`transformers` is installed (the Halo image has it; it skips in a stdlib-only image).
