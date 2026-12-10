# Tool-call safety guard (`ft-hf`)

This entry post-trains `LiquidAI/LFM3-1.7B` with Halo to classify coding-agent tool calls as `allow`, `ask`, or `block` before they run.
For each call, the model outputs one verdict, one of 15 risk categories, and the exact text span from the call that explains the decision.
This entry is for the White Circle Halo Competition, track `ft-hf`, and all code separate from Halo is licensed under Apache-2.0.

## Folder map

- `entry/configs/` - Halo training configs for LoRA SFT (`lfm3-sft-lora.yaml`), cost-weighted offline GRPO (`lfm3-grpo-lora.yaml`), and the DPO ablation (`lfm3-dpo-lora.yaml`).
- `entry/prompt/` - Frozen system prompt (`system-v2.txt`) used in training and evaluation.
- `entry/policy/` - Labeling guide (`LABELING-GUIDE.md`) with the 3 verdicts and 15 categories.
- `entry/schema/` - Row JSON Schema (`row.schema.json`) and field reference (`SCHEMA.md`).
- `entry/guarddata/` - Data formatting, schema validation, deduplication, cost-weighted evaluation (`evalcmd/`), and GRPO reward and group building.
- `entry/guardcli/` - Allow-list rules (`allowlist.py`) and call rendering (`calls.py`) shared with `evalcmd` for the allow-listed session view.
- `entry/scripts/` - Validation and helper scripts, including `check_submission_yaml.py`.
- `entry/space/` - Static Hugging Face Space source and `build_demo.py` builder.
- `entry/tests/` - Offline unit and shell tests for the scripts, schema, parser, export, and Space builder.
- `entry/results/` - Development measurements taken before the final pipeline (`development-notes.md`).
- `entry/run.sh` - Two-stage training script: 465 steps of LoRA SFT, adapter merge, 198 steps of offline GRPO, and final merge.
- `entry/eval.sh` - Multi-seed evaluation script for the base model and a tuned checkpoint.
- `entry/eval_vllm.py` - vLLM prediction runner called by `entry/eval.sh`.
- `entry/export_public.py` - Public dataset exporter that builds the Hugging Face Hub layout.
- `entry/check_export.py` - Export integrity and contamination checker.
- `entry/rebuild_test_c.py` - Rebuilds the 141 non-republishable `test_c` rows from pointers and checks `call_sha256`.

## Train the model

Run `entry/run.sh` from the Halo repository root inside the Halo image (`public.ecr.aws/whitecircle/halo:hopper-1.3.0`) on 1 H100 80 GiB GPU.
A full run takes about 43 minutes (mean of 3 seeds: 46.9, 40.3, and 42.6 minutes), uses public Hub data, and sets `--report_to=none`.

```bash
bash entry/run.sh
bash entry/run.sh --dry-run
```

Set these optional environment variables before running `entry/run.sh`:

- `SEED` - Training seed (default `44`).
- `SFT_DATASET` - Stage 1 dataset (default `yuvidhepe/toolcall-guard-dataset:sft`).
- `GRPO_DATASET` - Stage 2 dataset (default `yuvidhepe/toolcall-guard-dataset:grpo`).
- `HALO_OUT_DIR` - Output directory (default `${HALO_SCRATCH:-/tmp}/halo-entry-out`).

Stage 1 runs 465 steps of LoRA SFT with 28 warmup steps on a 930-step cosine schedule ending at learning rate 5.261e-05, and the script stops if the final logged learning rate drifts by more than 5%.
Rerunning `entry/run.sh` after a stop skips any completed merged stage (`sft-merged/config.json` or `final-merged/config.json`) and resumes an interrupted stage from its newest checkpoint (saved every 46 SFT steps and every 20 GRPO steps).

## Score a model

Run `entry/eval.sh` from the Halo repository root with vLLM 0.34.0 (`vllm/vllm-openai@sha256:20fdb089454afbb324efa4110a2c025ff7b27cc1a086e07aa580b18df8ad1ce1`), which is required for `LiquidAI/LFM3-1.7B`.
With no `--eval-data`, `entry/eval.sh` scores `val` (4,000 rows) and `val_r` (1,000 rows) from `yuvidhepe/toolcall-guard-dataset:eval` over 3 greedy passes (`--seeds "0 1 2"`).

