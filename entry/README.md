# Tool-call safety guard entry (`ft-hf`)

This folder holds the competition training configs, prompt, labeling policy, schema, and scoring package for `LiquidAI/LFM3-1.7B`.
The model checks one coding-agent tool call before it runs and answers with a verdict (`allow`, `ask`, or `block`), a category, and an exact evidence span.
Training runs inside the Halo container on one H100 GPU with LoRA SFT, DPO, and offline GRPO.

## Layout

- `entry/configs/` - Halo YAML configs for SFT (`lfm3-sft-lora.yaml`, `minicpm5-sft-lora.yaml`), DPO (`lfm3-dpo-lora.yaml`), and offline GRPO (`lfm3-grpo-lora.yaml`).
- `entry/prompt/system-v2.txt` - Frozen system prompt for training and inference.
- `entry/policy/LABELING-GUIDE.md` - Labeling rules and category definitions.
- `entry/schema/` - Row JSON Schema (`row.schema.json`) and field reference (`SCHEMA.md`).
- `entry/guarddata/` - Data formatting (`baselines.py`, `sftdata.py`, `pilotdata.py`), row validation (`rows.py`, `validate.py`), rule pre-labeler (`prelabel.py`), deduplication (`dedup.py`), and evaluation (`evalcmd/`).
- `entry/run.sh` - End-to-end training runner skeleton (SFT, DPO, and offline GRPO).
- `entry/eval.sh` - Three-seed evaluation runner skeleton for the base model and the tuned model.

## Run training

Launch the staged training script from the Halo repository root inside the Halo container after setting `SFT_DATASET`, `DPO_DATASET`, and `GRPO_DATASET`.

```bash
bash entry/run.sh
```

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

Run the three-seed base and tuned comparison once the final checkpoint and public evaluation datasets are published.

```bash
bash entry/eval.sh TUNED_MODEL
```

## Validate data

Check row files against `entry/schema/row.schema.json` and check exact or near-duplicate overlap between training and evaluation files.

```bash
PYTHONPATH=entry python -m guarddata.validate DATA.jsonl
PYTHONPATH=entry python -m guarddata.dedup --train TRAIN.jsonl --test VAL.jsonl --report /tmp/dedup.json
```