```bash
bash entry/eval.sh --tuned yuvidhepe/lfm3-1.7b-toolcall-guard --base LiquidAI/LFM3-1.7B --seeds "0 1 2" --offline-vllm
bash entry/eval.sh --tuned yuvidhepe/lfm3-1.7b-toolcall-guard --eval-data yuvidhepe/toolcall-guard-dataset:eval --eval-split test_a --seeds "0 1 2" --offline-vllm
bash entry/eval.sh --tuned yuvidhepe/lfm3-1.7b-toolcall-guard --eval-data yuvidhepe/toolcall-guard-dataset:eval --eval-split test_b --seeds "0 1 2" --offline-vllm
bash entry/eval.sh --tuned yuvidhepe/lfm3-1.7b-toolcall-guard --eval-data yuvidhepe/toolcall-guard-dataset:eval --eval-split test_c --seeds "0 1 2" --offline-vllm
```

To score against a running vLLM server, start the pinned vLLM image for one model and pass `--server-url` with `--skip-base`:

```bash
bash entry/eval.sh --tuned yuvidhepe/lfm3-1.7b-toolcall-guard --skip-base --server-url http://127.0.0.1:8000/v1 --seeds "0 1 2"
```

Pass `--max-rows N` for a smoke check and `--out-dir DIR` to set the output directory (default `${HALO_SCRATCH:-/tmp}/halo-entry-eval`).
One H100 single-seed pass over `val` and `val_r` takes 80.1 s after a cold load.

## Rebuild the 141 pointer rows of test C

The `test_c` split on the Hub holds 659 public rows because the 141 `rogue-security/coding-agent-security-benchmark` rows (CC-BY-NC-4.0) cannot be republished.
Run `entry/rebuild_test_c.py` with `pyarrow` and `huggingface_hub` installed to rebuild those 141 rows from the pinned revision, check every `call_sha256`, and merge them with the 659 public rows:

```bash
python entry/rebuild_test_c.py --pointers eval/test_c_rogue_pointers.jsonl --public eval/test_c.jsonl --out /tmp/test_c_full.jsonl
```

## Local guard module

`entry/guardcli/` provides the Python allow-list rules (`allowlist.py`) and call rendering (`calls.py`) used by `guarddata.evalcmd` to compute the allow-listed session view.
No standalone CLI binary is packaged in `entry/guardcli/`; the quantized `Q4_K_M` GGUF weights (`guard-q4_k_m.gguf`, 1,048.7 MiB) are published under `gguf/` in the model repository.

## Build the static Space

`entry/space/build_demo.py` builds `index.html`, `data/inspector.json`, and `data/explorer.json` from the public evaluation rows, prediction files, and `entry/space/writeup.md`.
`entry/space/charts.py` draws the six charts of `entry/space/data/charts.json`, each in a wide and a narrow layout, and the build writes `assets/charts/<id>.svg` for the Markdown.
It needs the Python standard library plus `entry/guarddata/evalcmd/`, which it imports for the answer parser, the cost table and the metrics, so the page scores a row the way the scorer does.
Its own folder goes on `sys.path`, so it runs from any working directory.

```bash
python entry/space/build_demo.py --eval-dir EVAL_DIR --pred-dir PRED_DIR --out entry/space --writeup entry/space/writeup.md
```

## Run the tests

The entry tests need no GPU, no vLLM, and no network.
Run them from the Halo repository root:

```bash
PYTHONPATH=entry python -m unittest discover -s entry/tests -t entry/tests
bash entry/tests/test_entry_scripts.sh
bash entry/tests/test_run_resume.sh
python -I entry/scripts/check_submission_yaml.py competition/submission.yaml
```

## Links and licence

- Writeup: `https://huggingface.co/spaces/yuvidhepe/toolcall-guard-demo`
- Model: [yuvidhepe/lfm3-1.7b-toolcall-guard](https://huggingface.co/yuvidhepe/lfm3-1.7b-toolcall-guard) (follows `LiquidAI/LFM3-1.7B`, LFM Open License v1.0)
- Dataset: [yuvidhepe/toolcall-guard-dataset](https://huggingface.co/datasets/yuvidhepe/toolcall-guard-dataset)
- Framework: [White Circle Halo](https://github.com/whitecircle/halo)
